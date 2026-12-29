"""IDLE is an observed opening, not a timer or forced post-DEFER request."""

import asyncio
import json
from dataclasses import replace

import pytest

from relay_v02.budget import CognitionBudgets, RequestBudget
from relay_v02.look import LookView
from relay_v02.memory import memory
from relay_v02.observations import EnvironmentFeature, ObservedBlock, ObservedObjects
from relay_v02.perception import State
from relay_v02.plugins import MockWorldBody
from relay_v02.storage import create, restore
from test_v02_a2 import until
from test_v02_b4_chat import events, running
from test_v02_c2_question import QuestionBackend
from test_v02_choice_restoration import ignoring_defer_for_qualification

ANSWER = {
    "result": {
        "question": "見えている原木を目印にできる？",
        "hypotheses": [
            {"claim": "原木が帰り道の目印になるかもしれない", "prediction": "同じ場所に戻ると原木が見える"}
        ],
    }
}
LOG = ObservedBlock(0, 64, -3, "oak_log")
CHEST = ObservedBlock(1, 64, -3, "chest")


class Scene(MockWorldBody):
    def __init__(self):
        super().__init__()
        self.facts = {
            "BodyHealth": 20, "BodyHunger": 20, "NearbyReady": 1,
            "Stationary": 1, "Threat": 0, "Resting": 0, "Sleeping": 0,
        }
        self.landmarks = ()
        self.look_focus = None
        self.features = None
        self.operations_called = []

    def states(self):
        return tuple(State(kind, value) for kind, value in self.facts.items())

    def publish(self):
        sequence = super().publish()
        frame = self.frames.get_nowait()
        objects = (
            ObservedObjects("minecraft:overworld", 1, self.landmarks, ())
            if self.landmarks else None
        )
        self.frames.put_nowait(replace(frame, observed_objects=objects, environment_features=self.features,
                                       look_focus=self.look_focus))
        return sequence

    async def operate(self, operation, target, ref):
        self.operations_called.append(operation)
        raise AssertionError("IMAGINE is not a physical action")


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "self"
    create(path, "私は控えめに想像する。", ["見たことと推測を区別する。"])
    return path


@pytest.mark.parametrize("configured", [True, False])
def test_idle_imagines_once_with_a_bounded_normal_think_and_retains_only_a_hypothesis(root, configured):
    initial = restore(root).understanding

    async def case():
        backend, world = QuestionBackend(result=ANSWER), Scene()
        stop, worker, session = await running(root, backend, world)
        cognition = session.execution.cognition
        try:
            if configured:
                cognition.configure_budgets(CognitionBudgets(
                    RequestBudget(2800, 1, 2), RequestBudget(2048, 80, 2),
                ))
            assert not backend.selects and not backend.requests
            world.landmarks = (LOG, CHEST)
            await session.perception.wait_through(world.publish())
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            row, = events(session, "RUN_ENDED")
            assert (row["skill_id"], row["outcome"], row["reason"]) == (
                "IMAGINE", "SUCCESS", "IMAGINE_REGISTERED",
            )
            select, = backend.selects
            assert list(select["options"].values())[-1] == "DEFER"
            request, = backend.requests
            prompt = json.loads(request["messages"][1]["content"])
            assert prompt["profile"] == "THINK_IMAGINE"
            assert prompt["soul"] == session.individual.soul.text
            assert prompt["idle_landmark"]["block"] == vars(LOG)
            assert len(request["messages"][1]["content"]) <= (2048 if configured else 4096)
            assert request["max_tokens"] == (80 if configured else 256)
            assert cognition.latest_think["budget"]["max_inference_time"] == (2 if configured else 12)
            assert request["reasoning_effort"] == "none"
            result_schema = request["response_format"]["schema"]
            assert result_schema["required"] == ["result"] and result_schema["additionalProperties"] is False
            hypotheses_schema = result_schema["properties"]["result"]["properties"]["hypotheses"]
            assert hypotheses_schema["maxItems"] == 1
            assert set(hypotheses_schema["items"]["properties"]) == {"claim", "prediction"}
            record = session.memory.inspect(row["question_id"])
            saved = record["payload"]
            assert record["kind"] == "QUESTION"
            assert saved["epistemic_status"] == "HYPOTHETICAL" and saved["source"]["skill_id"] == "IMAGINE"
            assert saved["source"]["request_id"] == row["request_id"]
            assert saved["result"]["hypotheses"][0]["status"] == "UNTESTED"
            assert saved["observation"]["idle_landmark"] == prompt["idle_landmark"]
            for _ in range(7):
                await session.perception.wait_through(world.publish())
            assert len(backend.selects) == len(backend.requests) == 1
            assert not world.operations_called
            assert session.individual.understanding == initial
            return row["question_id"], record
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    key, wanted = asyncio.run(case())
    with memory(root, restore(root).self_id) as db:
        assert db.inspect(key) == wanted


def test_idle_defer_and_absent_readiness_do_not_rearm_but_a_new_subject_can(root):
    async def case():
        backend, world = QuestionBackend(result=ANSWER, mode="defer-first"), Scene()
        stop, worker, session = await running(root, backend, world)
        try:
            world.landmarks = (LOG,)
            world.facts.pop("Threat")
            await session.perception.wait_through(world.publish())
            assert not backend.selects and not backend.requests

            world.facts["Threat"] = 0
            await session.perception.wait_through(world.publish())
            await until(lambda: session.execution.defers == 1)
            for _ in range(6):
                await session.perception.wait_through(world.publish())
            world.landmarks = ()
            await session.perception.wait_through(world.publish())
            world.landmarks = (LOG,)
            await session.perception.wait_through(world.publish())
            assert len(backend.selects) == 1 and not backend.requests

            world.landmarks = (CHEST,)
            await session.perception.wait_through(world.publish())
            await until(lambda: bool(events(session, "RUN_ENDED")))
            assert len(backend.selects) == 2 and len(backend.requests) == 1
            assert not world.operations_called
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


@pytest.mark.parametrize("lost", ["anchor", "threat"])
def test_a_changed_idle_binding_during_inference_cannot_register(root, lost):
    async def case():
        backend, world = QuestionBackend(result=ANSWER, mode="hold"), Scene()
        stop, worker, session = await running(root, backend, world)
        try:
            world.landmarks = (LOG,)
            await session.perception.wait_through(world.publish())
            await until(backend.dispatched.is_set)
            if lost == "anchor":
                world.landmarks = ()
            else:
                world.facts["Threat"] = 1
            await session.perception.wait_through(world.publish())
            backend.release.set()
            await until(lambda: bool(events(session, "RUN_ENDED")))
            row, = events(session, "RUN_ENDED")
            assert row["reason"] == "STALE_IMAGINE"
            assert session.memory.inspect(row["request_id"]) is None and not world.operations_called
        finally:
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_same_topic_current_question_is_not_duplicated_by_idle_imagine(root):
    async def case():
        backend, world = QuestionBackend(result=ANSWER, mode="defer-first"), Scene()
        stop, worker, session = await running(root, backend, world)
        try:
            world.landmarks = (LOG,)
            world.features = (EnvironmentFeature("tree_part", "front", 3),)
            await session.perception.wait_through(world.publish())
            await until(lambda: session.execution.defers == 1)
            view, = backend.selects
            skills = [r["skill"]["skill_id"] for r in view["options"].values() if isinstance(r, dict)]
            assert skills == ["QUESTION"]
            assert not backend.requests and not world.operations_called
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


@pytest.mark.parametrize("operation, state", [("REST", "Resting"), ("SLEEP", "Sleeping")])
@pytest.mark.parametrize("value", [1, None, "not-sent"])
def test_idle_is_not_awake_when_the_declared_rest_or_sleep_signal_is_active_or_unknown(
    root, operation, state, value,
):
    async def case():
        backend, world = QuestionBackend(result=ANSWER), Scene()
        world.handlers[operation] = None  # Only a declared mock profile; no real body operation.
        world.landmarks = (LOG,)
        if value == "not-sent":
            world.facts.pop(state)
        else:
            world.facts[state] = value
        stop, worker, session = await running(root, backend, world)
        try:
            await session.perception.wait_through(world.publish())
            assert all(
                option.skill.skill_id != "IMAGINE"
                for option in session.execution.capability.candidates()
            )
            assert not backend.requests
            world.facts[state] = 0
            await session.perception.wait_through(world.publish())
            await until(lambda: bool(events(session, "RUN_ENDED")))
            assert events(session, "RUN_ENDED")[-1]["reason"] == "IMAGINE_REGISTERED"
            assert not world.operations_called
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_a_low_priority_idle_topic_does_not_evict_two_ordinary_options_or_wake_their_defer(root):
    class WorkingScene(Scene):
        def states(self):
            return (*super().states(), State("Inventory", 1, "bread"),
                    State("ReturnMargin", 3), State("AtShelter", 0))

    async def case():
        backend, world = QuestionBackend(result=ANSWER, mode="defer-first"), WorkingScene()
        world.handlers.update(EAT=None, MOVE=None)
        world.facts["BodyHunger"] = 9
        stop, worker, session = await running(root, backend, world)
        try:
            await until(lambda: session.execution.defers == 1)
            world.landmarks = (LOG,)
            await session.perception.wait_through(world.publish())
            view, options, _ = session.execution.cognition.context.compile(1500)
            assert len(view) <= 1500
            assert {option.skill.skill_id for option in options.values() if option} == {"EAT", "MOVE"}
            assert len(backend.selects) == 1 and not backend.requests and not world.operations_called
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


@pytest.mark.parametrize("output", [
    {"result": ANSWER["result"], "understanding_delta": []},
    {"result": {**ANSWER["result"], "hypotheses": [
        {**ANSWER["result"]["hypotheses"][0], "check": None},
    ]}},
    {"result": {**ANSWER["result"], "hypotheses": [
        {**ANSWER["result"]["hypotheses"][0], "status": "SUPPORTED"},
    ]}},
    {"result": {**ANSWER["result"], "hypotheses": ANSWER["result"]["hypotheses"] * 2}},
])
def test_output_cannot_grow_beyond_one_untested_hypothesis_or_retry(root, output):
    async def case():
        backend, world = QuestionBackend(result=output), Scene()
        stop, worker, session = await running(root, backend, world)
        try:
            world.landmarks = (LOG,)
            await session.perception.wait_through(world.publish())
            await until(lambda: bool(events(session, "RUN_ENDED")))
            row, = events(session, "RUN_ENDED")
            assert row["reason"] == "NO_IMAGINE_RESULT"
            assert session.memory.inspect(row["request_id"]) is None
            await session.perception.wait_through(world.publish())
            assert len(backend.requests) == len(backend.selects) == 1 and not world.operations_called
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_idle_binding_is_rechecked_at_the_shared_backend_dispatch_boundary(root):
    class Preparing(QuestionBackend):
        def _http(self, path, payload=None):
            if path == "/apply-template" and json.loads(payload["messages"][1]["content"])[
                "profile"
            ] == "THINK_IMAGINE":
                self.dispatched.set()
                assert self.release.wait(3)
            return super()._http(path, payload)

    async def case():
        backend, world = Preparing(result=ANSWER), Scene()
        stop, worker, session = await running(root, backend, world)
        try:
            world.landmarks = (LOG,)
            await session.perception.wait_through(world.publish())
            await until(backend.dispatched.is_set)
            world.facts["Stationary"] = 0
            await session.perception.wait_through(world.publish())
            backend.release.set()
            await until(lambda: bool(events(session, "RUN_ENDED")))
            row, = events(session, "RUN_ENDED")
            assert row["reason"] == "STALE_IMAGINE"
            assert not backend.requests and not world.operations_called
            assert session.memory.inspect(row["request_id"]) is None
        finally:
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_look_and_sleep_keep_both_ordinary_slots_when_idle_just_opened(root):
    async def case():
        class DeferEveryPage(QuestionBackend):
            def _http(self, path, payload=None):
                result = super()._http(path, payload)
                if path == "/v1/chat/completions" and "grammar" in payload:
                    options = self.selects[-1]["options"]
                    result["choices"][0]["message"]["content"] = next(k for k, v in options.items() if v == "DEFER")
                return result
        backend, world = DeferEveryPage(result=ANSWER), Scene()
        world.handlers.update(LOOK=None, SLEEP=None)
        world.facts.update(Daylight=0, BedX=0, BedY=64, BedZ=2)
        stop, worker, session = await running(root, backend, world)
        try:
            # A real frame change establishes an ordinary nighttime fatigue motive.
            world.facts.update(BodyHunger=19, Stationary=0)
            await session.perception.wait_through(world.publish())
            world.facts["Stationary"] = 1
            world.landmarks = (LOG,)
            world.look_focus = LookView("minecraft:overworld", 1, 0, (0, 64, 0))
            await session.perception.wait_through(world.publish())
            await until(lambda: session.execution.defers == 1)
            cap = session.execution.capability
            assert {option.skill.skill_id for option in cap.candidates()} == {"LOOK", "SLEEP"}
            with ignoring_defer_for_qualification(session.execution.cognition.context):
                prompt, options, _ = session.execution.cognition.context.compile(1500)
            assert len(prompt) <= 1500 and list(options.values())[-1] is None
            assert {option.skill.skill_id for option in options.values() if option} == {"LOOK", "SLEEP"}
            await until(lambda: session.execution.defers == 2)
            assert [{r["skill"]["skill_id"] for r in page["options"].values() if r != "DEFER"}
                    for page in backend.selects] == [{"LOOK", "SLEEP"}, {"IMAGINE"}]
            assert not backend.requests and not world.operations_called
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())
