"""Reverse native contention and immediately fenced keyed reflexes, all offline."""

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessIOError
from adapters.mineflayer.python_protocol import (
    MineflayerEntityHurt,
    MineflayerInventoryItem,
    MineflayerObservation,
)
from relay_v02.decision import Capability
from relay_v02.execution import Action, Execution
from relay_v02.perception import DamageEvent, Frame, Perception, State
from relay_v02.plugins import Receipt, Ref
from relay_v02.runtime import receive
from relay_v02.state import Continuity
from test_v02_a2 import until
from test_v02_b1_stop import started
from test_v02_b2_counter_fixture import NORMAL_FIXTURE_HP, Choices, history, incoming, meter, scene
from test_v02_b2_live_effects import records, setup
from test_v02_b2_self_damage import enqueue


@pytest.mark.parametrize("outcome", ["release", "hold"])
def test_reflex_native_terminal_releases_ordinary_busy_only_with_actual_readback(
    tmp_path, monkeypatch, outcome
):
    root = tmp_path / "self"
    body, child = setup(root, monkeypatch, "eat", ["EAT", "ATTACK"])
    read = child.receive

    async def with_second_food():
        row = await read()
        if isinstance(row, MineflayerObservation):
            inventory = row.snapshot.inventory + (MineflayerInventoryItem("apple", 1, 11),)
            return replace(row, snapshot=replace(row.snapshot, inventory=inventory))
        return row

    child.receive = with_second_food

    async def run():
        backend = Choices(food=True)
        stop, worker, session = await started(
            root, backend, body, dev_counter_min_health=NORMAL_FIXTURE_HP
        )
        p, ordinary = session.perception, session.execution
        stream = session.individual.continuity
        finish_attack = asyncio.Event()
        read_bodies = []
        current = body.confirmed_available

        def readback(*key):
            result = current(*key)
            read_bodies.append((key, result, bool(history(stream, "RUN_ENDED"))))
            return result

        body.confirmed_available = readback

        try:
            await asyncio.wait_for(backend.pick_started.wait(), 1)
            child.npc = 7
            child.emit("entities")
            since = child.seq
            await p.wait_through(since)

            async def attack(key, *, witness, entity_id, seen_since):
                assert (entity_id, seen_since) == (7, since)
                child.sent.append("attack")
                await finish_attack.wait()
                if outcome == "hold":
                    raise MineflayerProcessIOError("no terminal native receipt")
                child.ack(key, "attack_entity")
                child.seq += 1
                child.inbox.put_nowait(MineflayerEntityHurt("native", child.seq, 7, 10, 10, witness))
                # Keep threat and its generation unchanged; there is no state edge
                # here on which an ordinary blocked operation could rely.

            async def equip(key, *, witness, item_name):
                assert witness == child.probes[-1] and item_name == "bread"
                assert [row[:3] for row in records(body.journal)] == [
                    ("ATTACK", f"7:{since}", "OBSERVED"),
                    ("EAT", "bread", "PREPARED_UNRESOLVED"),
                ]
                backend.food = False
                child.sent.append("equip")
                child.ack(key, "equip_item")

            async def consume(key, *, witness):
                assert witness == child.probes[-1] and child.sent == ["attack", "equip"]
                child.sent.append("consume")
                child.ack(key, "consume_held")
                child.bread, child.food = 0, 15

            child.send_attack_entity = attack
            child.send_equip_item, child.send_consume_held = equip, consume
            enqueue(child, seen=since)
            await until(lambda: child.sent == ["attack"])
            backend.finish_pick.set()
            await until(lambda: "EAT" in ordinary.busy and not ordinary.runs)
            await until(lambda: not ordinary.pending.is_set() and not ordinary.recognition.locked())
            blocked = [
                e for e in history(stream, "RUN_ENDED", "Execution")
                if e["skill_id"] == "EAT" and e["reason"] == "BUSY"
            ]
            (prior,) = blocked
            assert child.sent == ["attack"]
            assert read_bodies == [(("EAT", p.self_id, p.session_id), False, False)]
            finish_attack.set()
            await until(lambda: history(stream, "RUN_ENDED"))
            (terminal,) = history(stream, "RUN_ENDED")
            assert p.get("HostileEntity").state.value == 7
            assert p.get("HostileSeenSince").state.value == since
            expected = outcome == "release"
            assert read_bodies[-1] == (("EAT", p.self_id, p.session_id), expected, True)
            assert len(read_bodies) == 2

            if expected:
                assert terminal["reason"] == "OBSERVED_HIT" and "EAT" not in ordinary.busy
                await until(lambda: any(
                    e["skill_id"] == "EAT" and e["reason"] == "OBSERVED_CONSUMPTION"
                    for e in history(stream, "RUN_ENDED", "Execution")
                ))
                (new,) = [
                    e for e in history(stream, "RUN_ENDED", "Execution")
                    if e["skill_id"] == "EAT" and e["reason"] == "OBSERVED_CONSUMPTION"
                ]
                assert new["request_id"] != prior["request_id"]
                assert new["before_sequence"] >= terminal["after_sequence"]
                assert child.sent == ["attack", "equip", "consume"]
                assert [row[:3] for row in records(body.journal)] == [
                    ("ATTACK", f"7:{since}", "OBSERVED"), ("EAT", "bread", "OBSERVED")
                ]
            else:
                await asyncio.sleep(0)
                assert terminal["reason"] == "HOLD"
                assert "EAT" in ordinary.busy and not ordinary.pending.is_set()
                assert child.sent == ["attack"] and not body.journal.ready()
                assert [row[:3] for row in records(body.journal)] == [
                    ("ATTACK", f"7:{since}", "PREPARED_UNRESOLVED")
                ]
        finally:
            finish_attack.set()
            backend.finish_pick.set()
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(run())


def test_current_release_rechecks_only_live_body_and_sets_pending_only_on_key_removal():
    p = Perception("self", "session")
    stop = asyncio.Event()
    cap = Capability(p, None)
    cap.operations = {"EAT", "ATTACK"}
    reads = []
    offered = set()

    def confirmed(operation, self_id, session_id):
        reads.append((operation, self_id, session_id))
        return operation in offered

    world = SimpleNamespace(confirmed_available=confirmed)
    cognition = SimpleNamespace(stop=stop, context=SimpleNamespace())
    owner = Execution(cap, cognition, Action(world, cap), Continuity())
    ref = Ref("self", "session", "run", "request")
    p.receive(meter(p, 1))
    owner._watch_busy("EAT", p.sequence)
    owner._watch_busy("ATTACK", p.sequence)
    offered.add("EAT")
    reads.clear()

    for bad, generation in (
        (replace(ref, self_id="other"), 0), (replace(ref, session_id="other"), 0), (ref, -1),
    ):
        owner.recheck_body_availability(bad, generation)
    stop.set()
    owner.recheck_body_availability(ref, 0)
    stop.clear()
    assert not reads and not owner.pending.is_set() and set(owner.busy) == {"EAT", "ATTACK"}

    owner.recheck_body_availability(ref, 0)
    assert owner.pending.is_set() and set(owner.busy) == {"ATTACK"}
    owner.pending.clear()
    owner.recheck_body_availability(ref, 0)
    assert not owner.pending.is_set()

    p.receive(Frame(p.self_id, p.session_id, 2, 2, (State("BodyHealth", 0),), body_change="DIED"))
    offered.add("ATTACK")
    reads.clear()
    owner.recheck_body_availability(ref, p.body_epoch)
    p.receive(replace(meter(p, 3, since=3), body_change="RESTORED"))
    owner.recheck_body_availability(ref, 0)  # Old body, SAME session.
    assert not reads and not owner.pending.is_set() and set(owner.busy) == {"ATTACK"}
    owner.recheck_body_availability(ref, p.body_epoch)
    assert owner.pending.is_set() and not owner.busy
    owner.pending.clear()
    reads.clear()
    owner.recheck_body_availability(ref, p.body_epoch)
    assert not reads and not owner.pending.is_set()

    # Publication ahead of registration remains safe via the existing read on BUSY latch.
    owner._watch_busy("EAT", p.sequence)
    assert owner.pending.is_set() and not owner.busy


def test_death_cancels_all_keyed_tasks_before_ordinary_barrier_and_does_not_re_cancel():
    async def run():
        p, cap, body, stream, reflex = scene()
        run_action = body.operate
        in_cleanup = set()
        allow_cleanup = asyncio.Event()
        allow_invalidation = asyncio.Event()
        at_invalidation = asyncio.Event()
        observing = asyncio.Event()
        watched = {}
        mailbox = asyncio.Queue()

        async def action(op, target, ref):
            if target == "7:1":
                return Receipt(ref, None, "BUSY")  # An already completed earlier run.
            try:
                return await run_action(op, target, ref)
            except asyncio.CancelledError:
                in_cleanup.add(target)
                await allow_cleanup.wait()
                assert asyncio.current_task().cancelling() == 1
                raise

        async def next_frame():
            observing.set()
            return await mailbox.get()

        async def first_ordinary_wait():
            assert not p.body_available and p.body_epoch == 1
            assert len(watched) == 3 and all(task.cancelling() == 1 for task in watched.values())
            at_invalidation.set()
            await allow_invalidation.wait()

        body.operate = action
        body.observe = next_frame
        session = SimpleNamespace(
            perception=p, reflex=reflex, supported_operations={"ATTACK"},
            execution=SimpleNamespace(
                invalidate_body=first_ordinary_wait, capability=cap, pending=asyncio.Event(),
                observe_decision_opportunities=lambda: None,
            ),
            individual=SimpleNamespace(continuity=stream),
        )
        p.receive(meter(p, 1))
        incoming(p, 2)
        await until(lambda: len(history(stream, "RUN_ENDED")) == 1)
        p.receive(meter(p, 3, entity=8, since=3))
        incoming(p, 4, DamageEvent(8, 3))
        await until(lambda: len(body.calls) == 1)
        p.receive(meter(p, 5, entity=9, since=5))
        incoming(p, 6, DamageEvent(9, 5))
        await until(lambda: len(body.calls) == 2)

        reader = asyncio.create_task(receive(body, session))
        try:
            await observing.wait()
            # Wake reader first; the third task is registered, but cannot enter first.
            mailbox.put_nowait(Frame(
                p.self_id, p.session_id, 9, 9, (State("BodyHealth", 0),), body_change="DIED"
            ))
            p.receive(meter(p, 7, entity=10, since=7))
            incoming(p, 8, DamageEvent(10, 7))
            watched.update(reflex._runs)
            await asyncio.wait_for(at_invalidation.wait(), 1)
            await until(lambda: in_cleanup == {"8:3", "9:5"})
            assert ("ATTACK", "10:7") not in body.calls
            restored = replace(meter(p, 10, since=10), body_change="RESTORED")
            mailbox.put_nowait(restored)
            allow_invalidation.set()
            await asyncio.sleep(0)  # close() joins without re-canceling dispatch cleanup.
            assert p.sequence == 9 and not p.body_available
            assert all(task.cancelling() == 1 for task in watched.values())
            allow_cleanup.set()
            await asyncio.wait_for(p.wait_through(10), 1)
            assert p.body_available and p.body_epoch == 1
            start, ended = history(stream, "RUN_STARTED"), history(stream, "RUN_ENDED")
            assert [e["target"] for e in start] == ["7:1", "8:3", "9:5"]
            assert {e["target"]: e["reason"] for e in ended} == {
                "7:1": "BUSY", "8:3": "CANCELLED_AFTER_DISPATCH", "9:5": "CANCELLED_AFTER_DISPATCH",
            }
            assert all(e["body_epoch"] == 0 for e in ended) and not reflex.running
            assert len({e["run_id"] for e in ended}) == 3

            assert incoming(p, 11, DamageEvent(7, 10))
            await until(lambda: body.calls[-1] == ("ATTACK", "7:10"))
            await reflex.close()  # Normal close also drains while the body is still live.
            assert not reflex.running and p.body_available
            (current,) = history(stream, "RUN_ENDED")[3:]
            assert current["target"] == "7:10" and current["body_epoch"] == 1
        finally:
            allow_cleanup.set()
            allow_invalidation.set()
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
            await reflex.close()

    asyncio.run(run())
