"""Authoritative body transition and late-answer tests without a game or a GPU."""

import asyncio
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest

from adapters.mineflayer.v02_observe import MineflayerObservationBody
from relay_v02.chat import Speech
from relay_v02.classification_profiles import minecraft_food_profile
from relay_v02.control import inspect
from relay_v02.perception import Frame, Perception, State
from relay_v02.plugins import MockBackend, SurvivalWorld
from relay_v02.storage import create, restore
from test_v02_a2 import until
from test_v02_b1_stop import ControlledBackend, events, started
from test_v02_b2_observe import line, setup
from test_v02_b4_chat import ChatBody, TraceChat, seen


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "individual"
    create(path, "私は慎重だ。", ["前からの記憶"])
    return path


def transition(body, change):
    body.sequence += 1
    state = (State("BodyHealth", 0),) if change == "DIED" else body.states()
    body.frames.put_nowait(Frame(*body.identity, body.sequence, 1, state, body_change=change))
    return body.sequence


def test_same_session_discards_old_select_and_recompiles_after_stop_proof(root):
    async def case():
        backend, body = ControlledBackend(), SurvivalWorld(health=20)
        stop, worker, session = await started(root, backend, body)
        p = session.perception
        first = session.individual.generation
        await until(lambda: len(backend.requests) == 1)
        old = backend.requests[0]
        await p.wait_through(transition(body, "DIED"))
        await asyncio.wait_for(old.stop_requested.wait(), 2)
        assert p.body_epoch == 1 and not p.body_available
        assert inspect(session, "overview", {})["operations"] == []
        assert p.get("Inventory", "bread").state.value is None
        assert not session.execution.capability.goals
        body.hunger = 4
        body.publish()  # buffered pre-spawn facts are not accepted
        body.hunger = 7
        await p.wait_through(transition(body, "RESTORED"))
        old.reply.set_result("A")  # same bread still present, but selected by an old body
        assert p.body_available and len(backend.requests) == 1
        old.proof.set_result(True)
        await until(lambda: len(backend.requests) == 2)
        assert old.stop_calls == 1 and backend.prompts[-1]["current"]["hunger"] == 7
        assert not events(session, "SELECTED") and body.bread == 1
        assert session.individual.generation == first
        backend.requests[1].reply.set_result("B")
        await until(lambda: session.execution.defers == 1)
        stop.set()
        await asyncio.wait_for(worker, 3)
        restored = restore(root)
        assert restored.understanding.entries == session.individual.understanding.entries
        assert restored.soul == session.individual.soul
        history = restored.continuity.history
        assert [e["event_type"] for e in history] == [
            "SESSION_STARTED",
            "BODY_DIED",
            "BODY_RESTORED",
        ]
        assert {e["session_id"] for e in history} == {session.session_id}
        with closing(sqlite3.connect(root / "memory.sqlite3")) as db:
            ids = {r[0] for r in db.execute("SELECT id FROM records WHERE kind='EXPERIENCE'")}
        assert ids == {session.session_id + ":" + e["event_id"] for e in history[1:]}

    asyncio.run(case())


def test_old_chat_reply_and_earlier_speech_cannot_be_replayed(root):
    async def case():
        backend, body = TraceChat(choose="CHAT"), ChatBody()
        backend.think_gate = asyncio.Event()
        stop, worker, session = await started(root, backend, body)
        first = Speech(10, "青い箱？", "player-A", "route-A")
        await seen(session, body, first)
        await until(lambda: backend.thinks)
        await session.perception.wait_through(transition(body, "DIED"))
        await session.perception.wait_through(transition(body, "RESTORED"))
        backend.think_gate.set()
        assert not body.sent
        await seen(session, body, first, Speech(11, "赤い箱？", "player-B", "route-B"))
        await until(lambda: body.sent)
        assert [b.speech.sequence for b, *_ in body.sent] == [11]
        assert [event["reason"] for event in events(session, "RUN_ENDED")] == [
            "CANCELLED",
            "CHAT_SENT",
        ]
        stop.set()
        await asyncio.wait_for(worker, 2)

    asyncio.run(case())


def test_pending_physical_run_cancelled_before_new_body_observations(root):
    class WaitingBody(SurvivalWorld):
        async def before_apply(self, operation):
            await asyncio.Event().wait()

    async def case():
        body = WaitingBody(health=20)
        stop, worker, session = await started(root, MockBackend(), body)
        await until(lambda: body.held)
        transition(body, "DIED")
        body.hunger = 20
        await session.perception.wait_through(transition(body, "RESTORED"))
        assert not body.held and not session.execution.runs
        (ended,) = events(session, "RUN_ENDED")
        assert ended["outcome"] == "UNKNOWN" and ended["reason"] == "CANCELLED_AFTER_DISPATCH"
        assert ended["after"]["bread"] is None and body.bread == 1
        stop.set()
        await asyncio.wait_for(worker, 2)

    asyncio.run(case())


def test_malformed_transition_does_not_mutate_cache_and_health_zero_is_not_a_death():
    p = Perception("self", "session")
    first = Frame("self", "session", 1, 0, (State("BodyHealth", 0),))
    assert p.receive(first) and p.body_available
    with pytest.raises(ValueError, match="unconfirmed body"):
        p.receive(replace(first, sequence=2, body_change="RESTORED"))
    assert p.sequence == 1 and p.body_epoch == 0
    assert p.receive(replace(first, sequence=2, body_change="DIED"))
    assert not p.receive(replace(first, sequence=3))
    assert not p.receive(replace(first, sequence=9, session_id="wrong", body_change="RESTORED"))
    with pytest.raises(ValueError, match="unconfirmed body"):
        p.receive(replace(first, sequence=4, body_change="RESTORED"))
    assert p.sequence == 2 and not p.body_available


def test_mineflayer_receives_death_and_only_fresh_synced_spawn(monkeypatch, tmp_path):
    original, proc = setup(
        monkeypatch,
        tmp_path,
        line(1, "spawn"),
        line(2, "death", health=0),
        line(3, "health"),
        line(4, "respawn"),
        line(5, "inventory"),
        line(6, "spawn", health=19, inventory=[]),
        ack_seq=7,
    )

    async def case():
        body = MineflayerObservationBody(
            original.config, bridge_path=original.bridge_path, allow_respawn=True
        )
        assert await body.connect("self", "session") == frozenset()
        first, death, fresh = [await body.observe() for _ in range(3)]
        assert first.sequence == 1 and first.body_change is None
        assert death.sequence == 2 and death.body_change == "DIED"
        assert death.percepts == (State("BodyHealth", 0),)
        assert fresh.sequence == 6 and fresh.body_change == "RESTORED"
        assert [m.value for m in fresh.percepts[:3]] == [19, 7, 20]
        assert {m.subject: m.value for m in fresh.percepts[3:]} == {
            name: 0 for name in minecraft_food_profile()["edible"]
        }
        assert not proc.stdin.writes
        await body.close()

    asyncio.run(case())


def test_missing_respawn_is_bounded(monkeypatch, tmp_path):
    original, _ = setup(monkeypatch, tmp_path, line(1, "spawn"), line(2, "death", health=0), ack_seq=3)

    async def case():
        body = MineflayerObservationBody(
            original.config,
            bridge_path=original.bridge_path,
            allow_respawn=True,
            startup_timeout_s=0.1,
        )
        await body.connect("self", "session")
        await body.observe()
        await body.observe()
        with pytest.raises(TimeoutError):
            await body.observe()
        with pytest.raises(ConnectionError, match="not ready"):
            await body.observe()
        await body.close()

    asyncio.run(case())


@pytest.mark.parametrize("new_hunger", [12, 11])
def test_previous_body_failure_never_suppresses_a_restored_candidate(root, new_hunger):
    class WaitingBody(SurvivalWorld):
        calls = 0

        async def before_apply(self, operation):
            self.calls += 1
            await asyncio.Event().wait()

    async def case():
        body = WaitingBody(health=20, hunger=12, bread=1)
        stop, worker, session = await started(root, MockBackend(), body)
        p = session.perception
        try:
            await until(lambda: body.calls == 1)
            transition(body, "DIED")
            body.hunger = new_hunger
            seq = transition(body, "RESTORED")
            await p.wait_through(seq)
            await until(lambda: body.calls == 2)
            assert p.body_since == seq and body.bread == 1
            (old,) = events(session, "RUN_ENDED")
            assert old["reason"] == "CANCELLED_AFTER_DISPATCH"
            assert old["before_sequence"] < seq
            history = session.individual.continuity.history
            refs = tuple(
                e["session_id"] + ":" + e["event_id"]
                for e in history
                if e["event_type"] in ("BODY_DIED", "BODY_RESTORED")
            )
            await until(lambda: all(session.memory.inspect(r) for r in refs))
            entries = [session.memory.inspect(r)["payload"] for r in refs]
            assert [row["event_type"] for row in entries] == ["BODY_DIED", "BODY_RESTORED"]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(case())


def test_first_route_risk_in_restored_body_not_suppressed_by_the_previous_one(root):
    async def case():
        body = SurvivalWorld(health=20, hunger=20, return_margin=1)
        backend = ControlledBackend()
        stop, worker, session = await started(root, backend, body)
        try:
            await until(lambda: len(backend.requests) == 1)
            backend.requests[0].reply.set_result("B")
            await until(lambda: session.execution.defers == 1)
            transition(body, "DIED")
            body.return_margin = None
            await session.perception.wait_through(transition(body, "RESTORED"))
            await until(lambda: not session.execution.pending.is_set())
            body.return_margin = 2
            await session.perception.wait_through(body.publish())
            await until(lambda: len(backend.requests) == 2)
            assert backend.prompts[-1]["current"]["return_margin"] == 2
            backend.requests[1].reply.set_result("B")
            await until(lambda: session.execution.defers == 2)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(case())
