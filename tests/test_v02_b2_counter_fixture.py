"""Offline COUNTER_ATTACK with the ordinary Action and either fake or scripted native body."""

import asyncio
import json
from dataclasses import replace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessIOError
from adapters.mineflayer.python_protocol import (
    MineflayerEntityHurt,
    MineflayerInventoryItem,
    MineflayerObservation,
)
from relay_v02.decision import Capability
from relay_v02.execution import Action
from relay_v02.perception import DamageEvent, Frame, Perception, State
from relay_v02.plugins import MockBackend, Receipt
from relay_v02.reflex import Reflex
from relay_v02.state import Continuity
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_choices import npc
from test_v02_b2_live_effects import records, setup
from test_v02_b2_self_damage import enqueue

# This threshold belongs to the offline evidence, not a live default.
NORMAL_FIXTURE_HP = 12


def meter(p, seq, *, entity=7, since=1, health=12, **readiness):
    frame = npc(p, seq, entity=entity, since=since, **readiness)
    return replace(frame, percepts=frame.percepts + (State("BodyHealth", health),))


def incoming(p, seq, source=DamageEvent(7, 1), **identity):
    frame = Frame(p.self_id, p.session_id, seq, seq, (), damage=source)
    return p.receive(replace(frame, **identity))


def history(continuity, name, source="Reflex"):
    return [
        row["payload"] for row in continuity.history
        if row["event_type"] == name and row["source"] == source
    ]


class Body:
    def __init__(self):
        self.calls = []
        self.release = asyncio.Event()

    async def operate(self, op, target, ref):
        self.calls.append((op, target))
        await self.release.wait()
        return Receipt(ref, None, "BUSY")


def scene():
    p = Perception("self", "session")
    cap = Capability(p, None)
    cap.operations = {"ATTACK"}
    body, continuity = Body(), Continuity()
    reflex = Reflex(
        Action(body, cap), continuity, asyncio.Event(), counter_min_health=NORMAL_FIXTURE_HP
    )
    p.subscribe_frames(reflex.observe_damage)
    return p, cap, body, continuity, reflex


@pytest.mark.parametrize("case", [
    "unknown-source", "other-source", "old-source-generation", "missing-health",
    "unknown-health", "stale-health", "low-health", "no-authority", "not-ready",
    "foreign", "death",
])
def test_counter_does_not_act_on_unknown_guard_or_ineligible_target(case):
    async def run():
        p, cap, body, continuity, reflex = scene()
        hp = None if case == "unknown-health" else 11 if case == "low-health" else 12
        if case == "missing-health":
            p.receive(npc(p, 1))
        else:
            p.receive(meter(p, 1, health=hp, hand=None if case == "not-ready" else 1))
        if case == "stale-health":
            p.receive(npc(p, 2))
        if case == "old-source-generation":
            p.receive(meter(p, 2, since=2))
        if case == "no-authority":
            cap.operations = frozenset()
        if case == "death":
            assert p.receive(Frame(
                p.self_id, p.session_id, 2, 2, (State("BodyHealth", 0),), body_change="DIED"
            ))
        source = (
            DamageEvent() if case == "unknown-source"
            else DamageEvent(9, 1) if case == "other-source"
            else DamageEvent(7, 1)
        )
        identity = {"session_id": "previous"} if case == "foreign" else {}
        assert incoming(p, 3, source, **identity) == (case not in ("foreign", "death"))
        await asyncio.sleep(0)
        assert reflex.running is None and not body.calls and not continuity.history
        await reflex.close()

    asyncio.run(run())


@pytest.mark.parametrize("change", ["replaced", "readiness", "authority", "low", "rejoin"])
def test_counter_rechecks_body_and_existing_action_admission_before_dispatch(change):
    async def run():
        p, cap, body, continuity, reflex = scene()
        p.receive(meter(p, 1))
        assert incoming(p, 2)
        pending = reflex.running
        assert pending is not None
        if change == "replaced":
            p.receive(meter(p, 3, entity=8, since=3))
        elif change == "readiness":
            p.receive(meter(p, 3, hand=None))
        elif change == "authority":
            cap.operations = frozenset()
        elif change == "low":
            p.receive(meter(p, 3, health=NORMAL_FIXTURE_HP - 1))
        else:
            p.receive(Frame(
                p.self_id, p.session_id, 3, 3, (State("BodyHealth", 0),), body_change="DIED"
            ))
            p.receive(replace(meter(p, 4, since=4), body_change="RESTORED"))
        await pending
        assert not body.calls
        ended = history(continuity, "RUN_ENDED")
        if change in ("replaced", "readiness"):
            assert len(ended) == 1 and ended[0]["reason"] == "STALE_BINDING"
        else:
            assert not ended
        await reflex.close()

    asyncio.run(run())


def test_counter_deduplicates_only_same_pattern_and_binding_while_running():
    async def run():
        p, _, body, continuity, reflex = scene()
        p.receive(meter(p, 1))
        assert incoming(p, 2)
        assert not incoming(p, 2)
        await until(lambda: len(body.calls) == 1)
        assert incoming(p, 3)  # New occurrence, same running pattern and target.
        p.receive(meter(p, 4, entity=8, since=4))
        incoming(p, 5, DamageEvent(8, 4))
        try:
            await until(lambda: len(body.calls) == 2)
            assert body.calls == [("ATTACK", "7:1"), ("ATTACK", "8:4")]
            body.release.set()
            await until(lambda: len(history(continuity, "RUN_ENDED")) == 2)
            assert {e["stimulus_sequence"] for e in history(continuity, "RUN_ENDED")} == {2, 5}
            assert {e["reason"] for e in history(continuity, "RUN_ENDED")} == {"BUSY"}
            assert not history(continuity, "SELECTED")
        finally:
            await reflex.close()

    asyncio.run(run())


class Choices(MockBackend):
    def __init__(self, *, food=False):
        self.food = food
        self.pick_started = asyncio.Event()
        self.finish_pick = asyncio.Event()
        self.prompts = []

    async def select(self, prompt, identifiers):
        data = json.loads(prompt)
        self.prompts.append(data)
        if data["profile"] == "PICK":
            self.pick_started.set()
            await self.finish_pick.wait()
        for key in identifiers:
            option = data["options"][key]
            if option == "DEFER":
                return key
            if data["profile"] == "PICK" and option["skill"]["target"] == "bread":
                return key
            if self.food and data["profile"] == "DECISION" and option["skill"]["operation"] == "EAT":
                return key
        pytest.fail("missing ordinary DEFER")


def test_pinned_minecraft_damage_is_passive_with_default_runtime(tmp_path, monkeypatch):
    root = tmp_path / "self"
    body, child = setup(root, monkeypatch, "hit", ["ATTACK"])

    async def run():
        stop, worker, session = await started(root, Choices(), body)
        try:
            await until(lambda: session.execution.defers == 1)
            stamp = enqueue(child)
            await session.perception.wait_through(stamp.seq)
            await asyncio.sleep(0)
            assert session.perception.get("BodyHealth").state.value == 20
            assert session.reflex.running is None and not child.sent and not records(body.journal)
            assert not history(session.individual.continuity, "RUN_STARTED")
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(run())


def test_counter_uses_real_checked_action_while_ordinary_pick_holds_cognition(tmp_path, monkeypatch):
    root = tmp_path / "self"
    body, child = setup(root, monkeypatch, "eat", ["EAT", "ATTACK"])
    recv = child.receive

    async def receive_with_apple():
        row = await recv()
        if isinstance(row, MineflayerObservation):
            inventory = row.snapshot.inventory + (MineflayerInventoryItem("apple", 1, 11),)
            return replace(row, snapshot=replace(row.snapshot, inventory=inventory))
        return row

    child.receive = receive_with_apple

    async def run():
        backend = Choices(food=True)
        stop, worker, session = await started(
            root, backend, body, dev_counter_min_health=NORMAL_FIXTURE_HP
        )
        p = session.perception
        try:
            await asyncio.wait_for(backend.pick_started.wait(), 1)
            assert session.execution.cognition.slot.locked() and not child.sent
            (ordinary,) = session.execution.runs.values()
            assert ordinary.detail["skill_id"] == "EAT_FOOD"
            assert not ordinary.action_started

            child.npc = 7
            child.emit("entities")
            since = child.seq
            await p.wait_through(since)

            async def attack(key, *, witness, entity_id, seen_since):
                assert (entity_id, seen_since) == (7, since)
                assert [row[:3] for row in records(body.journal)] == [
                    ("ATTACK", f"7:{since}", "PREPARED_UNRESOLVED")
                ]
                child.sent.append("attack")
                child.ack(key, "attack_entity")
                child.seq += 1
                child.inbox.put_nowait(MineflayerEntityHurt("native", child.seq, 7, 10, 10, witness))
                child.npc = None

            child.send_attack_entity = attack
            stamp = enqueue(child, seen=since)
            stream = session.individual.continuity
            await until(lambda: history(stream, "RUN_ENDED"))
            (end,) = history(stream, "RUN_ENDED")
            trace = end["native_evidence"]
            assert (end["pattern_id"], end["target"], end["outcome"], end["reason"]) == (
                "COUNTER_ATTACK", f"7:{since}", "SUCCESS", "OBSERVED_HIT"
            )
            assert end["health_sequence"] == since < stamp.seq == end["stimulus_sequence"]
            assert end["observed_health"] == 20
            assert stamp.seq < trace["before"] < trace["ack"] < trace["after"]
            assert trace["stop"] is None and trace["native_session"] == "native"
            assert len(child.readers) == 1 and child.sent == ["attack"]
            assert [row[:3] for row in records(body.journal)] == [("ATTACK", f"7:{since}", "OBSERVED")]
            assert body.journal.ready() and session.execution.cognition.slot.locked()
            assert ordinary.ref.run_id in session.execution.runs and not history(stream, "SELECTED")

            async def equip(key, *, witness, item_name):
                assert witness == child.probes[-1] and item_name == "bread"
                assert [row[:3] for row in records(body.journal)] == [
                    ("ATTACK", f"7:{since}", "OBSERVED"),
                    ("EAT", "bread", "PREPARED_UNRESOLVED"),
                ]
                child.sent.append("equip")
                child.ack(key, "equip_item")

            async def consume(key, *, witness):
                assert witness == child.probes[-1] and child.sent == ["attack", "equip"]
                child.sent.append("consume")
                child.ack(key, "consume_held")
                child.bread, child.food = 0, 15

            child.send_equip_item, child.send_consume_held = equip, consume
            backend.food = False  # This fixture admits only the original ordinary EAT.
            backend.finish_pick.set()
            await until(lambda: ordinary.ref.run_id not in session.execution.runs)
            (ordinary_end,) = [
                e for e in history(stream, "RUN_ENDED", "Execution")
                if e["run_id"] == ordinary.ref.run_id
            ]
            assert ordinary_end["outcome"] == "SUCCESS" and ordinary_end["reason"] == "OBSERVED_CONSUMPTION"
            assert child.sent == ["attack", "equip", "consume"]
            assert [row[:3] for row in records(body.journal)] == [
                ("ATTACK", f"7:{since}", "OBSERVED"), ("EAT", "bread", "OBSERVED")
            ]
        finally:
            backend.finish_pick.set()
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(run())


def test_counter_stops_at_existing_native_busy_or_hold_without_second_write(tmp_path, monkeypatch):
    root = tmp_path / "self"
    body, child = setup(root, monkeypatch, "eat", ["EAT", "ATTACK"])

    async def run():
        release = asyncio.Event()

        async def held_consume(key, *, witness):
            child.sent.append("consume")
            await release.wait()
            raise MineflayerProcessIOError("fixture uncertain consume")

        child.send_consume_held = held_consume
        stop, worker, session = await started(
            root, Choices(food=True), body, dev_counter_min_health=NORMAL_FIXTURE_HP
        )
        p = session.perception
        try:
            await until(lambda: child.sent == ["equip", "consume"])
            child.npc = 7
            child.emit("entities")
            since = child.seq
            await p.wait_through(since)
            claim = enqueue(child, seen=since)
            stream = session.individual.continuity
            await until(lambda: history(stream, "RUN_ENDED"))
            (busy,) = history(stream, "RUN_ENDED")
            assert (busy["stimulus_sequence"], busy["outcome"], busy["reason"]) == (
                claim.seq, None, "BUSY"
            )
            assert [row[:3] for row in records(body.journal)] == [
                ("EAT", "bread", "PREPARED_UNRESOLVED")
            ]
            release.set()
            await until(lambda: any(e["reason"] == "HOLD" for e in events(session, "RUN_ENDED")))
            await asyncio.sleep(0)
            assert len(history(stream, "RUN_ENDED")) == 1  # No queued BUSY retry.
            second = enqueue(child, seen=since)
            await until(lambda: len(history(stream, "RUN_ENDED")) == 2)
            hold = history(stream, "RUN_ENDED")[1]
            assert (hold["stimulus_sequence"], hold["outcome"], hold["reason"]) == (
                second.seq, "UNKNOWN", "HOLD"
            )
            assert child.sent == ["equip", "consume"] and len(child.readers) == 1
            assert [row[:3] for row in records(body.journal)] == [
                ("EAT", "bread", "PREPARED_UNRESOLVED")
            ]
        finally:
            release.set()
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(run())
