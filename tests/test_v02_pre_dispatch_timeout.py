"""CPU Runtime, with the real completion handle and no transport/model."""
import asyncio
import time
from threading import Event

import pytest

from relay_v02.decision import THINK_PRE_DISPATCH_TIMEOUT
from relay_v02.llama_backend import CompletionInference
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import ControlledBackend, events, started
from test_v02_b4_chat import seen
from test_v02_chat_budget import SPEECH, ChangingBody
from test_v02_think_input_recovery import ALTERNATIVES, choose, options, scene, unchanged


class SlowPreparation(ControlledBackend):
    def __init__(self, dispatched=False):
        super().__init__()
        self.dispatched = dispatched
        self.model = "fixture"
        self.preparing = Event()
        self.handles = []
        self.posts = 0

    def _http(self, path, body):
        assert self.dispatched and path == "/v1/chat/completions"
        self.posts += 1
        time.sleep(.12)
        return {"model": self.model, "choices": [{"finish_reason": "stop",
                "message": {"role": "assistant", "content": ""}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 1}}

    def _check_slot(self):
        pass

    def _think(self, request, *, admit=None, max_tokens=None):
        def prepare(cancelled):
            self.preparing.set()
            if not self.dispatched:
                while not cancelled():
                    time.sleep(.005)

        result = CompletionInference(
            self, {"max_tokens": 128}, prepare, lambda *_: "", admit=admit,
        )
        self.handles.append(result)
        return result

    begin_question = begin_imagine = begin_dream = begin_reply = _think


@pytest.mark.parametrize("profile", ["QUESTION", "IMAGINE", "DREAM", "REPLY"])
def test_confirmed_pre_dispatch_timeout_reopens_alternative_once(tmp_path, profile):
    async def run():
        root = tmp_path / "self"
        body, notes = (ChangingBody(), []) if profile == "REPLY" else scene(profile)
        create(root, "体調を整えたい。", notes)
        backend = SlowPreparation()
        stop, worker, session = await started(root, backend, body, inference=1)
        cognition = session.execution.cognition
        try:
            if profile == "REPLY":
                body.hunger = 12
                await seen(session, body, SPEECH)
            await until(lambda: len(backend.prompts) == 1)
            skill = next(row["skill"]["skill_id"] for row in backend.prompts[0]["options"].values()
                         if row != "DEFER" and row["skill"]["operation"] == "CHAT") if profile == "REPLY" else profile
            alternative = "EAT" if profile == "REPLY" else ALTERNATIVES[profile]
            assert alternative in options(backend.prompts[0])
            cognition.inference_timeout = .06
            cognition.question_inference_timeout = .06
            choose(backend, 0, skill)
            await until(lambda: len(backend.prompts) == 2)
            assert backend.preparing.is_set()
            (handle,) = backend.handles
            assert handle.stopped_before_dispatch is True and backend.posts == 0
            (ended,) = events(session, "RUN_ENDED")
            assert ended["reason"] == THINK_PRE_DISPATCH_TIMEOUT
            assert ended["outcome"] is None and "question_id" not in ended
            assert alternative in options(backend.prompts[1])
            assert skill not in options(backend.prompts[1])
            choose(backend, 1)
            await until(lambda: session.execution.defers == 1)
            await unchanged(session, body)
            assert len(backend.prompts) == 2 and len(backend.handles) == 1
            assert not cognition.slot.locked()
            if profile == "QUESTION":
                body.hunger = 11
                await session.perception.wait_through(body.publish())
                await until(lambda: len(backend.prompts) == 3)
                assert skill in options(backend.prompts[2])
                choose(backend, 2)
                await until(lambda: session.execution.defers == 2)
        finally:
            for req in backend.requests:
                if not req.proof.done():
                    req.proof.set_result(True)
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(run())


def test_dispatched_timeout_does_not_claim_pre_dispatch_proof(tmp_path):
    async def run():
        root = tmp_path / "self"
        body, notes = scene("QUESTION")
        create(root, "体調を整えたい。", notes)
        backend = SlowPreparation(dispatched=True)
        stop, worker, session = await started(root, backend, body, inference=1)
        cognition = session.execution.cognition
        try:
            await until(lambda: len(backend.prompts) == 1)
            cognition.inference_timeout = .06
            cognition.question_inference_timeout = .06
            choose(backend, 0, "QUESTION")
            await until(lambda: len(backend.prompts) == 2)
            (handle,) = backend.handles
            assert handle.confirmed and handle.stopped_before_dispatch is False
            assert backend.posts == 1
            (ended,) = events(session, "RUN_ENDED")
            assert ended["reason"] == "NO_QUESTION_RESULT"
            assert ended["outcome"] == "FAILED" and ended["think_admitted"]
            assert not cognition.context._adapter_input_rejections
            assert options(backend.prompts[1]) == {"REST": "A"}
            choose(backend, 1)
            await until(lambda: session.execution.defers == 1)
            await unchanged(session, body)
            assert len(backend.prompts) == 2 and backend.posts == 1
        finally:
            for req in backend.requests:
                if not req.proof.done():
                    req.proof.set_result(True)
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(run())
