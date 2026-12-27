"""Definite unsubmitted L2 uses ordinary SELECT without retiring valid intent."""

import asyncio
import json
from threading import Event

import pytest

from relay_v02.budget import CognitionBudgets, RequestBudget
from relay_v02.look import LookView
from relay_v02.perception import State
from relay_v02.plugins import ContextOverflow, MockInference, SurvivalWorld
from relay_v02.runtime import start
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import ControlledBackend, events
from test_v02_c2_dream import NOTES, RestBody
from test_v02_c2_question import ANSWER, CONTEXT, QuestionBackend
from test_v02_c_imagine import ANSWER as IMAGINE_ANSWER
from test_v02_c_imagine import LOG, Scene

SOUL = (
    "体調を整えてから、実際に観測した状況について考えたい。"
    "未確認の出来事と仮説を区別し、安全で落ち着いた行動を選ぶ。"
    "相手の事情を尊重し、時には結論を急がず問いを持ち続ける。"
) * 3
ALTERNATIVES = {"QUESTION": "REST", "IMAGINE": "LOOK", "DREAM": "EAT"}


def budgets(chars):
    return CognitionBudgets(RequestBudget(4096, 1, 2), RequestBudget(chars, 128, 2))


def scene(profile):
    if profile == "QUESTION":
        return SurvivalWorld(health=16, hunger=12, bread=0, apple=0, threat=0), []
    if profile == "IMAGINE":
        body = Scene()
        body.handlers["LOOK"] = None
        body.look_focus = LookView("minecraft:overworld", 1, 0, (0, 64, 0))
        body.landmarks = (LOG,)
        return body, []
    body = RestBody(resting=1)
    body.hunger, body.bread = 12, 1
    return body, NOTES


class ThinkBackend(ControlledBackend):
    def __init__(self, *, uncertain=False):
        super().__init__()
        self.posts = []
        self.uncertain = uncertain

    def _generate(self, request, admit, value):
        async def result():
            if not admit():
                return ""
            self.posts.append(request)
            if self.uncertain:
                # Generation may already have been dispatched. A generic
                # ContextOverflow, even with known stop, proves no more.
                raise ContextOverflow("adapter did not prove pre-dispatch")
            return json.dumps(value, ensure_ascii=False)

        return MockInference(asyncio.create_task(result()))

    def begin_question(self, request, *, admit, max_tokens=None):
        return self._generate(request, admit, ANSWER)

    def begin_imagine(self, request, *, admit, max_tokens=None):
        return self._generate(request, admit, IMAGINE_ANSWER)

    def begin_dream(self, request, *, admit, max_tokens=None):
        ids = [v["id"] for v in json.loads(request.prompt)["subjects"]]
        return self._generate(request, admit, {"result": {"evaluated_ids": ids, "changes": []}})


async def opened(root, backend, body, limit):
    stop, ready = asyncio.Event(), asyncio.get_running_loop().create_future()

    def active(session):
        session.execution.cognition.configure_budgets(budgets(limit))
        ready.set_result(session)

    worker = asyncio.create_task(start(root, backend, body, stop, active, interval=60))
    return stop, worker, await asyncio.wait_for(ready, 2)


def options(view):
    return {choice["skill"]["skill_id"]: code for code, choice in view["options"].items() if choice != "DEFER"}


def choose(backend, i, skill=None):
    view = backend.prompts[i]
    value = options(view)[skill] if skill else next(k for k, v in view["options"].items() if v == "DEFER")
    backend.requests[i].reply.set_result(value)


async def unchanged(session, body):
    for _ in range(20):
        await session.perception.wait_through(body.publish())
    await until(lambda: not session.execution.pending.is_set()
                and not session.execution.recognition.locked())


@pytest.mark.parametrize("profile", ALTERNATIVES)
@pytest.mark.parametrize("case", ["tight", "late", "fits"])
def test_select_uses_only_a_fittable_live_think_or_reopens_for_the_alternative(tmp_path, profile, case):
    async def run():
        root = tmp_path / "self"
        backend = ThinkBackend()
        body, notes = scene(profile)
        create(root, SOUL, notes)
        stop, worker, session = await opened(root, backend, body, 532 if case == "tight" else 4096)
        execution, alternate = session.execution, ALTERNATIVES[profile]
        cog = execution.cognition
        try:
            await until(lambda: len(backend.prompts) == 1)
            assert alternate in options(backend.prompts[0])
            if case == "tight":
                assert profile not in options(backend.prompts[0])
                choose(backend, 0)
                await until(lambda: execution.defers == 1)
                assert not events(session, "RUN_ENDED")
            else:
                if case == "late":
                    # Test-only shift between issued menu and L2 compile.
                    # configure_budgets() remains immutable on a live Session.
                    cog._budget = budgets(532)
                    execution.capability.question_budget = cog.budgets.think
                choose(backend, 0, profile)
                await until(lambda: len(backend.prompts) == 2)
                assert alternate in options(backend.prompts[1])
                assert profile not in options(backend.prompts[1])
                choose(backend, 1)
                await until(lambda: execution.defers == 1)
                (result,) = events(session, "RUN_ENDED")
                if case == "late":
                    assert (result["outcome"], result["reason"]) == (None, "THINK_INPUT_BUDGET")
                    assert not result.get("think_admitted") and not result.get("dream_started")
                    assert "question_id" not in result
                    assert profile not in {c.skill.skill_id for c in cog.context.presentable()}
                    cog._budget = budgets(4096)
                    execution.capability.question_budget = cog.budgets.think
                    assert profile in {c.skill.skill_id for c in cog.context.presentable()}
                else:
                    assert result["outcome"] == "SUCCESS"
            await unchanged(session, body)
            assert len(backend.posts) == int(case == "fits")
            assert len(backend.prompts) == (1 if case == "tight" else 2)
        finally:
            for req in backend.requests:
                if not req.proof.done():
                    req.proof.set_result(True)
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(run())


def test_real_adapter_classifies_pre_generation_overflow_but_not_generic_overflow(tmp_path):
    class Capacity(QuestionBackend):
        def _http(self, path, payload=None):
            reply = super()._http(path, payload)
            if path == "/v1/chat/completions" and "grammar" in payload:
                view = self.selects[-1]
                if "QUESTION" not in options(view):
                    reply["choices"][0]["message"]["content"] = next(
                        key for key, value in view["options"].items() if value == "DEFER"
                    )
            return reply

    async def run(adapter):
        root = tmp_path / ("adapter" if adapter else "unknown")
        backend = Capacity(mode="capacity") if adapter else ThinkBackend(uncertain=True)
        body, notes = scene("QUESTION")
        create(root, SOUL, notes)
        stop, worker, session = await opened(root, backend, body, 4096)
        context = session.execution.cognition.context
        try:
            if not adapter:
                await until(lambda: len(backend.prompts) == 1)
                choose(backend, 0, "QUESTION")
            await until(lambda: bool(events(session, "RUN_ENDED")))
            (ended,) = events(session, "RUN_ENDED")
            assert "question_id" not in ended
            assert ended["reason"] == ("THINK_INPUT_BUDGET" if adapter else "NO_QUESTION_RESULT")
            assert bool(context._adapter_input_rejections) is adapter
            if adapter:
                await until(lambda: session.execution.defers == 1)
                assert options(backend.selects[1]) == {"REST": "A"}
                await unchanged(session, body)
                assert len(backend.selects) == 2 and not backend.requests
            else:
                await until(lambda: len(backend.prompts) == 2)
                choose(backend, 1)
                await unchanged(session, body)
                assert len(backend.prompts) == 2 and len(backend.posts) == 1
        finally:
            if not adapter:
                for req in backend.requests:
                    if not req.proof.done():
                        req.proof.set_result(True)
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(run(True))
    asyncio.run(run(False))


def test_dream_from_a_rest_that_actually_ended_is_not_resurrected(tmp_path):
    async def run():
        root = tmp_path / "self"
        backend = ThinkBackend()
        body, notes = scene("DREAM")
        create(root, SOUL, notes)
        stop, worker, session = await opened(root, backend, body, 4096)
        try:
            await until(lambda: len(backend.prompts) == 1)
            assert "DREAM" in options(backend.prompts[0])
            body.resting = 0
            await session.perception.wait_through(body.publish())
            choose(backend, 0, "DREAM")
            await until(lambda: len(backend.prompts) == 2)
            assert "DREAM" not in options(backend.prompts[1])
            choose(backend, 1)
            await unchanged(session, body)
            assert not backend.posts
            assert "DREAM" not in {c.skill.skill_id for c in session.execution.cognition.context.presentable()}
        finally:
            for req in backend.requests:
                if not req.proof.done():
                    req.proof.set_result(True)
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(run())


def test_new_required_input_can_be_offered_after_a_racing_adapter_refusal(tmp_path):
    class DaylightWorld(SurvivalWorld):
        daylight = 1

        def states(self):
            return (*super().states(), State("Daylight", self.daylight))

    class CapacityOnce(QuestionBackend):
        def __init__(self):
            super().__init__()
            self.waiting, self.release = Event(), Event()
            self.checked = 0

        def _http(self, path, payload=None):
            if path == "/tokenize" and payload["content"] == "T:":
                self.checked += 1
                if self.checked == 1:
                    self.waiting.set()
                    assert self.release.wait(2)
                    return {"tokens": [{"id": 0}] * CONTEXT}
            return super()._http(path, payload)

    async def run():
        root = tmp_path / "self"
        backend = CapacityOnce()
        # Only one live QUESTION, never a REST or EAT fallback.
        body = DaylightWorld(health=20, hunger=12, bread=0, apple=0)
        create(root, SOUL, [])
        stop, worker, session = await opened(root, backend, body, 4096)
        try:
            assert await asyncio.to_thread(backend.waiting.wait, 2)
            first = backend.selects[0]["current"]["daylight"]
            assert first == 1
            # The pre-flight proof is for the previous payload; the same food
            # question is still live, with a materially different Current.
            body.daylight = 0
            await session.perception.wait_through(body.publish())
            assert not session.execution.pending.is_set()
            backend.release.set()
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            ends = events(session, "RUN_ENDED")
            assert [r["reason"] for r in ends] == ["THINK_INPUT_BUDGET", "QUESTION_REGISTERED"]
            second = backend.selects[1]["current"]["daylight"]
            assert second == 0
            await unchanged(session, body)
            assert len(backend.selects) == 2 and len(backend.requests) == 1
        finally:
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(run())
