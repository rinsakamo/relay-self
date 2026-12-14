"""CPU-only Runtime tests for the explicit, verified IMP06 readiness edge."""

import asyncio
import json

import pytest

from relay_v02.plugins import MockBackend, SurvivalWorld
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import ControlledBackend, started


@pytest.fixture
def root(tmp_path):
    individual = tmp_path / "individual"
    create(individual, "私は慎重だ。", [])
    return individual


def test_verified_recovery_recompiles_once_and_does_not_retry_failed_checks(root):
    class Backend(MockBackend):
        calls = 0
        fail = False

        def __init__(self):
            self.prompts = []

        async def connect(self):
            self.calls += 1
            if self.fail:
                raise ConnectionError("fixture observer still unavailable")
            await super().connect()

        async def select(self, prompt, identifiers):
            self.prompts.append(json.loads(prompt))
            return identifiers[-1]  # DEFER, not another backend outage.

    async def case():
        backend, body = Backend(), SurvivalWorld(health=20)
        stop, worker, session = await started(root, backend, body)
        try:
            await until(lambda: session.execution.defers == 1)
            assert not await session.verify_backend_recovery()  # continuously ready
            assert session.backend_unavailable()
            assert not session.backend_unavailable()

            body.hunger = 9
            await session.perception.wait_through(body.publish())
            await until(lambda: not session.execution.pending.is_set())
            assert len(backend.prompts) == 1

            backend.fail = True
            with pytest.raises(ConnectionError, match="still unavailable"):
                await session.verify_backend_recovery()
            assert not session.execution.pending.is_set()
            assert len(backend.prompts) == 1

            backend.fail = False
            assert await asyncio.gather(
                session.verify_backend_recovery(), session.verify_backend_recovery()
            ) == [True, False]
            await until(lambda: session.execution.defers == 2)
            assert [p["current"]["hunger"] for p in backend.prompts] == [12, 9]
            assert backend.calls == 3  # bootstrap, failed verification, successful verification
        finally:
            stop.set()
            await worker

    asyncio.run(case())


def test_busy_and_unconfirmed_inference_cannot_be_promoted(root):
    async def case():
        backend, body = ControlledBackend(), SurvivalWorld(health=20)
        stop, worker, session = await started(root, backend, body, inference=0.05)
        await until(lambda: len(backend.requests) == 1)
        assert not session.backend_unavailable()
        req = backend.requests[0]
        await asyncio.wait_for(req.stop_requested.wait(), 2)
        req.proof.set_result(False)
        with pytest.raises(ExceptionGroup):
            await worker
        assert not session.backend_unavailable()
        assert not await session.verify_backend_recovery()
        assert len(backend.requests) == 1
        req.reply.cancel()
        stop.set()

    asyncio.run(case())
