"""Ordinary Runtime wakes on a genuinely restored choice, not on a poll."""
import asyncio
import json
from contextlib import contextmanager
from dataclasses import replace

import pytest

from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import State
from relay_v02.plugins import MockBackend, MockInference, MockWorldBody, Receipt
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started


class Body(MockWorldBody):
    def __init__(self, operations, *, health=20, hunger=20, bread=0, hand=1, rest=0, kinds=()):
        super().__init__()
        self.handlers = dict.fromkeys(operations)
        self.health, self.hunger, self.bread, self.hand, self.rest = health, hunger, bread, hand, rest
        self.kinds = kinds
        self.available = False
        self.readback = []
        self.writes = []
        self.world = "minecraft:overworld"

    def states(self):
        return (
            State("BodyHealth", self.health), State("BodyHunger", self.hunger),
            State("Inventory", self.bread, "bread"), State("Inventory", 0, "apple"),
            State("Threat", 0), State("Stationary", 1), State("Resting", self.rest),
            State("HandReady", self.hand), State("NearbyReady", 1),
        )

    async def observe(self):
        frame = await super().observe()
        dig = "DIG" in self.handlers
        blocks = (ObservedBlock(1, 64, 0, "oak_log" if dig else "chest"),)
        return replace(
            frame, observed_entity_kinds=self.kinds, environment_features=(),
            observed_objects=ObservedObjects(self.world, 1, blocks, ()),
            gather_offers=(("DIG", "dig:" + "1" * 32),) if dig else (),
        )

    def confirmed_available(self, operation, self_id, session_id):
        assert operation == "DIG" and (self_id, session_id) == self.identity
        self.readback.append(self.available)
        return self.available

    async def operate(self, operation, target, ref):
        self.writes.append((operation, target))
        assert operation == "DIG"
        return Receipt(ref, None, "BUSY")


class Backend(MockBackend):
    def __init__(self, *choices, admitted=False):
        self.choices = list(choices)
        self.prompts = []
        self.admitted = admitted
        self.start_question = asyncio.Event()
        self.finish_question = asyncio.Event()
        self.admissions = []

    async def select(self, prompt, identifiers):
        options = json.loads(prompt)["options"]
        assert tuple(options) == identifiers
        self.prompts.append(options)
        chosen = self.choices.pop(0) if self.choices else "DEFER"
        return next(k for k, c in options.items() if (
            c == "DEFER" if chosen == "DEFER" else c != "DEFER" and c["skill"]["skill_id"] == chosen
        ))

    def begin_question(self, request, *, admit, max_tokens=None):
        async def think():
            if self.admitted:
                self.admissions.append(admit())
            self.start_question.set()
            await self.finish_question.wait()
            if not self.admitted:
                self.admissions.append(admit())
            if not self.admissions[-1]:
                return ""
            return '{"result":{"question":"また羊の気配がする？","hypotheses":[]}}'

        return MockInference(asyncio.create_task(think()))


def choices(backend):
    return [
        [c["skill"]["skill_id"] for c in view.values() if c != "DEFER"]
        for view in backend.prompts
    ]


@contextmanager
def ignoring_defer_for_qualification(context):
    """Inspect current rank/qualification, not the already-declined next page.

    No await or cognition request is issued with this test-only projection.
    All current physical authority, repeat gates, and the ordinary fit remain.
    """
    saved = context._deferred_choices
    context._deferred_choices = set()
    try:
        yield
    finally:
        context._deferred_choices = saved


def ordinary_context_fit(context):
    with ignoring_defer_for_qualification(context):
        return context.presentable()


async def unchanged(session, body):
    for _ in range(20):
        await session.perception.wait_through(body.publish())
    await asyncio.sleep(.015)


@pytest.mark.parametrize("loss", [0, None])
@pytest.mark.parametrize("new_choice", [True, False])
def test_declined_top_page_exposes_unoffered_choice_before_readiness_loss(tmp_path, loss, new_choice):
    async def run():
        root = tmp_path / "self"
        create(root, "体力を大事にしながら、周りを確かめたい。", [])
        body = Body(("EAT", "REST"), health=16, hunger=12, bread=1,
                    kinds=("sheep",) if new_choice else ())
        backend = Backend()
        stop, task, session = await started(root, backend, body)
        try:
            await until(lambda: session.execution.defers == (2 if new_choice else 1))
            expected = [["EAT", "REST"], ["QUESTION"]] if new_choice else [["EAT", "REST"]]
            assert choices(backend) == expected
            body.hand = loss
            await session.perception.wait_through(body.publish())
            # Switching between false and unknown is neither a usable hand nor
            # another unpresented choice. Same observations do not wake L1.
            for hand in (loss, 0, None, loss):
                body.hand = hand
                await session.perception.wait_through(body.publish())
            await unchanged(session, body)
            assert choices(backend) == expected
            assert not backend.admissions and not body.writes
        finally:
            stop.set()
            await asyncio.wait_for(task, 2)
    asyncio.run(run())


@pytest.mark.parametrize("released,admitted,still_bound", [
    (True, False, True), (False, False, True), (None, False, True),
    (True, True, True), (True, False, False),
])
def test_confirmed_body_release_is_independent_of_question_admission(
    tmp_path, released, admitted, still_bound,
):
    async def run():
        root = tmp_path / "self"
        create(root, "観測を大切にしながら、使えるものを集めたい。", [])
        body = Body(("DIG",))
        backend = Backend("DIG", "QUESTION", admitted=admitted)
        stop, task, session = await started(root, backend, body)
        try:
            await until(lambda: "DIG" in session.execution.busy and not session.execution.runs)
            assert choices(backend) == [["DIG"]]
            body.kinds = ("sheep",)
            await session.perception.wait_through(body.publish())
            await asyncio.wait_for(backend.start_question.wait(), 2)
            body.kinds, body.available = (), released
            if not still_bound:
                body.hand = 0  # Positive readback does not bind a missing choice.
            await session.perception.wait_through(body.publish())
            backend.finish_question.set()
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            should_wake = released is True and still_bound
            if should_wake:
                await until(lambda: session.execution.defers == 1)
            await unchanged(session, body)
            assert choices(backend) == [["DIG"], ["QUESTION"]] + ([["DIG"]] if should_wake else [])
            assert backend.admissions == [admitted]
            assert ("DIG" in session.execution.busy) is (released is not True)
            assert len(body.writes) == 1  # SELECT, not replay.
            rows = events(session, "RUN_ENDED")
            assert [r["reason"] for r in rows] == [
                "BUSY", "QUESTION_HISTORICAL" if admitted else "STALE_QUESTION",
            ]
            if admitted:
                assert session.memory.inspect(rows[-1]["question_id"])["payload"]["observation"][
                    "historical_context"] == "OBSERVATION_UNSAMPLED"
            else:
                assert "question_id" not in rows[-1]
        finally:
            backend.finish_question.set()
            stop.set()
            await asyncio.wait_for(task, 2)
    asyncio.run(run())


@pytest.mark.parametrize("same_world,was_resting", [(True, True), (False, True), (True, False)])
def test_external_rest_ends_only_on_matching_positive_observation(tmp_path, same_world, was_resting):
    async def run():
        root = tmp_path / "self"
        create(root, "体力を回復したい。", [])
        body = Body(("REST",), health=16, rest=1 if was_resting else None)
        backend = Backend()
        stop, task, session = await started(root, backend, body)
        try:
            if not was_resting:
                # UNKNOWN is not an external rest episode. This scenario may
                # already have offered the same REST while there was no episode.
                await until(lambda: session.execution.defers == 1)
            else:
                await unchanged(session, body)
                assert choices(backend) == []
            count = len(backend.prompts)
            body.rest = None
            await unchanged(session, body)
            assert len(backend.prompts) == count
            if not same_world:
                body.world = "minecraft:the_nether"
            body.rest = 0
            await session.perception.wait_through(body.publish())
            changed = same_world and was_resting
            if changed:
                await until(lambda: session.execution.defers == 1)
            await unchanged(session, body)
            assert len(backend.prompts) == count + changed
            assert all(rows == ["REST"] for rows in choices(backend))
            assert not body.writes
        finally:
            stop.set()
            await asyncio.wait_for(task, 2)
    asyncio.run(run())
