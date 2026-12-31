"""Source-bound land evasion through actual Runtime, Action and CPU Native."""
import asyncio
import json
from dataclasses import replace
from itertools import count
from time import time_ns

import pytest

from adapters.mineflayer import v02_move
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerEffectResult,
    MineflayerEntityFact,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import DamageEvent, Frame, NearbySubject, State
from relay_v02.plugins import MockBackend, MockWorldBody, Receipt
from relay_v02.storage import create
from relay_v02.walk import WalkView
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_adjacent import incoming
from test_v02_b2_move import rows
from test_v02_b2_self_damage import enqueue
from test_v02_c_walk_native import CONFIGURED, DIAGONAL, WalkChild, offer


class PendingChoice(MockBackend):
    def __init__(self, choose_move=True):
        self.choose_move = choose_move
        self.selecting = asyncio.Event()
        self.answer = asyncio.Event()
        self.prompts = []

    async def select(self, prompt, identifiers):
        options = json.loads(prompt)["options"]
        self.prompts.append(options)
        if len(self.prompts) == 1:
            self.selecting.set()
            await self.answer.wait()
            if not self.choose_move:
                return identifiers[-1]
            return next((key for key, value in options.items()
                         if value != "DEFER" and value["skill"]["operation"] == "MOVE"),
                        identifiers[-1])
        return identifiers[-1]


class HazardChild(WalkChild):
    def __init__(self, journal, case):
        super().__init__(journal, case)
        self.start_seen = asyncio.Event()
        self.finish = asyncio.Event()

    def emit(self, kind, request_id=None):
        self.seq += 1
        row = incoming(self.seq, site=self.site, kind=kind, z=self.coords[1])
        row["snapshot"]["position"]["x"] = self.coords[0]
        row["snapshot"]["time"]["time_of_day"] = 100 + self.tick
        if request_id:
            row["request_id"] = request_id
        # Native projects unselected independent opportunities only before
        # issuing the direct grant. They are not its physical identity.
        if self.case == "alternatives" and self.site and not self.site["issued"] and self.site["source_seq"] == 2:
            footing = row["snapshot"]["footing"]
            row["snapshot"]["footing"] = dict(footing, walk=dict(footing["walk"],
                frontiers=[{"control": "left", "dx": DIAGONAL, "dz": DIAGONAL}],
                fixed_destinations=[{"seq": 2, "x": 1, "y": 64, "z": 3, "source": "nearby", "kind": "dirt"}],
                approaches=[{"seq": 2, "x": 2, "y": 64, "z": 4, "source": "nearby", "kind": "sheep",
                             "subject": {"entity_id": 23, "born_seq": 1}}]))
            row["snapshot"]["nearby_entities"] = [
                {"id": 23, "name": "sheep", "type": "animal", "born_seq": 1,
                 "distance": ((2 - self.coords[0]) ** 2 + (4 - self.coords[1]) ** 2) ** .5,
                 "position": {"x": 2, "y": 64, "z": 4}}
            ]
            row["snapshot"]["nearby_entities_coverage"]["candidate_count"] = 1
        parsed = parse_mineflayer_line(json.dumps(row), move=CONFIGURED.move)
        snapshot = parsed.snapshot
        sign = 1 if self.case == "crossed" and request_id and request_id.endswith(":before") else -1
        hazard = MineflayerEntityFact(
            7, "zombie", "hostile", 2.,
            replace(snapshot.position, x=snapshot.position.x + sign * 2 * DIAGONAL,
                    z=snapshot.position.z + sign * 2 * DIAGONAL),
            born_seq=self.seq if self.case == "replaced" and request_id and request_id.endswith(":before") else 1,
        )
        level = "minecraft:nether" if self.case == "scope" and request_id and request_id.endswith(":before") else "minecraft:overworld"
        objects = ObservedObjects(level, 1, (ObservedBlock(1, 63, 1, "dirt"),), ())
        self.inbox.put_nowait(replace(parsed, snapshot=replace(
            snapshot, observed_objects=objects, nearby_entities=(hazard, *snapshot.nearby_entities),
            nearby_entities_coverage=replace(snapshot.nearby_entities_coverage,
                                             candidate_count=1 + len(snapshot.nearby_entities)),
        )))

    async def send_set_control(self, key, **fields):
        if self.case in ("native-unissued", "native-unknown", "alternatives"):
            _, state, stored = rows(self.journal.path)[0]
            assert state == "PREPARED_UNRESOLVED"
            footing = json.loads(stored)["footing"]
            assert fields == dict(control="left", state=True, pulse_ms=200, witness=self.probes[-1],
                                  step_seq=2, remaining=pytest.approx(1))
            self.sent.append("start")
            if self.case == "alternatives":
                assert footing["walk"]["frontiers"] and footing["walk"]["approaches"]
                assert footing["walk"]["fixed_destinations"]
                self.site = dict(self.site, issued=True)
                self.ack(key, "set_control")
            else:
                # The actual JavaScript admission cases are tested separately;
                # here the typed transport result exercises Runtime/WAL only.
                self.site = None
                self.seq += 1
                self.inbox.put_nowait(MineflayerEffectResult(
                    "native", self.seq, key, "set_control", "rejected", "move_start_DIRECT_STANCE_CHANGED",
                    "NOT_APPLIED" if self.case == "native-unissued" else None,
                ))
        else:
            await super().send_set_control(key, **fields)
        self.start_seen.set()

    async def send_observe(self, key, **kwargs):
        direction = kwargs.pop("retreat_direction", None)
        if direction is not None:
            assert key.endswith(":before") and len(direction) == 2
        if ":after:" in key and not self.finish.is_set():
            await self.finish.wait()
        await super().send_observe(key, **kwargs)


@pytest.mark.parametrize("case", [
    "progress", "alternatives", "crossed", "replaced", "scope", "active", "native-unissued", "native-unknown",
])
def test_native_damage_evasion_is_one_direct_step_while_l1_waits(tmp_path, monkeypatch, case):
    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "慎重に生きる。", []))
        child = HazardChild(journal, "progress" if case == "active" else case)
        world = LiveBody(CONFIGURED, journal=journal, operations=frozenset({"MOVE"}))

        async def launch(*_args, **_kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
        backend = PendingChoice(choose_move=case not in ("native-unissued", "native-unknown"))
        stop, worker, session = await started(root, backend, world)
        try:
            await asyncio.wait_for(backend.selecting.wait(), 2)
            await until(lambda: session.perception.body_frame.walk is not None)
            assert not child.sent and not rows(journal.path)
            assert session.perception.body_frame.subject_scope == ("minecraft:overworld", 1)
            assert session.perception.body_frame.walk.retreat_clearance
            assert any(value != "DEFER" and value["skill"]["operation"] == "MOVE"
                       for value in backend.prompts[0].values())
            if case == "active":
                backend.answer.set()
                await asyncio.wait_for(child.start_seen.wait(), 2)
                assert child.sent == ["start"]
            damage = enqueue(child)
            await session.perception.wait_through(damage.seq)
            if case == "active":
                # Reflex has priority intent while the old writer settles.
                # It cannot claim the physical owner before STOP/settlement.
                assert session.reflex.running is not None
                assert not any(r.get("pattern_id") == "EVADE" for r in events(session, "RUN_STARTED"))
                assert child.sent == ["start"]
                child.finish.set()
                await until(lambda: session.reflex.running is None)
                assert child.sent[:2] == ["start", "stop"]
                assert len([x for x in child.sent if x == "start"]) <= 2
                if not journal.ready():
                    # This synthetic cancellation has no independent post-STOP
                    # release witness. HOLD is mandatory and no new START.
                    assert world._hold and child.sent == ["start", "stop"]
                return
            if case in ("progress", "alternatives"):
                await asyncio.wait_for(child.start_seen.wait(), 2)
                assert session.reflex.blocks("MOVE") and not session.reflex.blocks("THINK")
                # A distinct hit while the step is owned cannot dispatch or be
                # queued behind its finish.
                overlapping = enqueue(child)
                await session.perception.wait_through(overlapping.seq)
                assert len([r for r in events(session, "RUN_STARTED")
                            if r.get("pattern_id") == "EVADE"]) == 1
                # Returning the previous L1 choice must not add a body owner.
                old_decision = session.execution.cognition.latest["decision_id"]
                backend.answer.set()
                await until(lambda: session.execution.cognition.latest.get("decision_id") != old_decision
                            or session.execution.cognition.latest.get("status") != "INFERENCE")
                await asyncio.sleep(0)
                assert child.sent == ["start"]
                assert len(rows(journal.path)) == 1
                assert not session.execution.runs
                if case == "alternatives":
                    # Actual native issued projection omits all unused menus.
                    # Keep the measured movement part of the synthetic fixture.
                    child.case = "progress"
                child.finish.set()
            await until(lambda: any(r.get("pattern_id") == "EVADE" for r in events(session, "RUN_ENDED")))
            result = [r for r in events(session, "RUN_ENDED") if r.get("pattern_id") == "EVADE"]
            assert len(result) == 1 and result[0]["target"] == "step:2"
            assert result[0]["stimulus_sequence"] == damage.seq
            if case in ("progress", "alternatives"):
                assert child.sent == ["start", "stop"] and journal.ready()
                assert result[0]["reason"] == "OBSERVED_PROGRESS"
            elif case == "native-unissued":
                assert child.sent == ["start"] and journal.ready() and not rows(journal.path) and not world._hold
                assert (result[0]["outcome"], result[0]["reason"]) == (None, "STALE_TARGET")
                child.site = offer(child.seq + 1)
                child.emit("move")
                await session.perception.wait_through(child.seq)
                backend.answer.set()
                await until(lambda: len(backend.prompts) >= 2)
                assert child.sent == ["start"]
                assert len([r for r in events(session, "RUN_STARTED") if r.get("pattern_id") == "EVADE"]) == 1
            elif case == "native-unknown":
                assert child.sent == ["start", "stop"] and world._hold and not journal.ready()
                assert rows(journal.path)[0][1] == "PREPARED_UNRESOLVED"
                assert result[0]["reason"] == "HOLD"
            else:
                assert child.sent == [] and rows(journal.path) == []
                assert result[0]["outcome"] is None and result[0]["reason"] == "STALE_TARGET"
            assert len(child.readers) == 1
            if case == "progress":
                # The linked readback currently offers the opposite direction,
                # which points at the observed hazard and is not admissible.
                # A fresh positive harmless direction must wake ordinary L1.
                child.site = offer(child.seq + 1)
                child.emit("move")
                await until(lambda: len(backend.prompts) >= 2)
        finally:
            backend.answer.set()
            child.finish.set()
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


class DamageBody(MockWorldBody):
    def __init__(self, *, mode="normal"):
        super().__init__()
        self.handlers = {"MOVE": None, "SWIM": None}
        self.mode = mode
        self.grant = 1
        self.calls = []
        self.health = 20
        self.step = WalkView("forward", origin_xz=(0., 0.), direction_xz=(0., -1.), retreat_clearance=True)
        self.source = NearbySubject(7, 1, "zombie", (0., 0., 2.), True)
        self.hold = False
        self.busy = False

    @property
    def serialized_operations(self):
        return frozenset(self.handlers)

    @property
    def physical_authority_held(self):
        return self.hold

    def confirmed_available(self, operation, self_id, session_id):
        return ((self_id, session_id) == self.identity and operation in self.handlers
                and not self.hold and not self.busy)

    def publish(self):
        self.sequence += 1
        states = (
            State("BodyHealth", self.health), State("BodyHunger", 20),
            State("PositionX", 0), State("PositionY", 64), State("PositionZ", 0),
            State("HandReady", 1), State("NearbyReady", 1), State("StepTarget", self.grant),
            State("StepOpen", 1 if self.grant else None), State("AtStep", 0 if self.grant else None),
            State("BodyInWater", int(self.mode == "water")), State("BodySubmerged", int(self.mode == "water")),
            State("BodyOxygen", 5 if self.mode == "water" else 20),
            State("WaterEscape", 1 if self.mode == "water" else None),
        )
        self.frames.put_nowait(Frame(
            *self.identity, self.sequence, time_ns() // 1_000_000, states, walk=self.step,
            nearby_subjects=(self.source,), nearby_subjects_complete=True, nearby_subjects_range=16,
            subject_origin=(0., 64., 0.), subject_scope=("minecraft:overworld", 1),
        ))
        return self.sequence

    def hit(self, source=DamageEvent(7, 1)):
        self.sequence += 1
        item = Frame(*self.identity, self.sequence, time_ns() // 1_000_000, (), damage=source)
        self.frames.put_nowait(item)
        return item

    async def operate_retreat(self, target, ref, still_current):
        assert still_current()
        self.calls.append(("EVADE", target))
        self.grant = self.sequence + 1
        self.publish()
        return Receipt(ref, None, "STALE_TARGET")

    async def operate(self, op, target, ref):
        self.calls.append((op, target))
        return Receipt(ref, None, "STALE_TARGET")


class AlwaysDefer(MockBackend):
    async def select(self, prompt, identifiers):
        return identifiers[-1]


@pytest.mark.parametrize("mode", ["no_damage", "low_hp", "unknown_source", "wrong_birth", "crossed",
                                  "unqualified", "route_only", "held", "busy", "water"])
def test_ordinary_low_hp_or_unqualified_stimulus_is_not_a_reflex_step(tmp_path, mode):
    async def scenario():
        world = DamageBody(mode=mode)
        if mode == "low_hp":
            world.health = 1
        if mode == "crossed":
            world.source = replace(world.source, relative_position=(0., 0., -2.))
        if mode == "unqualified":
            world.step, world.grant = None, None
        if mode == "route_only":
            world.step = replace(world.step, route_only=True, retreat_clearance=False)
        if mode == "held":
            world.hold = True
        if mode == "busy":
            world.busy = True
        root = tmp_path / "self"
        create(root, "慎重。", [])
        stop, worker, session = await started(root, AlwaysDefer(), world)
        try:
            if mode not in ("no_damage", "low_hp"):
                if mode == "wrong_birth":
                    await asyncio.wait_for(session.perception.wait_through(world.publish()), 1)
                item = world.hit(DamageEvent() if mode == "unknown_source"
                                 else DamageEvent(7, 2) if mode == "wrong_birth"
                                 else DamageEvent(7, 1))
                await asyncio.wait_for(session.perception.wait_through(item.sequence), 1)
            for _ in range(5):
                seq = world.publish()
            await session.perception.wait_through(seq)
            await asyncio.sleep(0)
            assert not any(call[0] == "EVADE" for call in world.calls)
            assert not any(r.get("pattern_id") == "EVADE" for r in events(session, "RUN_STARTED"))
            if mode == "water":
                await until(lambda: world.calls)
                assert world.calls == [("SWIM", "surface")]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


def test_only_new_damage_can_reopen_a_short_reflex_not_replay_or_health_ticks(tmp_path):
    async def scenario():
        world = DamageBody()
        root = tmp_path / "self"
        create(root, "慎重。", [])
        stop, worker, session = await started(root, AlwaysDefer(), world)
        try:
            first = world.hit()
            await session.perception.wait_through(first.sequence)
            await until(lambda: len(world.calls) == 1 and session.reflex.running is None)
            assert not session.perception.receive(first)
            world.health = 4
            for _ in range(5):
                seq = world.publish()
            await session.perception.wait_through(seq)
            await asyncio.sleep(0)
            assert len(world.calls) == 1
            second = world.hit()
            await session.perception.wait_through(second.sequence)
            await until(lambda: len(world.calls) == 2 and session.reflex.running is None)
            results = [r for r in events(session, "RUN_ENDED") if r.get("pattern_id") == "EVADE"]
            assert [r["stimulus_sequence"] for r in results] == [first.sequence, second.sequence]
            assert [r["target"] for r in results] == [target for _, target in world.calls]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


@pytest.mark.parametrize("update", ["fresh", "opposite", "missing", "route_only", "source", "water", "held", "origin"])
def test_reflex_rebinds_only_current_same_direction_short_grant_before_dispatch(tmp_path, update):
    async def scenario():
        world = DamageBody()
        root = tmp_path / "self"
        create(root, "慎重。", [])
        stop, worker, session = await started(root, AlwaysDefer(), world)
        try:
            # Synchronous ingestion of a damage event and its next body read
            # precedes the task scheduled by the frame callback. This does
            # not rely on a scheduler race or manufacture a Body grant.
            p = session.perception
            old = world.grant
            damage = world.hit()
            assert p.receive(world.frames.get_nowait())
            assert session.reflex.running is not None
            world.grant = world.sequence + 1
            if update == "opposite":
                world.step = replace(world.step, direction_xz=(0., 1.))
            elif update == "missing":
                world.grant = None
                world.step = None
            elif update == "route_only":
                world.step = replace(world.step, route_only=True, retreat_clearance=False)
            elif update == "source":
                world.source = replace(world.source, born_seq=2)
            elif update == "water":
                world.mode = "water"
            elif update == "held":
                world.hold = True
            elif update == "origin":
                world.step = replace(world.step, origin_xz=(1., 0.))
            seq = world.publish()
            assert p.receive(world.frames.get_nowait())
            assert p.body_sequence == seq
            await until(lambda: session.reflex.running is None)
            calls = [call for call in world.calls if call[0] == "EVADE"]
            ends = [r for r in events(session, "RUN_ENDED") if r.get("pattern_id") == "EVADE"]
            if update == "fresh":
                assert calls == [("EVADE", f"step:{seq}")]
                assert len(ends) == 1
                assert ends[0]["stimulus_sequence"] == damage.sequence
                assert ends[0]["offered_target"] == f"step:{old}"
                assert ends[0]["rebound_sequence"] == seq
            else:
                assert calls == [] and ends == []
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


def test_reflex_does_not_read_if_other_body_owner_admitted_after_damage(tmp_path):
    class ReadBody(DamageBody):
        reads = 0

        async def operate_reflex_retreat(self, direction, ref, current):
            self.reads += 1
            raise AssertionError("read competed with admitted owner")

    async def scenario():
        world = ReadBody()
        root = tmp_path / "self"
        create(root, "慎重。", [])
        stop, worker, session = await started(root, AlwaysDefer(), world)
        try:
            world.hit()
            assert session.perception.receive(world.frames.get_nowait())
            assert session.reflex.running is not None
            # Another owner was admitted between callback and task start.
            session.reflex._can_respond = lambda _, ref=None: False
            await until(lambda: session.reflex.running is None)
            assert world.reads == 0 and not world.calls
            assert not any(r.get("pattern_id") == "EVADE" for r in events(session, "RUN_STARTED"))
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


@pytest.mark.parametrize("case", ["applied", "unissued", "missing", "opposite", "route_only"])
def test_native_post_damage_read_qualifies_only_fresh_direct_grant(tmp_path, monkeypatch, case):
    class ReadbackHazard(HazardChild):
        before_reads = 0

        async def send_observe(self, key, **kwargs):
            if key.endswith(":before") or key.endswith(":reflex"):
                self.before_reads += 1
                # The v19 real failure: first read had a positive token;
                # a second preflight was withdrawn. No second preflight is
                # necessary to reserve the exact current qualified witness.
                self.fresh_source = self.seq + 1
                self.site = offer(self.fresh_source) if self.before_reads == 1 and case != "missing" else None
                if self.site and case == "opposite":
                    self.site = offer(self.fresh_source, "right", -DIAGONAL, -DIAGONAL)
                if self.site and case == "route_only":
                    self.site = dict(self.site, walk=dict(self.site["walk"], route_only=True))
            if kwargs.get("settled_step") is not None:
                assert case == "applied" and kwargs["settled_step"] == self.fresh_source
                assert key.endswith(":next") and self.journal.ready()
                self.probes.append(key)
                self.next_reads.append(key)
                self.site = offer(self.seq + 1, "right", -DIAGONAL, -DIAGONAL)
                self.emit("probe", key)
                return
            await super().send_observe(key, **kwargs)

        async def send_set_control(self, key, **fields):
            # Refuse positively before any physical application. The target
            # and WAL reservation must refer to the new genuine Native offer.
            assert case in ("applied", "unissued")
            assert self.before_reads == 1
            assert fields["step_seq"] == self.fresh_source
            assert fields["witness"] == self.probes[-1]
            assert json.loads(rows(self.journal.path)[0][2])["footing"]["source_seq"] == self.fresh_source
            self.sent.append("start")
            if case == "applied":
                self.site = dict(self.site, issued=True)
                self.ack(key, "set_control")
                return
            self.site = None
            self.seq += 1
            self.inbox.put_nowait(MineflayerEffectResult(
                "native", self.seq, key, "set_control", "rejected",
                "move_start_DIRECT_STANCE_CHANGED", "NOT_APPLIED",
            ))

    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "慎重。", []))
        child = ReadbackHazard(journal, "progress")
        world = LiveBody(CONFIGURED, journal=journal, operations=frozenset({"MOVE"}))
        async def launch(*_args, **_kwargs):
            return child
        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
        backend = PendingChoice(choose_move=False)
        stop, worker, session = await started(root, backend, world)
        try:
            await asyncio.wait_for(backend.selecting.wait(), 2)
            child.finish.set()
            damage = enqueue(child)
            await session.perception.wait_through(damage.seq)
            await until(lambda: session.reflex.running is None)
            assert sum(key.endswith(":before") for key in child.probes) == 1
            assert not any(key.endswith(":reflex") for key in child.probes)
            assert child.sent == {"applied": ["start", "stop"], "unissued": ["start"],
                                  "missing": [], "opposite": [], "route_only": []}[case]
            assert journal.ready() and not world._hold
            assert len(rows(journal.path)) == int(case == "applied")
            ended = [r for r in events(session, "RUN_ENDED") if r.get("pattern_id") == "EVADE"]
            assert len(ended) == 1
            if case == "applied":
                assert ended[0]["target"] == f"step:{child.fresh_source}"
                assert ended[0]["offered_target"] == "step:2"
                assert ended[0]["reason"] == "OBSERVED_PROGRESS"
            else:
                # An attempted response is an intention, not physical START
                # or a claimed effect. Negative controls have no settled move.
                assert (ended[0]["reason"], ended[0]["outcome"]) == ("STALE_TARGET", None)
        finally:
            backend.answer.set()
            child.finish.set()
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


def test_directional_reflex_emits_intent_without_old_grant(tmp_path):
    class DirectionalBody(DamageBody):
        async def operate_reflex_retreat(self, direction, ref, still_current):
            assert still_current()
            self.calls.append(("EVADE_INTENT", direction))
            return Receipt(ref, None, "STALE_TARGET")

    async def scenario():
        world = DirectionalBody()
        world.step = world.grant = None
        root = tmp_path / "self"
        create(root, "慎重。", [])
        stop, worker, session = await started(root, AlwaysDefer(), world)
        try:
            await session.perception.wait_through(world.publish())
            await session.perception.wait_through(world.hit().sequence)
            await until(lambda: world.calls)
            assert world.calls == [("EVADE_INTENT", (0., -1.))]
            await until(lambda: session.reflex.running is None)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())
