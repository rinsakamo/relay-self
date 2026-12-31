"""Definite physical pre-dispatch loss through actual Runtime and SQLite WAL."""

import asyncio

import pytest

from adapters.mineflayer import v02_effects, v02_sleep
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerEffectResult
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records, setup
from test_v02_c_sleep import SETTINGS, SelectSleep, SleepChild


@pytest.mark.parametrize("operation", ["EAT", "ATTACK", "SLEEP"])
def test_disappeared_binding_after_reservation_before_send(tmp_path, monkeypatch, operation):
    async def scenario():
        root = tmp_path / "self"
        if operation == "SLEEP":
            journal = EffectJournal.create(root / "world.sqlite3", create(root, "fixture", []))
            child = SleepChild(journal, "natural")
            body = LiveBody(SETTINGS, journal=journal, operations=frozenset({"SLEEP"}))

            async def launch(*a, **kw):
                return child

            monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
            module = v02_sleep
            backend = SelectSleep()

            def change():
                child.ok = False
        else:
            body, child = setup(
                root, monkeypatch, "eat" if operation == "EAT" else "hit", [operation]
            )
            journal = body.journal
            module = v02_effects
            backend = MockBackend()

            def change():
                if operation == "EAT":
                    child.bread = 0
                else:
                    child.npc = None

        original = module.joined_io
        admitted = asyncio.Event()

        async def after_reserve(func, *args, **kw):
            result = await original(func, *args, **kw)
            if func == journal.prepare_effect:
                assert (
                    len(records(journal)) == 1 and records(journal)[0][2] == "PREPARED_UNRESOLVED"
                )
                await admitted.wait()
                change()
                child.emit("health")
                await session.perception.wait_through(child.seq)
            return result

        monkeypatch.setattr(module, "joined_io", after_reserve)
        stop, worker, session = await started(root, backend, body)
        admitted.set()
        try:
            await until(lambda: events(session, "RUN_ENDED"))
            r = events(session, "RUN_ENDED")[0]
            assert r["outcome"] is None and r["reason"] == "STALE_TARGET"
            assert not child.sent
            assert records(journal) == []
            assert not body._hold and journal.ready()
            print(operation, "sent=0 WAL=0 HOLD=False")
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


@pytest.mark.parametrize("dispatch", [None, "NOT_APPLIED"])
def test_explicit_pre_effect_attack_rejection_requires_typed_proof(tmp_path, monkeypatch, dispatch):
    async def scenario():
        root = tmp_path / "self"
        body, child = setup(root, monkeypatch, "hit", ["ATTACK"])

        async def rejected(key, *, witness, entity_id, seen_since):
            child.sent.append("attack-request")
            child.npc = None
            child.seq += 1
            child.inbox.put_nowait(
                MineflayerEffectResult(
                    "native", child.seq, key, "attack_entity", "rejected", "stale_mob", dispatch
                )
            )
            child.emit("entities")

        monkeypatch.setattr(child, "send_attack_entity", rejected)
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            await until(lambda: events(session, "RUN_ENDED"))
            r = events(session, "RUN_ENDED")[0]
            assert child.sent == ["attack-request"]
            if dispatch:
                assert r["outcome"] is None and r["reason"] == "STALE_TARGET"
                assert records(body.journal) == [] and not body._hold
            else:
                assert r["outcome"] == "UNKNOWN" and r["reason"] == "HOLD"
                assert (
                    len(records(body.journal)) == 1
                    and records(body.journal)[0][2] == "PREPARED_UNRESOLVED"
                )
                assert body._hold
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


@pytest.mark.parametrize("stage", ["MOVE_LOST", "MOVE_NOT_APPLIED", "MOVE_UNKNOWN"])
def test_move_boundary_and_new_grant(tmp_path, monkeypatch, stage):
    from adapters.mineflayer import v02_move
    from test_v02_b2_move import rows
    from test_v02_c_move_destination_runtime import configured
    from test_v02_c_walk_runtime import Trace

    async def scenario():
        root, journal, child, body = configured(tmp_path, monkeypatch, "arrival")
        traced = []
        monkeypatch.setattr(v02_move.trace, "emit", lambda event, **detail: traced.append((event, detail)))
        original = v02_move.joined_io
        model = Trace(choose="MOVE")
        admitted = asyncio.Event()

        async def after_reserve(func, *args, **kw):
            result = await original(func, *args, **kw)
            if func == journal.reserve and stage == "MOVE_LOST":
                await admitted.wait()
                child.site = None
                model.choose = None
                child.emit("move")
                await session.perception.wait_through(child.seq)
            return result

        monkeypatch.setattr(v02_move, "joined_io", after_reserve)

        async def reject(key, **kw):
            child.sent.append("start")
            model.choose = None
            child.site = None
            child.seq += 1
            child.inbox.put_nowait(
                MineflayerEffectResult(
                    "native",
                    child.seq,
                    key,
                    "set_control",
                    "rejected",
                    "move_start_SUBJECT_NO_CURRENT_MATCH",
                    "NOT_APPLIED" if stage == "MOVE_NOT_APPLIED" else None,
                )
            )

        if stage != "MOVE_LOST":
            monkeypatch.setattr(child, "send_set_control", reject)

        async def stop_only(key, *, witness):
            # A STOP ACK permits the independent read, not an inferred release.
            # DestinationChild tracks which requests got a STOP before accepting
            # :after; it emits no control_release evidence here.
            child.stops.add(key.rsplit(":", 1)[0])
            child.sent.append("stop")
            child.ack(key, "clear_controls")

        monkeypatch.setattr(child, "send_clear_controls", stop_only)
        stop, worker, session = await started(root, model, body)
        admitted.set()
        try:
            await until(lambda: events(session, "RUN_ENDED"))
            r = events(session, "RUN_ENDED")[0]
            if stage == "MOVE_LOST":
                assert any(event == "world.move_denial" and detail["phase"] == "BEFORE_START"
                           and detail["seq"] is not None and detail["reason"] == "NO_MATCHING_GRANT"
                           for event, detail in traced)
            else:
                assert any(event == "world.dispatch_phase" and detail.get("phase") == "START_REPLY"
                           and detail.get("native_reason") == "move_start_SUBJECT_NO_CURRENT_MATCH"
                           and detail["before_seq"] < detail["seq"] for event, detail in traced)
            if stage == "MOVE_UNKNOWN":
                assert r["reason"] == "HOLD" and body._hold
                assert len(rows(journal.path)) == 1 and child.sent == ["start", "stop"]
                assert sum(":after:" in key for key in child.probes) == 1
                return
            assert r["reason"] == "STALE_TARGET" and not body._hold and journal.ready()
            assert not rows(journal.path)
            assert child.sent == (["start"] if stage == "MOVE_NOT_APPLIED" else [])
            child.site = child.offer(child.seq + 1)
            child.emit("move")
            await session.perception.wait_through(child.seq)
            assert session.perception.body_frame.walk is not None
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


def test_eat_second_rejection_with_prior_equip_is_still_unknown(tmp_path, monkeypatch):
    async def scenario():
        root = tmp_path / "self"
        body, child = setup(root, monkeypatch, "eat", ["EAT"])

        async def rejected(key, *, witness):
            assert child.sent == ["equip"]
            child.sent.append("consume-request")
            child.seq += 1
            child.inbox.put_nowait(
                MineflayerEffectResult(
                    "native",
                    child.seq,
                    key,
                    "consume_held",
                    "rejected",
                    "stale_food",
                    "NOT_APPLIED",
                )
            )

        monkeypatch.setattr(child, "send_consume_held", rejected)
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            await until(lambda: events(session, "RUN_ENDED"))
            assert events(session, "RUN_ENDED")[0]["reason"] == "HOLD"
            assert body._hold and records(body.journal)[0][2] == "PREPARED_UNRESOLVED"
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


def test_repeated_cancel_during_actual_reservation_writer_is_fenced(tmp_path, monkeypatch):
    import threading

    async def scenario():
        root = tmp_path / "self"
        body, child = setup(root, monkeypatch, "eat", ["EAT"])
        committed, release = threading.Event(), threading.Event()
        original = body.journal.prepare_effect

        def gated(*a, **kw):
            original(*a, **kw)
            committed.set()
            assert release.wait(3)

        monkeypatch.setattr(body.journal, "prepare_effect", gated)
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            assert await asyncio.to_thread(committed.wait, 2)
            assert len(records(body.journal)) == 1
            run = next(iter(session.execution.runs.values()))
            run.task.cancel()
            await asyncio.sleep(0.01)
            run.task.cancel()
            await asyncio.sleep(0.01)
            assert not run.task.done() and not child.sent
            release.set()
            await until(lambda: run.task.done())
            assert records(body.journal) == [] and body.journal.ready() and not body._hold
            assert not child.sent
        finally:
            release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


def test_json_wire_proof_explicit_and_only_for_rejection():
    import json

    from adapters.mineflayer.python_protocol import (
        MineflayerAdapterProtocolError,
        parse_mineflayer_line,
    )

    row = dict(
        type="effect_result",
        session_id="native",
        seq=4,
        action_id="req:start",
        effect="set_control",
        result="rejected",
        error="unconfirmed_adjacent_step",
    )
    def parse(v):
        return parse_mineflayer_line(json.dumps(v))
    assert parse(row).dispatch is None
    assert parse(row | {"dispatch": "NOT_APPLIED"}).dispatch == "NOT_APPLIED"
    for update in (
        {"dispatch": None},
        {"dispatch": "UNKNOWN"},
        {"dispatch": True},
        {"dispatch": "NOT_APPLIED", "result": "applied", "error": None},
    ):
        with pytest.raises(MineflayerAdapterProtocolError):
            parse(row | update)


def test_discard_failure_does_not_report_safe_unissued(tmp_path, monkeypatch):
    from adapters.mineflayer.v02_move import MoveHold

    async def scenario():
        root = tmp_path / "self"
        body, child = setup(root, monkeypatch, "hit", ["ATTACK"])
        original = v02_effects.joined_io
        admitted = asyncio.Event()

        async def after_reserve(func, *args, **kw):
            result = await original(func, *args, **kw)
            if func == body.journal.prepare_effect:
                await admitted.wait()
                child.npc = None
                child.emit("entities")
                await session.perception.wait_through(child.seq)
            return result

        monkeypatch.setattr(v02_effects, "joined_io", after_reserve)

        def fail(*a, **kw):
            raise MoveHold("cannot confirm disposal")

        monkeypatch.setattr(body.journal, "discard_unissued_effect", fail)
        stop, worker, session = await started(root, MockBackend(), body)
        admitted.set()
        try:
            await until(lambda: events(session, "RUN_ENDED"))
            assert not child.sent
            assert events(session, "RUN_ENDED")[0]["reason"] == "HOLD"
            assert body._hold and records(body.journal)[0][2] == "PREPARED_UNRESOLVED"
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())
