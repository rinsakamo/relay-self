"""Scripted native child only. Real Runtime, journals, admission and post-effect evidence."""

import asyncio
import json
import sqlite3
from dataclasses import replace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerEntityFact,
    MineflayerEntityHurt,
    MineflayerObservation,
)
from adapters.mineflayer.v02_effects import EffectJournal, perform_effect, visible_mob
from adapters.mineflayer.v02_live import LiveBody
from adapters.mineflayer.v02_move import MoveHold
from adapters.mineflayer.v02_native import NativeChannel
from relay_v02.plugins import MockBackend, Ref
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_move import CONFIG, ScriptedChild


def records(journal):
    with sqlite3.connect(journal.path) as db:
        return db.execute("SELECT operation,target,state,evidence FROM effects").fetchall()


class GameChild(ScriptedChild):
    def __init__(self, journal, mode):
        self.npc = None
        super().__init__(journal)
        self.mode = mode
        if mode in (
            "hit", "unattributed", "early-hit", "replacement", "hit-then-gone",
            "actor-replaced", "raw-hurt", "foreign-witness",
        ):
            self.npc = 7
        if mode.startswith("eat"):
            self.food = 10
            self.bread = 2 if mode == "eat-early" else 1
        if mode.startswith("rest"):
            self.health = 12
        self.emit("health")
        self.emit("health")

    async def receive(self):
        item = await super().receive()
        if (
            self.npc is not None
            and isinstance(item, MineflayerObservation)
            and not (item.kind == "entities" and item.snapshot.position.x == 8)
        ):
            position = replace(item.snapshot.position, x=item.snapshot.position.x + 1.2)
            mob = MineflayerEntityFact(self.npc, "zombie", "hostile", 1.2, position)
            coverage = replace(item.snapshot.nearby_entities_coverage, candidate_count=1)
            item = replace(
                item,
                snapshot=replace(
                    item.snapshot, nearby_entities=(mob,), nearby_entities_coverage=coverage
                ),
            )
        return item

    async def send_equip_item(self, key, *, witness, item_name):
        assert records(self.journal) == [("EAT", "bread", "PREPARED_UNRESOLVED", None)]
        assert witness == self.probes[-1] and item_name == "bread"
        self.sent.append("equip")
        if self.mode == "eat-early":
            self.bread, self.food = 1, 15
            self.emit("inventory")
        self.ack(key, "equip_item")

    async def send_consume_held(self, key, *, witness):
        assert self.sent == ["equip"] and witness == self.probes[-1]
        self.sent.append("consume")
        if self.mode == "eat-pipe":
            from adapters.mineflayer.process_session import MineflayerProcessIOError

            raise MineflayerProcessIOError("scripted EPIPE")
        self.ack(key, "consume_held")
        if self.mode in ("eat", "eat-fractional", "eat-slow"):
            if self.mode == "eat-slow":
                for _ in range(40):
                    self.emit("health")
            self.bread = 0
            self.food = 15.2 if self.mode == "eat-fractional" else 15

    async def send_attack_entity(self, key, *, witness, entity_id, seen_since):
        assert seen_since == 1
        assert records(self.journal)[0][2] == "PREPARED_UNRESOLVED"
        assert entity_id == self.npc and witness == self.probes[-1]
        self.sent.append("attack")
        if self.mode != "early-hit":
            self.ack(key, "attack_entity")
        if self.mode == "replacement":
            self.x = 8
            self.emit("entities")  # A gone
            self.x = 9
            self.emit("entities")  # B appeared with the same integer ID
        self.seq += 1
        self.inbox.put_nowait(
            MineflayerEntityHurt(
                "native",
                self.seq,
                self.npc,
                None if self.mode == "unattributed" else 11 if self.mode == "actor-replaced" else 10,
                11 if self.mode == "actor-replaced" else 10,
                None
                if self.mode in ("unattributed", "raw-hurt")
                else "other:before" if self.mode == "foreign-witness" else witness,
            )
        )
        if self.mode == "early-hit":
            self.ack(key, "attack_entity")
        if self.mode == "hit-then-gone":
            self.x = 8
            self.emit("entities")
        elif self.mode != "replacement":
            self.npc = None


def setup(root, monkeypatch, mode, operations):
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "fixture", []))
    child = GameChild(journal, mode)

    async def launch(*args, **kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    body = LiveBody(CONFIG, journal=journal, operations=frozenset(operations))
    return body, child


@pytest.mark.parametrize(
    "mode", ["eat", "eat-no-change", "eat-early", "eat-fractional", "eat-slow", "eat-pipe"]
)
def test_eat_needs_consumption_not_only_two_acks(tmp_path, monkeypatch, mode):
    root = tmp_path / "self"
    body, child = setup(root, monkeypatch, mode, ["EAT"])

    async def case():
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            await until(lambda: events(session, "RUN_ENDED"))
            event = events(session, "RUN_ENDED")[0]
            assert child.sent == (["equip"] if mode == "eat-early" else ["equip", "consume"])
            assert len(child.readers) == 1
            ((_, _, state, evidence),) = records(body.journal)
            if mode in ("eat", "eat-slow"):
                assert state == "OBSERVED" and event["outcome"] == "SUCCESS"
                assert json.loads(evidence)["facts"] == {"count": [1, 0], "hunger": [10, 15]}
                assert body.journal.ready()
            else:
                assert state == "PREPARED_UNRESOLVED" and event["outcome"] == "UNKNOWN"
                assert not body.journal.ready()
                with pytest.raises(MoveHold):
                    body.journal.reserve(
                        Ref(body.journal.self_id, "other", "r", "different"), "native", "forward"
                    )
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
            if mode == "eat-pipe":
                assert body._hold and not body.restart_safe

    asyncio.run(case())


def test_normal_shutdown_during_effect_reservation_refuses_before_send(tmp_path, monkeypatch):
    import threading

    root = tmp_path / "self"
    body, child = setup(root, monkeypatch, "eat", ["EAT"])
    entered, release = threading.Event(), threading.Event()
    original = body.journal.prepare_effect

    def gated(*args, **kwargs):
        original(*args, **kwargs)
        entered.set()
        assert release.wait(2)

    monkeypatch.setattr(body.journal, "prepare_effect", gated)

    async def case():
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            assert not body.journal.ready() and not child.sent
            stop.set()
        finally:
            release.set()
            await asyncio.wait_for(worker, 3)
        event, = events(session, "RUN_ENDED")
        assert (event["outcome"], event["reason"]) == (None, "STOPPING_BEFORE_START")
        assert not child.sent and not records(body.journal) and body.journal.ready()
        assert body.restart_safe

    asyncio.run(case())


@pytest.mark.parametrize("mode", ["rest-recover", "rest-interrupt", "rest-injury"])
def test_current_wait_and_stationary_evidence_are_distinct_from_recovery(
    tmp_path, monkeypatch, mode
):
    root = tmp_path / "self"
    body, child = setup(root, monkeypatch, mode, ["REST"])

    async def case():
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            await until(lambda: body._resting and any(k.endswith(":rest") for k in child.probes))
            assert not child.sent and not events(session, "RUN_ENDED")
            child.health = 20
            if mode == "rest-interrupt":
                child.x += 1
            if mode == "rest-injury":
                child.health = 14
                child.emit("health")
                child.health = 13
            child.emit("move")
            await until(lambda: events(session, "RUN_ENDED"))
            ended = events(session, "RUN_ENDED")[0]
            assert ended["reason"] == (
                "RESTED_RECOVERED" if mode == "rest-recover" else "REST_INTERRUPTED"
            )
            assert ended["outcome"] == ("SUCCESS" if mode == "rest-recover" else "FAILED")
            assert not child.sent and not records(body.journal)
            if mode != "rest-injury":  # Changed health may admit a separate recovery decision.
                assert not body._resting
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(case())


@pytest.mark.parametrize(
    "mode",
    [
        "hit", "unattributed", "early-hit", "replacement", "hit-then-gone",
        "actor-replaced", "raw-hurt", "foreign-witness",
    ],
)
def test_game_npc_observation_requires_this_actor_not_disappearance(tmp_path, mode):
    async def case():
        journal = EffectJournal.create(tmp_path / "world.sqlite3", "individual")
        child = GameChild(journal, mode)
        channel = NativeChannel(child)
        channel.accept(await channel.read())
        assert visible_mob(channel.latest) == 7
        (mob,) = channel.latest.snapshot.nearby_entities
        replaced = replace(
            channel.latest.snapshot, nearby_entities=(replace(mob, entity_type="player"),)
        )
        assert visible_mob(replace(channel.latest, snapshot=replaced)) is None
        ref = Ref(journal.self_id, "session", "run", "request")

        async def reader():
            while True:
                item = await channel.read()
                if isinstance(item, MineflayerObservation):
                    channel.accept(item)

        pump = asyncio.create_task(reader())
        try:
            action = perform_effect(
                channel, journal, ref, "ATTACK", "7:1", lambda row: visible_mob(row) == 7
            )
            if mode in ("hit", "hit-then-gone"):
                receipt = await asyncio.wait_for(action, 2)
                assert receipt.outcome == "SUCCESS" and receipt.reason == "OBSERVED_HIT"
                facts = json.loads(records(journal)[0][3])["facts"]
                assert (facts["actor"], facts["actor_spawn"], facts["witness"]) == (
                    10, 1, "request:before"
                )
            else:
                with pytest.raises(MoveHold, match="independently observed"):
                    await asyncio.wait_for(action, 2)
                assert not journal.ready()
            assert child.sent == ["attack"]
        finally:
            pump.cancel()
            await asyncio.gather(pump, return_exceptions=True)

    asyncio.run(case())


def test_current_hostile_candidate_reaches_one_correlated_npc_hit(tmp_path, monkeypatch):
    root = tmp_path / "self"
    body, child = setup(root, monkeypatch, "hit", ["ATTACK"])

    async def case():
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            await until(lambda: events(session, "RUN_ENDED"))
            event = events(session, "RUN_ENDED")[0]
            assert child.sent == ["attack"]
            assert event["target"] == "7:1" and event["reason"] == "OBSERVED_HIT"
            assert session.perception.get("Threat").state.value == 0
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(case())


@pytest.mark.parametrize("delayed", [False, True])
def test_rest_cancel_acknowledges_late_probe_and_publishes_exit(tmp_path, monkeypatch, delayed):
    from relay_v02.perception import Perception

    body, child = setup(tmp_path / "self", monkeypatch, "rest-idle", ["REST", "EAT"])
    ref = Ref(body.journal.self_id, "session", "run", "request")
    p = Perception(ref.self_id, ref.session_id)
    withheld = asyncio.Event()

    async def probe(key):
        child.probes.append(key)
        if delayed and key == "request:rest":
            withheld.set()
            return
        if delayed and key == "request:cancel":
            child.emit("probe", "request:rest")
        child.emit("probe", key)

    child.send_observe = probe

    async def feed():
        while True:
            p.receive(await body.observe())

    async def case():
        await body.connect(ref.self_id, ref.session_id)
        reader = asyncio.create_task(feed())
        try:
            await until(lambda: p.sequence == 3)
            waiter = asyncio.create_task(body.operate("REST", "self", ref))
            await until(lambda: body._resting and "request:rest" in child.probes)
            if delayed:
                assert withheld.is_set()
            else:
                await until(lambda: p.get("Resting").state.value == 1)
            bad = await body.operate("EAT", "apple", replace(ref, request_id="bad"))
            assert bad.reason == "STALE_TARGET" and not body._interrupt.is_set()
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(waiter, 1)
            assert body.channel.live and not body._resting and not body._hold
            assert child.probes[-1] == "request:cancel" and not child.sent
            assert not reader.done()
            assert p.get("Resting").state.value == 0
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
            await body.close()

    asyncio.run(case())


@pytest.mark.parametrize(
    "name,reason,after,expected",
    [
        ("EAT", "OBSERVED_CONSUMPTION", (15, 0), "SUCCESS"),
        ("EAT", "OBSERVED_CONSUMPTION", (10, 0), "UNKNOWN"),
        ("EAT", "OBSERVED_CONSUMPTION", (15, 1), "UNKNOWN"),
        ("EAT", "OBSERVED_CONSUMPTION", (None, 0), "UNKNOWN"),
        ("EAT", "OBSERVED_HIT", (15, 0), "UNKNOWN"),
        ("EAT", None, (15, 0), "UNKNOWN"),
        ("EAT", " ", (15, 0), "UNKNOWN"),
        ("EAT", "HOLD", (15, 0), "UNKNOWN"),
        ("REST", "REST_INTERRUPTED", (12, 1), "UNKNOWN"),
        ("REST", "RESTED_RECOVERED", (12, 1), "SUCCESS"),
        ("REST", "RESTED_RECOVERED", (12, 0), "UNKNOWN"),
        ("REST", "RESTED_RECOVERED", (9, 1), "UNKNOWN"),
        ("REST", "RESTED_NO_RECOVERY", (10, 1), "SUCCESS"),
        ("REST", "RESTED_NO_RECOVERY", (11, 1), "UNKNOWN"),
    ],
)
def test_typed_result_cannot_contradict_the_exact_probe(name, reason, after, expected):
    from types import SimpleNamespace

    from relay_v02.decision import Skill
    from relay_v02.execution import Action
    from relay_v02.perception import Frame, Perception, State
    from relay_v02.plugins import ObservedReceipt

    p = Perception("self", "session")
    ref = Ref("self", "session", "run", "request")
    eating = name == "EAT"
    skill = Skill(
        name, name, "BodyHunger" if eating else "BodyHealth", "bread" if eating else "self"
    )

    def observe(sequence, values):
        states = tuple(
            State(field, value, subject)
            for (field, subject), value in zip(skill.evidence_fields(), values, strict=True)
        )
        probe = "request:before" if sequence == 2 else None
        p.receive(Frame("self", "session", sequence, sequence, states, native_probe=probe))

    observe(1, (8, 2 if eating else 1))

    async def send(operation, target, sent):
        observe(2, (10, 1))
        observe(5, after)
        return ObservedReceipt(
            sent, 5, reason, operation, target, "native", 2, 3 if eating else None, None, "SUCCESS"
        )

    action = Action(
        SimpleNamespace(operate=send, native_session="native"), SimpleNamespace(perception=p)
    )
    assert asyncio.run(action.run(skill, ref)).outcome == expected


def test_late_equip_ack_does_not_settle_or_kill_observation_only_continuity(tmp_path, monkeypatch):
    from relay_v02.perception import Perception

    body, child = setup(tmp_path / "self", monkeypatch, "eat", ["EAT"])
    ref = Ref(body.journal.self_id, "session", "run", "request")
    p = Perception(ref.self_id, ref.session_id)

    async def equip(key, **unused):
        child.sent.append(key)

    async def feed():
        while True:
            p.receive(await body.observe())

    async def case():
        child.send_equip_item = equip
        await body.connect(ref.self_id, ref.session_id)
        reader = asyncio.create_task(feed())
        try:
            await until(lambda: p.sequence == 3)
            task = asyncio.create_task(body.operate("EAT", "bread", ref))
            await until(lambda: child.sent)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            child.ack("request:equip_item", "equip_item")
            child.emit("health")
            await until(lambda: p.sequence == child.seq)
            assert not reader.done() and body.channel.live and body._hold
            assert not body.journal.ready() and child.sent == ["request:equip_item"]
            assert (await body.operate("EAT", "bread", ref)).reason == "HOLD"
            child.ack("request:equip_item", "equip_item")
            with pytest.raises(MoveHold, match="unexpected native response"):
                await asyncio.wait_for(reader, 1)
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
            await body.close()
        assert not body.restart_safe

    asyncio.run(case())


def test_unrelated_preflight_request_cannot_correlate_by_sequence_alone():
    from types import SimpleNamespace

    from relay_v02.decision import EAT
    from relay_v02.execution import Action
    from relay_v02.perception import Frame, Perception, State
    from relay_v02.plugins import ObservedReceipt

    p = Perception("self", "session")
    ref = Ref("self", "session", "run", "request")

    async def operate(operation, target, sent):
        for seq, hunger, count, probe in [
            (2, 10, 1, "other:before"),
            (4, 15, 0, "request:after:0"),
        ]:
            states = (State("BodyHunger", hunger), State("Inventory", count, "bread"))
            p.receive(Frame("self", "session", seq, seq, states, native_probe=probe))
        return ObservedReceipt(
            sent, 4, "OBSERVED_CONSUMPTION", operation, target, "native", 2, 3, None, "SUCCESS"
        )

    action = Action(
        SimpleNamespace(operate=operate, native_session="native"), SimpleNamespace(perception=p)
    )
    assert asyncio.run(action.run(EAT, ref)).outcome == "UNKNOWN"


def test_known_food_without_hand_never_reserves_then_rearms_on_same_inventory(tmp_path, monkeypatch):
    root = tmp_path / "self"
    body, child = setup(root, monkeypatch, "eat", ["EAT"])
    receive = child.receive
    confirmed = False

    async def gated():
        row = await receive()
        if not isinstance(row, MineflayerObservation):
            return row
        # No fresh surroundings: unrelated to eating, never an absent-hostile proof.
        return replace(row, snapshot=replace(row.snapshot, hand_ready=confirmed, nearby_ready=False))

    child.receive = gated

    async def case():
        nonlocal confirmed
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            p = session.perception
            for phase in ("initial", "restored"):
                if phase == "restored":
                    child.health = 0
                    child.emit("death")
                    child.health = 20
                    child.emit("respawn")
                    child.emit("spawn")
                await asyncio.wait_for(p.wait_through(child.seq), 2)
                assert p.get("Inventory", "bread").state.value == 1
                assert not p.confirmed("HandReady") and not p.confirmed("NearbyReady")
                assert not list(session.execution.capability.foods())
                assert not body._eligible("EAT", "bread", body.channel.latest)
                assert not child.sent and not child.probes and not records(body.journal)
            confirmed = True
            child.emit("inventory")
            await until(lambda: records(body.journal) and records(body.journal)[0][2] == "OBSERVED")
            assert child.sent == ["equip", "consume"] and not body._hold
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(case())


def test_hand_loss_at_preflight_does_not_create_ambiguous_reservation(tmp_path, monkeypatch):
    root = tmp_path / "self"
    body, child = setup(root, monkeypatch, "eat", ["EAT"])
    receive = child.receive

    async def gated():
        row = await receive()
        if isinstance(row, MineflayerObservation) and row.kind == "probe":
            return replace(row, snapshot=replace(row.snapshot, hand_ready=False))
        return row

    child.receive = gated

    async def case():
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            await until(lambda: events(session, "RUN_ENDED"))
            assert len(child.probes) == 1 and not child.sent and not records(body.journal)
            assert not body._hold and body.journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(case())


def test_new_spawn_same_integer_id_changes_generation_and_unknown_scope_clears_binding(tmp_path):
    async def case():
        child = GameChild(EffectJournal.create(tmp_path / "world.sqlite3", "self"), "hit")
        channel = NativeChannel(child)
        for _ in range(3):
            channel.accept(await channel.read())
        assert (channel.mob, channel.mob_since) == (7, 1)
        child.emit("entity_renewed")
        channel.accept(await channel.read())
        assert (channel.mob, channel.mob_since) == (7, 4)
        child.emit("entities")
        item = await channel.read()
        channel.accept(replace(item, snapshot=replace(item.snapshot, nearby_ready=False)))
        assert (channel.mob, channel.mob_since) == (None, None)

    asyncio.run(case())


@pytest.mark.parametrize(
    "hand,nearby,allowed",
    [
        (True, True, {"EAT", "MOVE", "ATTACK", "REST"}),
        (True, False, {"EAT"}),
        (False, True, {"MOVE", "REST"}),
        (False, False, set()),
        (None, 1, set()),  # no truthy coercion
    ],
)
def test_hand_and_nearby_scopes_are_independent_availability_not_grants(hand, nearby, allowed):
    from relay_v02.observations import operation_ready

    operations = ("EAT", "MOVE", "ATTACK", "REST")
    assert {op for op in operations if operation_ready(op, hand, nearby)} == allowed


def test_journal_readback_requires_original_actor_target_generation_and_probe(tmp_path):
    from adapters.mineflayer.python_protocol import MineflayerActor
    from adapters.mineflayer.v02_effects import BoundHurt, evidence

    async def case():
        child = GameChild(EffectJournal.create(tmp_path / "world.sqlite3", "self"), "hit")
        before = replace(await child.receive(), kind="probe", seq=4, request_id="op:before")
        after = replace(before, seq=8, request_id="op:after:0")
        hurt = MineflayerEntityHurt("native", 7, 7, 10, 10, "op:before")

        def proof(row=after, event=hurt):
            return evidence("ATTACK", "7:2", before, row, BoundHurt(2, event), 5)

        assert proof()["actor_spawn"] == 1
        assert proof(event=replace(hurt, witness=None)) is None
        assert proof(event=replace(hurt, witness="other:before")) is None
        assert proof(event=replace(hurt, actor_entity_id=11, source_entity_id=11)) is None
        for actor in (None, MineflayerActor(10, 6), MineflayerActor(11, 1)):
            assert proof(row=replace(after, snapshot=replace(after.snapshot, actor=actor))) is None

    asyncio.run(case())


@pytest.mark.parametrize("at_spawn", [True, False])
def test_actor_binding_must_start_at_accepted_spawn_and_stay_current(tmp_path, at_spawn):
    async def case():
        journal = EffectJournal.create(tmp_path / "world.sqlite3", "self")
        channel = NativeChannel(GameChild(journal, "hit"))
        frame = await channel.read()
        if not at_spawn:
            channel.accept(frame)
            frame = await channel.read()
        changed = replace(frame.snapshot.actor, spawn_seq=2)
        with pytest.raises(MoveHold):
            channel.accept(replace(frame, snapshot=replace(frame.snapshot, actor=changed)))
        assert not channel.live and channel.actor is None
        assert not records(journal) and not channel.child.sent

    asyncio.run(case())
