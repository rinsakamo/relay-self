import asyncio
import json
from dataclasses import replace
from threading import Event

import pytest

from relay_v02.look import LookEntity, LookInterest, LookTerrain
from relay_v02.memory import memory
from relay_v02.plugins import Receipt
from relay_v02.storage import create, restore
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c2_question import QuestionBackend
from test_v02_c_explore_runtime import RegionWorld, quiet_one


@pytest.mark.parametrize("selection", ["question", "defer", "empty", "stale", "unrelated-frames", "invalid"])
def test_look_enters_one_normal_question(tmp_path, selection):
    async def scenario():
        root = tmp_path / "self"
        create(root, "観測をもとに考える。", [])
        world = RegionWorld(20, 0)
        world.walk = world.source = None
        world.sheep = selection != "empty"
        backend = QuestionBackend(mode="hold" if selection in ("stale", "unrelated-frames") else "normal")
        begin = backend._http

        def choose(path, payload=None):
            result = begin(path, payload)
            if path == "/v1/chat/completions" and "grammar" in payload and selection in ("defer", "invalid"):
                options = backend.selects[-1]["options"]
                if any(row != "DEFER" and row["skill"]["skill_id"] == "QUESTION"
                       for row in options.values()):
                    result["choices"][0]["message"]["content"] = (
                        "invalid" if selection == "invalid"
                        else next(key for key, val in options.items() if val == "DEFER")
                    )
            return result

        backend._http = choose
        stop, worker, session = await started(root, backend, world, explore_regions=True)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) >= 1)
            if selection == "question":
                await until(lambda: len(events(session, "RUN_ENDED")) == 2)
                assert events(session, "RUN_ENDED")[-1]["reason"] == "QUESTION_REGISTERED"
                request, = backend.requests
                goal = json.loads(request["messages"][1]["content"])["goal"]
                assert goal["observed_look"]["subject"] == {"kind": "sheep"}
                question_id = events(session, "RUN_ENDED")[-1]["question_id"]
                assert question_id
            elif selection in ("stale", "unrelated-frames"):
                await until(backend.dispatched.is_set)
                if selection == "stale":
                    world.look = replace(world.look, epoch=2)
                    await quiet_one(session, world)
                else:
                    for _ in range(65):
                        await quiet_one(session, world)
                backend.release.set()
                await until(lambda: len(events(session, "RUN_ENDED")) >= 2)
                stale = events(session, "RUN_ENDED")[1]
                if selection == "unrelated-frames":
                    # No change in the retained LOOK evidence: unrelated frame
                    # traffic cannot make the pending question historical.
                    assert stale["reason"] == "QUESTION_REGISTERED" and stale["outcome"] == "SUCCESS"
                    record = session.memory.inspect(stale["question_id"])["payload"]
                    assert record["observation"]["observed_look"]["subject"] == {"kind": "sheep"}
                    assert "historical_context" not in record["observation"]
                else:
                    assert stale["reason"] == "STALE_QUESTION"
                    assert "question_id" not in stale and session.memory.inspect(stale["request_id"]) is None
            elif selection == "defer":
                await until(lambda: session.execution.defers == 1)
            elif selection == "invalid":
                await until(lambda: len(backend.selects) == 3 and
                            session.execution.cognition.latest.get("status") == "INVALID_IDENTIFIER")
            for _ in range(8):
                await quiet_one(session, world)
            if selection not in ("stale", "unrelated-frames"):
                assert len(backend.selects) == (1 if selection == "empty" else 3 if selection == "invalid" else 2)
            if selection in ("empty", "defer", "invalid"):
                assert backend.requests == []
            if selection in ("defer", "invalid"):
                assert session.execution.capability.curiosity_question() is not None
            assert world.operations[0][0] == "LOOK"
        finally:
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 2)
        if selection == "question":
            with memory(root, restore(root).self_id) as db, db._lock:
                row = db._db.execute("SELECT payload FROM records WHERE id=?", (question_id,)).fetchone()
                assert json.loads(row[0])["observation"]["observed_look"] == goal["observed_look"]

    asyncio.run(scenario())


def test_retained_evidence_uses_scope_identity_and_not_frame_age():
    from relay_v02.look import LookView
    from relay_v02.observations import EnvironmentCell
    from relay_v02.perception import Frame

    scope = "minecraft:overworld", 1
    subject = LookEntity(2, 1, "sheep", (0, 64, -23))
    source = LookInterest(scope, 10, subject)
    frame = Frame("x", "y", 11, 1, ())
    assert source.present(frame)
    assert source.present(replace(frame, sequence=75))
    assert source.present(replace(frame, sequence=10000))
    assert not source.present(replace(frame, look_focus=LookView(
        *scope, 0, (0, 64, 0), entities=(replace(subject, born_seq=10),)
    )))
    terrain = LookInterest(scope, 10, LookTerrain("chest", 0, 64, -8, "chest"))
    assert not terrain.present(replace(frame, environment_cells=(
        EnvironmentCell(*scope, 0, 64, -8, "air"),
    )))


def test_look_sample_never_offers_question_before_terminal_or_after_hold(tmp_path):
    async def scenario():
        class HeldLook(RegionWorld):
            async def operate(self, operation, target, ref):
                await super().operate(operation, target, ref)
                sampled.set()
                await release.wait()
                return Receipt(ref, None, "HOLD")

        sampled, release = asyncio.Event(), asyncio.Event()
        root = tmp_path / "self"
        create(root, "観測をもとに考える。", [])
        world = HeldLook(20, 0)
        world.walk = world.source = None
        world.sheep = True
        backend = QuestionBackend()
        stop, worker, session = await started(root, backend, world, explore_regions=True)
        try:
            await sampled.wait()
            await session.perception.wait_through(world.sequence)
            for _ in range(8):
                await asyncio.sleep(0)
            assert len(backend.selects) == 1
            assert session.execution.capability.curiosity_question() is None
            release.set()
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            assert events(session, "RUN_ENDED")[0]["reason"] == "HOLD"
            for _ in range(8):
                await quiet_one(session, world)
            assert not backend.requests and len(backend.selects) == 1
        finally:
            release.set()
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(scenario())


def test_l1_selected_look_question_waits_for_confirmed_calm_without_polling(tmp_path, monkeypatch):
    from relay_v02 import dev_trace
    from relay_v02.perception import State

    async def scenario():
        class ThreatWorld(RegionWorld):
            danger = False

            async def observe(self):
                frame = await super().observe()
                return replace(frame, percepts=tuple(
                    State("Threat", 1) if self.danger and row.type == "Threat" else row
                    for row in frame.percepts
                ))

        root = tmp_path / "self"
        create(root, "観測をもとに考える。", [])
        world = ThreatWorld(20, 0)
        world.walk = world.source = None
        world.sheep = True
        backend = QuestionBackend()
        begin = backend._http
        entered, released = Event(), Event()
        rejected = []

        def choose(path, payload=None):
            result = begin(path, payload)
            if (
                path == "/v1/chat/completions" and "grammar" in payload
                and len(backend.selects) == 2
            ):
                entered.set()
                assert released.wait(3)
            return result

        def track(event, **kwargs):
            if event == "execution.not_applied":
                rejected.append(kwargs["reason"])

        backend._http = choose
        monkeypatch.setattr(dev_trace, "emit", track)
        stop, worker, session = await started(root, backend, world, explore_regions=True)
        try:
            await until(entered.is_set)
            world.danger = True
            await quiet_one(session, world)
            assert session.perception.get("Threat").state.value == 1
            released.set()
            await until(lambda: rejected == ["RECHECK_UNAVAILABLE"])
            for _ in range(8):
                await quiet_one(session, world)
            assert len(backend.selects) == 2 and not backend.requests

            # The first fresh confirmed calm observation restores the still
            # valid question; do not race an external backend thread or force a
            # pending signal after this legitimate decision edge.
            world.danger = False
            await quiet_one(session, world)
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            assert session.perception.get("Threat").state.value == 0
            assert events(session, "RUN_ENDED")[-1]["reason"] == "QUESTION_REGISTERED"
            assert session.execution.capability.curiosity_question() is None
            for _ in range(8):
                await quiet_one(session, world)
            assert len(backend.selects) == 3 and len(backend.requests) == 1
        finally:
            released.set()
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(scenario())


def test_look_question_without_l2_input_can_be_considered_later(tmp_path, monkeypatch):
    from relay_v02.decision import Context

    async def scenario():
        root = tmp_path / "self"
        create(root, "観測をもとに考える。", [])
        world = RegionWorld(20, 0)
        world.walk = world.source = None
        world.sheep = True
        backend = QuestionBackend()
        compile_input = Context.compile_question
        calls = 0

        def temporarily_unavailable(self, *args):
            nonlocal calls
            calls += 1
            return None if calls == 1 else compile_input(self, *args)

        monkeypatch.setattr(Context, "compile_question", temporarily_unavailable)
        stop, worker, session = await started(root, backend, world, explore_regions=True)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            assert events(session, "RUN_ENDED")[-1]["reason"] == "NO_QUESTION_RESULT"
            assert not backend.requests and calls == 1
            assert session.execution.capability.curiosity_question() is not None
            for _ in range(4):
                await quiet_one(session, world)
            assert len(backend.selects) == 2
            session.execution.pending.set()
            await until(lambda: len(events(session, "RUN_ENDED")) == 3)
            assert events(session, "RUN_ENDED")[-1]["reason"] == "QUESTION_REGISTERED"
            assert len(backend.requests) == 1 and calls == 2
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(scenario())


def test_timed_out_l1_does_not_consume_look_question(tmp_path):
    from test_v02_b1_stop import ControlledInference

    class SlowQuestionChoice(QuestionBackend):
        slow = None

        def begin_select(self, prompt, identifiers):
            data = json.loads(prompt)
            if self.slow is None and any(
                row != "DEFER" and row["skill"]["skill_id"] == "QUESTION"
                for row in data["options"].values()
            ):
                self.slow = ControlledInference()
                self.slow.proof.set_result(True)
                return self.slow
            return super().begin_select(prompt, identifiers)

    async def scenario():
        root = tmp_path / "self"
        create(root, "観測をもとに考える。", [])
        world = RegionWorld(20, 0)
        world.walk = world.source = None
        world.sheep = True
        backend = SlowQuestionChoice()
        stop, worker, session = await started(
            root, backend, world, inference=0.3, explore_regions=True,
        )
        try:
            execution = session.execution
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            assert backend.slow.stop_calls == 1
            # A confirmed stop now permits one ordinary fresh SELECT without
            # a manual pending injection or repeated polling.
            assert events(session, "RUN_ENDED")[-1]["reason"] == "QUESTION_REGISTERED"
            assert len(backend.requests) == 1 and execution.capability.curiosity_question() is None
        finally:
            if backend.slow is not None and not backend.slow.reply.done():
                backend.slow.reply.set_result("A")
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(scenario())


@pytest.mark.parametrize("ending", ["replacement", "world", "invalid-reply"])
def test_aged_admitted_look_still_rejects_later_hard_loss(tmp_path, ending):
    from relay_v02.perception import NearbySubject

    async def scenario():
        class ReplacementWorld(RegionWorld):
            replacement = False

            async def observe(self):
                frame = await super().observe()
                if self.replacement:
                    return replace(frame, nearby_subjects=(NearbySubject(
                        11, frame.sequence, "sheep", (1., 0., 0.), False,
                    ),), nearby_subjects_complete=True, nearby_subjects_range=16.)
                return frame

        root = tmp_path / "self"
        create(root, "対象の根拠を混同しない。", [])
        world = ReplacementWorld(20, 0)
        world.walk = world.source = None
        world.sheep = True
        backend = QuestionBackend(mode="hold", finish="length" if ending == "invalid-reply" else "stop")
        stop, worker, session = await started(root, backend, world, explore_regions=True)
        try:
            await until(backend.dispatched.is_set)
            for _ in range(65):
                await quiet_one(session, world)
            if ending == "replacement":
                world.replacement = True
                await quiet_one(session, world)
                world.replacement = False
                await quiet_one(session, world)
            elif ending == "world":
                world.look = replace(world.look, epoch=2)
                await quiet_one(session, world)
            backend.release.set()
            await until(lambda: len(events(session, "RUN_ENDED")) >= 2)
            question = events(session, "RUN_ENDED")[1]
            expected = "NO_QUESTION_RESULT" if ending == "invalid-reply" else "STALE_QUESTION"
            assert question["reason"] == expected
            assert "question_id" not in question
            assert session.memory.inspect(question["request_id"]) is None
            assert [row[0] for row in world.operations] == ["LOOK"]
        finally:
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(scenario())


def test_generic_look_block_reaches_ordinary_question(tmp_path):
    class GenericRegion(RegionWorld):
        def publish(self, *, probe=None, look=None):
            if look is not None and look.witness is not None:
                look = replace(look, terrain=(LookTerrain("block", 0, 65, -7, "furnace"),))
            return super().publish(probe=probe, look=look)

    async def scenario():
        root = tmp_path / "generic"
        create(root, "観測をもとに考える。", [])
        world = GenericRegion(20, 0)
        world.walk = world.source = None
        backend = QuestionBackend()
        stop, worker, session = await started(root, backend, world, explore_regions=True)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) >= 2)
            assert events(session, "RUN_ENDED")[-1]["reason"] in ("QUESTION_REGISTERED", "QUESTION_HISTORICAL")
            [request] = backend.requests
            assert json.loads(request["messages"][1]["content"])["goal"]["observed_look"]["subject"] == {
                "kind": "block", "block": "furnace",
            }
            for _ in range(8):
                await quiet_one(session, world)
            assert len(backend.requests) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())
