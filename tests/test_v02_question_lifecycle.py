"""Unpresented novelty and Run-owned observation evidence use normal Runtime."""
import asyncio
import json

import pytest

from relay_v02.decision import MISMATCH_GOAL
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, State
from relay_v02.plugins import MockBackend, MockInference, MockWorldBody
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_choice_restoration import Backend, Body, choices, unchanged


@pytest.mark.parametrize("loss", [0, None])
def test_lower_priority_pig_gets_its_own_page_and_is_not_revived_by_cow(tmp_path, loss):
    async def run():
        root = tmp_path / "self"
        create(root, "体調に無理がなければ周りの動物を確かめたい。", [])
        world = Body(("EAT", "REST"), health=16, hunger=12, bread=1, kinds=("pig",))
        backend = Backend()
        stop, task, session = await started(root, backend, world)
        try:
            cap = session.execution.capability
            await until(lambda: session.execution.defers == 2)
            assert choices(backend) == [["EAT", "REST"], ["QUESTION"]]
            # Pig was actually fitted and declined before a fresh cow arrives.
            world.kinds = ("pig", "cow")
            await session.perception.wait_through(world.publish())
            await until(lambda: session.execution.defers == 3)
            world.kinds = ("pig",)
            await session.perception.wait_through(world.publish())
            assert cap.curiosity_question() is None
            world.hand = loss
            await session.perception.wait_through(world.publish())
            await unchanged(session, world)
            assert choices(backend) == [["EAT", "REST"], ["QUESTION"], ["QUESTION"]]
            assert not backend.admissions and not world.writes
        finally:
            stop.set()
            await asyncio.wait_for(task, 2)

    asyncio.run(run())


def test_a_presented_and_deferred_pig_is_not_revived_when_the_cow_leaves(tmp_path):
    async def run():
        root = tmp_path / "self"
        create(root, "新しい動物を見分けたい。", [])
        world, backend = Body((), kinds=("pig",)), Backend()
        stop, task, session = await started(root, backend, world)
        try:
            cap = session.execution.capability
            await until(lambda: session.execution.defers == 1)
            assert cap.curiosity_question() is not None  # DEFER did not delete a current candidate.
            world.kinds = ("pig", "cow")
            await session.perception.wait_through(world.publish())
            await until(lambda: session.execution.defers == 2)
            world.kinds = ("pig",)
            await session.perception.wait_through(world.publish())
            await unchanged(session, world)
            assert choices(backend) == [["QUESTION"], ["QUESTION"]]
            assert cap.curiosity_question() is None and not backend.admissions
        finally:
            stop.set()
            await asyncio.wait_for(task, 2)

    asyncio.run(run())


class MismatchWorld(MockWorldBody):
    def __init__(self):
        super().__init__()
        self.blocks = ("oak_log", "chest")
        self.position = 0

    def publish(self):
        self.sequence += 1
        blocks = tuple(ObservedBlock(x, 64, 2, b) for x, b in enumerate(self.blocks) if b is not None)
        self.frames.put_nowait(Frame(*self.identity, self.sequence, self.sequence * 200, (
            State("BodyHealth", 20), State("BodyHunger", 20), State("Threat", 0),
            State("PositionX", self.position), State("PositionY", 64), State("PositionZ", 0),
        ), observed_objects=ObservedObjects("minecraft:overworld", 1, blocks, ())))
        return self.sequence


class PausedMismatchBackend(MockBackend):
    def __init__(self, posted):
        self.posted = posted
        self.first_preparing = asyncio.Event()
        self.first_release = asyncio.Event()
        self.prompts = []
        self.inputs = []
        self.admissions = []

    async def select(self, prompt, identifiers):
        options = json.loads(prompt)["options"]
        assert list(identifiers) == list(options)
        self.prompts.append(options)
        return next(k for k, c in options.items()
                    if c != "DEFER" and c["goal_id"] == MISMATCH_GOAL)

    def begin_question(self, request, *, admit, max_tokens=None):
        ordinal = len(self.inputs)
        self.inputs.append(json.loads(request.prompt)["goal"]["review_evidence"])

        async def think():
            answer = admit() if self.posted or ordinal else None
            if not ordinal:
                self.first_preparing.set()
                await self.first_release.wait()
            if answer is None:
                answer = admit()
            self.admissions.append(answer)
            return ('{"result":{"question":"なぜ今の観測は前と違ったのか？","hypotheses":[]}}'
                    if answer else "")

        return MockInference(asyncio.create_task(think()))


@pytest.mark.parametrize("posted,first_still_valid,new_evidence", [
    (False, True, True), (True, True, True), (False, False, True),
    (False, True, False), (False, False, False),
])
def test_two_observed_mismatches_recheck_their_own_evidence(
    tmp_path, posted, first_still_valid, new_evidence,
):
    async def run():
        root = tmp_path / "self"
        create(root, "それぞれの変化を混同しない。", [])
        world, backend = MismatchWorld(), PausedMismatchBackend(posted)
        stop, task, session = await started(root, backend, world)
        try:
            world.position = 1
            await session.perception.wait_through(world.publish())
            world.blocks = ("chest", None)
            await session.perception.wait_through(world.publish())
            await asyncio.wait_for(backend.first_preparing.wait(), 2)
            if new_evidence:
                world.blocks = ("chest" if first_still_valid else None, "oak_log")
            elif not first_still_valid:
                world.blocks = ("oak_log", "chest")
            await session.perception.wait_through(world.publish())
            backend.first_release.set()
            number = 2 if new_evidence else 1
            await until(lambda: len(events(session, "RUN_ENDED")) == number)
            await unchanged(session, world)
            ends = events(session, "RUN_ENDED")
            assert len(backend.prompts) == number
            assert backend.admissions == [first_still_valid or posted] + ([True] if new_evidence else [])
            assert ends[0]["reason"] == ("QUESTION_REGISTERED" if first_still_valid else "STALE_QUESTION")
            assert backend.inputs[0]["expected"] == "oak_log" and backend.inputs[0]["observed"] == "chest"
            if first_still_valid:
                previous = session.memory.inspect(ends[0]["question_id"])["payload"]
                assert previous["observation"]["review_evidence"] == backend.inputs[0]
            else:
                assert "question_id" not in ends[0]
            if new_evidence:
                assert ends[1]["reason"] == "QUESTION_REGISTERED"
                assert backend.inputs[1]["expected"] == "chest" and backend.inputs[1]["observed"] == "oak_log"
                current = session.memory.inspect(ends[1]["question_id"])["payload"]
                assert current["observation"]["review_evidence"] == backend.inputs[1]
        finally:
            backend.first_release.set()
            stop.set()
            await asyncio.wait_for(task, 2)

    asyncio.run(run())


def test_admitted_history_does_not_consume_newer_observation_opening(tmp_path):
    async def run():
        root = tmp_path / "self"
        create(root, "別々の観測を混同せず確かめたい。", [])
        world = Body((), kinds=("pig",))
        backend = Backend("QUESTION", "QUESTION", admitted=True)
        stop, task, session = await started(root, backend, world)
        try:
            await asyncio.wait_for(backend.start_question.wait(), 2)
            world.kinds = ()
            await session.perception.wait_through(world.publish())
            world.kinds = ("cow",)
            await session.perception.wait_through(world.publish())
            backend.finish_question.set()
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            rows = events(session, "RUN_ENDED")
            assert [r["reason"] for r in rows] == ["QUESTION_HISTORICAL", "QUESTION_REGISTERED"]
            notes = [session.memory.inspect(r["question_id"])["payload"] for r in rows]
            assert [n["observation"]["observed_nearby_kind"] for n in notes] == ["pig", "cow"]
            assert notes[0]["observation"]["opening_sequence"] < notes[1]["observation"]["opening_sequence"]
            assert notes[0]["observation"]["historical_context"] == "OBSERVATION_UNSAMPLED"
            assert "historical_context" not in notes[1]["observation"]
            assert not world.writes
        finally:
            backend.finish_question.set()
            stop.set()
            await asyncio.wait_for(task, 2)

    asyncio.run(run())
