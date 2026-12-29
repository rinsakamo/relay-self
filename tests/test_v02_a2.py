"""Exercise the real A1 session with a CPU-only, observable WorldBody."""

import asyncio
import json
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest

from relay_v02.perception import State
from relay_v02.plugins import MockBackend, SurvivalWorld
from relay_v02.runtime import start
from relay_v02.storage import create, restore


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "individual"
    create(path, "私は慎重だ。", ["私の名前はRelayである。"])
    return path


class Trace(MockBackend):
    def __init__(self, *answers):
        self.answers = list(answers)
        self.prompts = []

    async def select(self, prompt, identifiers):
        assert len(prompt) <= 4096
        data = json.loads(prompt)
        self.prompts.append(data)
        assert tuple(data["options"]) == identifiers
        if self.answers:
            return self.answers.pop(0)
        return await super().select(prompt, identifiers)


async def until(predicate):
    async with asyncio.timeout(2):
        while not predicate():
            await asyncio.sleep(0.001)


def exercise(root, world, expected, backend=None, inspect=None):
    backend = backend or Trace()

    async def run():
        before = asyncio.all_tasks()
        stop = asyncio.Event()
        ready = asyncio.Future()
        task = asyncio.create_task(start(root, backend, world, stop, ready.set_result))
        try:
            session = await asyncio.wait_for(ready, 2)
            continuity = session.individual.continuity

            def ended():
                return [
                    e["payload"]
                    for e in continuity.history
                    if e["session_id"] == session.session_id and e["event_type"] == "RUN_ENDED"
                ]

            if inspect:
                await inspect(session)
            await until(lambda: len(ended()) >= len(expected))
            await asyncio.sleep(0.02)
            assert [r["skill_id"] for r in ended()] == expected
        finally:
            stop.set()
            await asyncio.wait_for(task, 3)
        assert not world.connected and not backend.connected and asyncio.all_tasks() == before
        return session, ended()

    return asyncio.run(run())


def experiences(root):
    with closing(sqlite3.connect(root / "memory.sqlite3")) as db:
        return [
            json.loads(row[0])
            for row in db.execute(
                "SELECT payload FROM records WHERE kind='EXPERIENCE' ORDER BY rowid"
            )
        ]


def test_two_runs_from_live_context_and_restart(root):
    initial = restore(root)
    trace = Trace()
    session, runs = exercise(root, SurvivalWorld(), ["EAT", "REST"], trace)
    first, second = trace.prompts
    assert first["soul"] == initial.soul.text and first["understanding"] == [
        "私の名前はRelayである。"
    ]
    assert first["recent"] == [] and first["current"] == dict(
        hunger=12, health=16, bread=1, stationary=1
    )
    assert [o["skill"]["skill_id"] for o in first["options"].values() if o != "DEFER"] == [
        "EAT",
        "REST",
    ]
    assert (
        second["current"]
        == runs[0]["after"]
        == runs[1]["before"]
        == dict(hunger=20, health=16, bread=0, stationary=1)
    )
    assert second["recent"][0]["payload"] == runs[0]
    assert second["options"]["A"]["skill"]["skill_id"] == "REST"
    assert len(second["goals"]) == 1 and second["goals"][0]["goal_id"] == runs[1]["goal_id"]
    assert runs[1]["after"]["health"] == 20 and not session.execution.capability.goals
    assert all(
        r["outcome"] == "SUCCESS" and r["after_sequence"] > r["before_sequence"] for r in runs
    )
    assert runs[0]["run_id"] != runs[1]["run_id"]
    saved = restore(root)
    assert saved.understanding == initial.understanding
    history = saved.continuity.history
    assert [e["event_type"] for e in history] == ["SESSION_STARTED"] + [
        "SELECTED",
        "RUN_STARTED",
        "RUN_ENDED",
    ] * 2
    assert experiences(root) == [history[3], history[6]]
    again = Trace()
    new, _ = exercise(root, SurvivalWorld(), ["EAT", "REST"], again)
    assert new.session_id != session.session_id
    assert again.prompts[0]["recent"] == [history[-1]]
    assert len(experiences(root)) == 4


def test_recovery_first_by_score(root):
    _, runs = exercise(root, SurvivalWorld(health=10, hunger=18), ["REST", "REST", "EAT", "REST"])
    assert runs[0]["identifier"] == "B" and runs[2]["identifier"] == "A"


def test_success_is_not_goal_satisfaction(root):
    session, runs = exercise(root, SurvivalWorld(hunger=4, health=20), ["EAT"])
    assert runs[0]["outcome"] == "SUCCESS"
    (goal,) = session.execution.capability.goals.values()
    assert goal.strength == 0.4 and goal.goal_id == runs[0]["goal_id"]


@pytest.mark.parametrize(
    "settings",
    [
        {"bread": 0},
        {"bread": None},
        {"hunger": None},
        {"hunger": 20},
        {"health": 12, "stationary": 0, "bread": 0},
    ],
)
def test_empty_or_unknown_no_inference(root, settings):
    trace = Trace()
    exercise(root, SurvivalWorld(**({"health": 20} | settings)), [], trace)
    assert not trace.prompts and not experiences(root)


def test_missing_classification_and_unsupported_skill(root):
    with closing(sqlite3.connect(root / "memory.sqlite3")) as db:
        db.execute("delete from records where target_type='bread'")
        db.commit()
    world = SurvivalWorld()
    del world.handlers["REST"]
    trace = Trace()
    session, _ = exercise(root, world, [], trace)
    assert len(session.execution.capability.goals) == 2 and not trace.prompts


@pytest.mark.parametrize("answer", ["C", "a", " A", "A\n", "Z", None, {}, '{"id":"A"}'])
def test_defer_or_two_invalid_select_replies_never_apply_an_action(root, answer):
    defer = answer == "C"
    trace = Trace(answer) if defer else Trace(answer, answer)
    expected_count = 1 if defer else 2
    expected_status = "DEFER" if defer else "INVALID_IDENTIFIER"

    async def terminal(session):
        # Observe the intended decision result before ordinary shutdown. A
        # fixed 20ms sleep can cancel the second mock request under CPU load.
        await until(lambda: len(trace.prompts) >= expected_count
                    and (session.execution.cognition.latest or {}).get("status") == expected_status)

    session, _ = exercise(root, SurvivalWorld(), [], trace, inspect=terminal)
    assert len(trace.prompts) == expected_count
    assert session.execution.defers == int(defer)
    assert session.execution.cognition.latest["status"] == expected_status
    assert len(restore(root).continuity.history) == 1


def test_duplicate_stale_unknown_then_new_change(root):
    trace = Trace("B")
    world = SurvivalWorld(health=20)

    async def observe(session):
        await until(lambda: session.execution.defers == 1)
        first = session.perception.get("BodyHunger").frame
        world.frames.put_nowait(replace(first, percepts=(State("BodyHunger", 20),)))
        world.frames.put_nowait(replace(first, session_id="old", sequence=900))
        world.publish()
        await until(lambda: session.perception.sequence == 2)
        assert len(trace.prompts) == 1
        world.hunger = None
        world.publish()
        await until(lambda: session.perception.sequence == 3)
        assert session.execution.capability.goals and not list(
            session.execution.capability.candidates()
        )
        world.hunger = 12
        world.publish()

    session, _ = exercise(root, world, ["EAT"], trace, observe)
    assert len(trace.prompts) == 2 and session.execution.defers == 0


def test_selected_target_disappears_during_select(root):
    world = SurvivalWorld(health=20)
    gate = asyncio.Event()

    class Delayed(Trace):
        async def select(self, *args):
            answer = await super().select(*args)
            await gate.wait()
            return answer

    backend = Delayed()

    async def remove(session):
        await until(lambda: backend.prompts)
        world.bread = 0
        world.publish()
        await until(lambda: session.perception.sequence == 2)
        gate.set()

    exercise(root, world, [], backend, remove)
    assert len(backend.prompts) == 1 and world.hunger == 12


@pytest.mark.parametrize(
    "fault,expected",
    [("reject", None), ("same", "FAILED"), ("ref", "UNKNOWN"), ("partial", "UNKNOWN")],
)
def test_no_success_from_ack_or_retry_loop(root, fault, expected):
    class Faulty(SurvivalWorld):
        def eat(self, target):
            if fault == "partial":
                self.bread = None
            return fault != "reject"

        async def operate(self, *args):
            reply = await super().operate(*args)
            if fault == "ref":
                return replace(reply, ref=replace(reply.ref, session_id="old"))
            return reply

    trace = Trace()
    session, runs = exercise(root, Faulty(health=20), ["EAT"], trace)
    assert len(trace.prompts) == 1 and runs[0]["outcome"] == expected
    assert session.execution.capability.goals


def test_old_a1_event_and_damaged_run(root):
    exercise(root, SurvivalWorld(), ["EAT", "REST"])
    path = root / "save_b.json"
    data = json.loads(path.read_text())
    data["continuity"]["history"][0].pop("payload")
    path.write_text(json.dumps(data))
    assert restore(root).generation == 2
    data["continuity"]["history"][-1]["payload"]["before"].pop("bread")
    path.write_text(json.dumps(data))
    assert restore(root).generation == 1


def test_fifo_and_memory_are_independent(root, monkeypatch):
    from relay_v02.state import Continuity

    monkeypatch.setattr(Continuity, "max_events", 4)
    exercise(root, SurvivalWorld(), ["EAT", "REST"])
    saved = restore(root).continuity
    assert [e["sequence"] for e in saved.history] == [4, 5, 6, 7]
    assert len(experiences(root)) == 2
    monkeypatch.setattr(Continuity, "max_bytes", sum(saved.size(e) for e in saved.history))
    exercise(root, SurvivalWorld(health=20), ["EAT"])
    assert restore(root).continuity.sequence == 11
    assert len(experiences(root)) == 3


def test_unrelated_change_does_not_reprompt_defer(root):
    trace = Trace("B")
    world = SurvivalWorld(health=20)

    async def change(session):
        await until(lambda: session.execution.defers == 1)
        world.stationary = 0
        world.publish()
        await until(lambda: session.perception.sequence == 2)

    exercise(root, world, [], trace, change)
    assert len(trace.prompts) == 1


def test_budget_never_truncates_soul_or_dispatches_oversize(root):
    (root / "soul.txt").write_text("あ" * 4097)
    backend = Trace()
    exercise(root, SurvivalWorld(), [], backend)
    assert not backend.prompts
