"""Intent reads cannot create, consume, or substitute a physical MOVE grant."""

import asyncio
import json
from itertools import count

import pytest

from adapters.mineflayer import v02_live, v02_move
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    OBSERVED_STEPS,
    MineflayerAdapterProtocolError,
    bind_witness,
    encode_set_control,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.decision import Skill
from relay_v02.plugins import Receipt
from relay_v02.storage import create
from relay_v02.walk import MoveIntentDirection, valid_frontier_target
from test_v02_b1_stop import started
from test_v02_b2_adjacent import incoming
from test_v02_b2_move import rows
from test_v02_c_move_destination_runtime import CONFIG_WITH_LOOK, DestinationChild
from test_v02_frontier_move_wire import WaitBackend
from test_v02_walking_protocol import observation

WIRE = dict(control="forward", dx=0, dz=1, status="UNKNOWN",
            reason="MODEL_UNSUPPORTED", evidence="d"*64)
TARGET = "intent:forward:" + "d"*64
SCOPE = dict(level="minecraft:overworld", epoch=1)


def decode(row):
    return parse_mineflayer_line(json.dumps(row), move=OBSERVED_STEPS, look=True)


def test_wire_directions_are_observations_and_not_grants():
    row = observation()
    row["snapshot"].update(footing=None, walk_qualification="ROUTE_UNKNOWN", walk_intents=[WIRE])
    value = decode(row).snapshot
    assert value.footing is None
    assert value.walk_intents == (MoveIntentDirection("forward", (0, 1), "UNKNOWN",
                                                       "MODEL_UNSUPPORTED", "d"*64),)
    assert value.walk_intents[0].target == TARGET
    assert not valid_frontier_target(TARGET)
    with pytest.raises(MineflayerAdapterProtocolError):
        bind_witness(encode_set_control("abc:start", control="forward", state=True, pulse_ms=200),
                     witness="abc:before", remaining=1, step_seq=2, move=OBSERVED_STEPS,
                     destination=TARGET)


@pytest.mark.parametrize("change", [
    dict(control="sprint"), dict(dx=True), dict(dz=2), dict(status="OPEN"),
    dict(reason="anything"), dict(evidence="z"*64), dict(status="BLOCKED"),
])
def test_wire_rejects_malformed_or_fabricated_intents(change):
    row = observation()
    row["snapshot"].update(footing=None, walk_qualification="ROUTE_UNKNOWN",
                           walk_intents=[WIRE | change])
    with pytest.raises(MineflayerAdapterProtocolError):
        decode(row)


def test_wire_cannot_conflate_unknown_direction_with_no_lane_or_footing():
    row = observation()
    row["snapshot"].update(walk_qualification="ROUTE_UNKNOWN", walk_intents=[WIRE])
    with pytest.raises(MineflayerAdapterProtocolError):
        decode(row)
    row["snapshot"].update(footing=None, walk_qualification="NO_LANE")
    with pytest.raises(MineflayerAdapterProtocolError):
        decode(row)
    row["snapshot"]["walk_intents"] = [WIRE | dict(status="BLOCKED", reason="SUPPORT")]
    assert decode(row).snapshot.walk_intents[0].status == "BLOCKED"


class IntentChild(DestinationChild):
    def __init__(self, journal, mode):
        self.intent_mode = mode
        self.qualified = mode == "mixed"
        self.read_seen = False
        self.changing_scope = False
        super().__init__(journal, "arrival")

    def offer(self, seq, *, destination=None):
        other = self.intent_mode == "other" or self.intent_mode == "mixed" and not self.read_seen
        control, dx, dz = ("right", 1, 0) if other else ("forward", 0, 1)
        return dict(source_seq=seq, dx=dx, dz=dz, issued=False,
                    walk=dict(control=control, observed=None,
                              frontiers=[dict(control=control, dx=dx, dz=dz)]))

    def emit(self, kind, request_id=None):
        self.seq += 1
        site = self.site if self.qualified else None
        row = incoming(self.seq, site=site, kind=kind, z=self.z)
        snap = row["snapshot"]
        snap["position"]["y"] = self.y
        snap["time"]["time_of_day"] = self.day_start + self.tick
        world = SCOPE | {"epoch": 2 if self.changing_scope else 1}
        snap["observed_objects"] = world | {"blocks": [dict(x=1, y=self.y, z=int(self.z), block="stone")], "drops": []}
        if self.intent_mode == "mixed" and not self.read_seen and site is not None:
            snap.update(walk_qualification="CANDIDATE", walk_intents=[WIRE])
        if not self.qualified and self.terminal_status is None:
            intent = WIRE
            if self.intent_mode == "blocked" and request_id and request_id.endswith(":intent"):
                intent = WIRE | dict(status="BLOCKED", reason="SUPPORT", evidence="b"*64)
                snap["walk_qualification"] = "NO_LANE"
            else:
                snap["walk_qualification"] = "ROUTE_UNKNOWN"
            snap["walk_intents"] = [intent]
        if self.terminal_status is not None:
            snap["destination_status"] = self.terminal_status
            self.terminal_status = None
        if request_id:
            row["request_id"] = request_id
        self.inbox.put_nowait(decode(row))

    async def send_observe(self, key, *, settled_step=None, destination=None):
        if key.endswith(":intent"):
            self.probes.append(key)
            if self.intent_mode == "timeout":
                return
            if self.intent_mode in ("qualified", "other", "moved", "wrong_scope", "mixed"):
                self.read_seen = True
                self.qualified = True
                self.site = self.offer(self.seq+1)
                self.target = f"frontier:{self.site['source_seq']}:{self.site['walk']['control']}:16"
            if self.intent_mode == "moved":
                self.z += .01
            if self.intent_mode == "wrong_scope":
                self.changing_scope = True
            self.emit("probe", key)
            return
        if ":watch:" in key:
            self.probes.append(key)
            self.watch.append(key)
            self.tick += 20
            self.z += 15.5
            self.drive_end = "ARRIVED"
            self.terminal_status = dict(target=self.target, status="ARRIVED")
            self.emit("probe", key)
            return
        return await super().send_observe(key, settled_step=settled_step, destination=destination)


@pytest.mark.parametrize("mode,reason", [
    ("still_unknown", "MOVE_INTENT_MODEL_UNSUPPORTED"),
    ("blocked", "MOVE_INTENT_SUPPORT"), ("other", "MOVE_INTENT_UNCONFIRMED"),
    ("moved", "MOVE_INTENT_STALE"), ("wrong_scope", "MOVE_INTENT_STALE"),
    ("timeout", "BUSY"),
])
def test_host_unqualified_intent_has_only_read_and_no_wal(tmp_path, monkeypatch, mode, reason):
    asyncio.run(scenario(tmp_path, monkeypatch, mode, reason))


@pytest.mark.parametrize("mode", ["qualified", "mixed"])
def test_host_resolves_only_real_current_direction_then_ordinary_wal(tmp_path, monkeypatch, mode):
    asyncio.run(scenario(tmp_path, monkeypatch, mode, None))


async def scenario(tmp_path, monkeypatch, mode, reason):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "Explore.", []))
    child = IntentChild(journal, mode)

    async def launch(*_args, **_kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
    if mode == "timeout":
        monkeypatch.setattr(v02_live, "_NEXT_PROBE_SECONDS", .05)
    world = LiveBody(CONFIG_WITH_LOOK, journal=journal, operations=frozenset({"MOVE", "LOOK"}))
    stop, worker, session = await started(root, WaitBackend(), world)
    try:
        child.emit("move")
        await session.perception.wait_through(child.seq)
        assert session.perception.body_frame.move_intent_directions
        assert (session.perception.body_frame.walk is None) == (mode != "mixed")
        ref = session.execution._ref()
        invalid = await world.resolve_move_intent(TARGET.replace("d"*64, "a"*64), ref)
        assert invalid.reason == "MOVE_INTENT_STALE" and not child.probes
        resolved = await world.resolve_move_intent(TARGET, ref)
        assert not child.sent and rows(journal.path) == [] and journal.ready()
        assert child.probes == [ref.request_id + ":intent"]
        if reason:
            assert isinstance(resolved, Receipt) and resolved.reason == reason and resolved.sequence is None
            if mode == "timeout":
                assert world._preflight_wait is not None and not world.physical_authority_held
                child.emit("move")
                await session.perception.wait_through(child.seq)
                assert world._preflight_wait is None
        else:
            assert resolved == child.target and valid_frontier_target(resolved)
            await session.perception.wait_through(child.seq)
            action = session.execution.action
            result = await action.run(Skill("MOVE", "MOVE", "StepOpen", resolved), ref)
            assert (result.outcome, result.reason) == ("SUCCESS", "DESTINATION_ARRIVED")
            assert child.sent == ["start", "stop"] and len(rows(journal.path)) == 1 and journal.ready()
    finally:
        stop.set()
        await asyncio.wait_for(worker, 3)


@pytest.mark.parametrize("mode", ["qualified", "still_unknown"])
def test_real_runtime_l1_intent_rebinds_or_retires_same_2089_frame_basis(tmp_path, monkeypatch, mode):
    from test_v02_a2 import until
    from test_v02_b1_stop import events

    class SelectIntent(WaitBackend):
        def __init__(self):
            self.chosen = None
            self.prompts = []

        async def select(self, prompt, identifiers):
            menu = json.loads(prompt)["options"]
            self.prompts.append(menu)
            # The model proxy chooses a genuine displayed option, not a
            # fabricated grant or hand-built execution request.
            for key, row in menu.items():
                if (self.chosen is None and row != "DEFER"
                        and row["skill"]["target"].startswith("intent:")):
                    self.chosen = row
                    return key
            return identifiers[-1]

    async def case():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "Explore.", []))
        child = IntentChild(journal, mode)
        backend = SelectIntent()

        async def launch(*_args, **_kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
        body = LiveBody(CONFIG_WITH_LOOK, journal=journal, operations=frozenset({"MOVE", "LOOK"}))
        stop, worker, session = await started(root, backend, body, explore_regions=True)
        try:
            child.emit("move")
            expected = "DESTINATION_ARRIVED" if mode == "qualified" else "MOVE_INTENT_MODEL_UNSUPPORTED"
            await until(lambda: any(row["reason"] == expected for row in events(session, "RUN_ENDED")))
            assert backend.chosen["exploration_move"]["first_step"] == "UNCONFIRMED"
            assert len([p for p in child.probes if p.endswith(":intent")]) == 1
            if mode == "qualified":
                assert child.sent == ["start", "stop"] and journal.ready()
                assert len(rows(journal.path)) == 1
            else:
                await until(lambda: not session.execution.runs)
                assert not child.sent and not rows(journal.path)
                prior = len(backend.prompts)
                for _ in range(2089):
                    child.emit("move")
                await session.perception.wait_through(child.seq)
                await asyncio.sleep(.01)
                assert len(backend.prompts) <= prior + 1
                assert len([p for p in child.probes if p.endswith(":intent")]) == 1
                assert not child.sent and not rows(journal.path) and journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(case())


def test_wire_mixed_real_and_unconfirmed_directions_are_distinct():
    row = observation()
    foot = row["snapshot"]["footing"]
    foot["walk"]["frontiers"] = [dict(control="left", dx=foot["dx"], dz=foot["dz"])]
    row["snapshot"].update(walk_qualification="CANDIDATE", walk_intents=[WIRE])
    assert decode(row).snapshot.walk_intents[0].control == "forward"
    row["snapshot"]["walk_intents"] = [WIRE | dict(control="left")]
    with pytest.raises(MineflayerAdapterProtocolError):
        decode(row)


@pytest.mark.parametrize(("mode", "expected"), [
    ("qualified", "DESTINATION_ARRIVED"),
    ("still_unknown", "MOVE_INTENT_MODEL_UNSUPPORTED"),
    ("other", "MOVE_INTENT_UNCONFIRMED"),
    ("wrong_scope", "MOVE_INTENT_STALE"),
    ("changed_danger", "MOVE_INTENT_STALE"),
    ("hold", "HOLD"),
])
def test_l1_unknown_retreat_takes_read_only_path_before_physical_authority(tmp_path, monkeypatch, mode, expected):
    from dataclasses import replace

    from adapters.mineflayer.python_protocol import MineflayerEntityFact, MineflayerPosition
    from test_v02_a2 import until
    from test_v02_b1_stop import events

    class ThreatChild(IntentChild):
        def __init__(self, journal, mode):
            self.test_mode = mode
            super().__init__(journal, "qualified" if mode in {"changed_danger", "hold"} else mode)

        def emit(self, kind, request_id=None):
            super().emit(kind, request_id)
            # The synchronous fixture emitter appends exactly one row.
            # Decorate the just-emitted tail, not an earlier queued spawn.
            row = self.inbox._queue.pop()
            changed = self.test_mode == "changed_danger" and self.read_seen
            origin = row.snapshot.position
            attacker = MineflayerEntityFact(
                8 if changed else 7, "zombie", "hostile", 4.,
                MineflayerPosition(origin.x, origin.y, origin.z-4),
                born_seq=self.seq if changed else 1,
            )
            snapshot = replace(row.snapshot, nearby_entities=(attacker,),
                               nearby_entities_coverage=replace(row.snapshot.nearby_entities_coverage,
                                                               candidate_count=1))
            self.inbox._queue.append(replace(row, snapshot=snapshot))

        async def send_observe(self, key, *, settled_step=None, destination=None):
            if key.endswith(":intent") and self.test_mode == "hold":
                self.probes.append(key)
                raise OSError("fixture read ownership uncertain")
            return await super().send_observe(key, settled_step=settled_step, destination=destination)

    class SelectRetreatIntent(WaitBackend):
        chosen = None

        async def select(self, prompt, identifiers):
            menu = json.loads(prompt)["options"]
            for key, row in menu.items():
                if (self.chosen is None and row != "DEFER"
                        and row.get("action_motive") == "RETREAT"
                        and row["skill"]["target"].startswith("intent:")):
                    self.chosen = row
                    return key
            return identifiers[-1]

    async def case():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "Retreat.", []))
        child, backend = ThreatChild(journal, mode), SelectRetreatIntent()

        async def launch(*_args, **_kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
        body = LiveBody(CONFIG_WITH_LOOK, journal=journal, operations=frozenset({"MOVE", "LOOK"}))
        stop, worker, session = await started(root, backend, body, explore_regions=True)
        try:
            child.emit("move")
            await until(lambda: backend.chosen is not None)
            await until(lambda: any(row["reason"] == expected for row in events(session, "RUN_ENDED")))
            assert backend.chosen["exploration_move"]["first_step"] == "UNCONFIRMED"
            assert len([p for p in child.probes if p.endswith(":intent")]) == 1
            assert [row["target"] for row in events(session, "SELECTED")] == [TARGET]
            if mode == "qualified":
                assert child.sent == ["start", "stop"] and journal.ready()
                assert len(rows(journal.path)) == 1
            else:
                assert not child.sent and not rows(journal.path)
                if mode == "hold":
                    assert body.physical_authority_held
                else:
                    assert journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())
