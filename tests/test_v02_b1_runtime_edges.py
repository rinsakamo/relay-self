"""The ordinary runtime owns verified recovery. No real backend requests."""

import asyncio
import json

import pytest

from relay_v02.control import inspect
from relay_v02.decision import BackendStopUnknown
from relay_v02.llama_backend import BUILD, CONTEXT, LlamaBackend
from relay_v02.plugins import PreparationOutage, SurvivalWorld
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import ControlledBackend, started


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "individual"
    create(path, "私は慎重だ。", [])
    return path


class Fixture(LlamaBackend):
    def __init__(self, failure):
        super().__init__("http://127.0.0.1:1", "fixture")
        self.failure = failure
        self.calls = []
        self.prompts = []
        self.verifying = asyncio.Event()
        self.resume = asyncio.Event()

    async def connect(self):
        if self.calls:
            self.verifying.set()
            await self.resume.wait()
        await super().connect()

    def _http(self, path, body=None):
        self.calls.append(path)
        if path == "/props":
            return dict(
                build_info=BUILD,
                model_alias=self.model,
                total_slots=1,
                default_generation_settings={"n_ctx": CONTEXT},
            )
        if path == "/v1/models":
            return {"data": [{"id": self.model}]}
        if path == "/slots":
            return [{"n_ctx": CONTEXT, "is_processing": False}]
        if path == "/apply-template":
            self.prompts.append(json.loads(body["messages"][-1]["content"]))
            if self.failure == "persistent" or (self.failure == "once" and len(self.prompts) == 1):
                raise ConnectionError("transport unavailable")
            return {"prompt": "Q:"}
        if path == "/tokenize":
            if self.failure == "oversized":
                return {"tokens": [{"id": 1}] * CONTEXT}
            return {"tokens": [{"id": ord(c), "piece": c} for c in body["content"]]}
        assert path == "/v1/chat/completions"
        if self.failure == "lost":
            raise ConnectionError("lost after dispatch")
        label = next(k for k, v in self.prompts[-1]["options"].items() if v == "DEFER")
        return {
            "model": self.model,
            "usage": {"prompt_tokens": 2, "completion_tokens": 1},
            "choices": [
                {"finish_reason": "length", "message": {"role": "assistant", "content": label}}
            ],
        }


def test_preparation_outage_verified_once_then_decision_uses_latest_frame(root):
    async def case():
        backend, body = Fixture("once"), SurvivalWorld(health=20)
        stop, worker, session = await started(root, backend, body)
        try:
            await asyncio.wait_for(backend.verifying.wait(), 2)
            assert session.execution.cognition.latest["status"] == "UNAVAILABLE"
            body.hunger = 6
            await session.perception.wait_through(body.publish())
            assert len(backend.prompts) == 1
            backend.resume.set()
            await until(lambda: session.execution.defers == 1)
            assert [p["current"]["hunger"] for p in backend.prompts] == [12, 6]
            assert backend.calls.count("/props") == 2
            assert backend.calls.count("/v1/chat/completions") == 1
            latest = inspect(session, "cognition", {})["latest"]
            assert latest["usage"]["input_tokens"] == 2
            assert latest["usage"]["output_tokens"] == 1
            assert "prompt" not in latest
        finally:
            backend.resume.set()
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(case())


@pytest.mark.parametrize(
    "failure, error, count", [("lost", BackendStopUnknown, 1), ("persistent", PreparationOutage, 2)]
)
def test_no_reconnect_on_unknown_stop_or_repeated_prepare_failure(root, failure, error, count):
    async def case():
        backend = Fixture(failure)
        backend.resume.set()
        _, worker, session = await started(root, backend, SurvivalWorld(health=20))
        with pytest.RaisesGroup(error, flatten_subgroups=True):
            await asyncio.wait_for(worker, 2)
        assert backend.calls.count("/props") == count
        assert len(backend.prompts) == count
        assert session.execution.defers == 0

    asyncio.run(case())


def test_rendered_overflow_is_not_an_outage_or_dispatch(root):
    async def case():
        backend = Fixture("oversized")
        stop, worker, session = await started(root, backend, SurvivalWorld(health=20))
        try:
            await until(
                lambda: (
                    (session.execution.cognition.latest or {}).get("status") == "CONTEXT_OVERFLOW"
                )
            )
            assert not worker.done()
            assert backend.calls.count("/props") == 1
            assert "/v1/chat/completions" not in backend.calls
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(case())


def test_slot_deadline_is_not_inference_timeout_and_cannot_free_another_owner(root):
    async def case():
        backend = ControlledBackend()
        stop, worker, session = await started(root, backend, SurvivalWorld(health=20))
        cog = session.execution.cognition
        try:
            await until(lambda: backend.requests)
            cog.max_wait_time = 0.01
            pending = asyncio.Event()
            pending.set()
            assert await cog.decide(pending) is None
            assert await cog.reply(None, session.execution._ref()) is None  # compile never reached
            assert not pending.is_set() and cog.slot.locked()
            assert cog.latest["status"] == "INFERENCE" and cog.wait_timeouts == 2
            assert len(backend.requests) == 1 and not backend.requests[0].stop_calls
            backend.requests[0].reply.set_result("B")
            await until(lambda: session.execution.defers == 1)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(case())


@pytest.mark.parametrize("admit", [False, True])
def test_initial_compile_consumes_later_notification_only_if_it_actually_starts(root, admit):
    async def case():
        backend = ControlledBackend()
        stop, worker, session = await started(root, backend, SurvivalWorld(health=20))
        cog = session.execution.cognition
        await until(lambda: backend.requests)
        pending = asyncio.Event()
        pending.set()
        cog.max_wait_time = 0.1
        requested = asyncio.create_task(cog.decide(pending))
        await until(lambda: not pending.is_set())
        pending.set()
        pending.set()
        if admit:
            backend.requests[0].reply.set_result("B")
            # The slot became available but the first valid DEFER exhausted
            # that exact menu. Its obsolete pending edge produces no POST.
            assert await requested is None
            assert not pending.is_set() and len(backend.requests) == 1
        else:
            assert await requested is None and pending.is_set()
            assert cog.slot.locked() and len(backend.requests) == 1
            backend.requests[0].reply.set_result("B")
        await until(lambda: session.execution.defers == 1)
        stop.set()
        await asyncio.wait_for(worker, 2)

    asyncio.run(case())
