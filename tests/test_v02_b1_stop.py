"""CPU-only tests for invalidated SELECT and request-bound stop evidence."""

import asyncio
import json

import pytest

from relay_v02.decision import BackendStopUnknown
from relay_v02.plugins import MockBackend, SurvivalWorld
from relay_v02.runtime import start
from relay_v02.storage import create, restore
from test_v02_a2 import until


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "individual"
    create(path, "私は慎重だ。", [])
    return path


class ControlledInference:
    def __init__(self):
        self.reply = asyncio.get_running_loop().create_future()
        self.stop_requested = asyncio.Event()
        self.proof = asyncio.get_running_loop().create_future()
        self.stop_calls = 0

    async def stop(self):
        self.stop_calls += 1
        self.stop_requested.set()
        return await asyncio.shield(self.proof)


class ControlledBackend(MockBackend):
    def __init__(self):
        self.prompts = []
        self.requests = []

    def begin_select(self, prompt, identifiers):
        request = ControlledInference()
        self.prompts.append(json.loads(prompt))
        self.requests.append(request)
        return request


async def started(root, backend, body, *, inference=None, confirmation=1, **runtime_options):
    stop, ready = asyncio.Event(), asyncio.get_running_loop().create_future()

    def active(session):
        if inference is not None:
            session.execution.cognition.inference_timeout = inference
            session.execution.cognition.question_inference_timeout = inference
        session.execution.cognition.stop_timeout = confirmation
        ready.set_result(session)

    worker = asyncio.create_task(
        start(root, backend, body, stop, active, interval=60, **runtime_options)
    )
    return stop, worker, await asyncio.wait_for(ready, 2)


def events(session, name):
    return [
        e["payload"]
        for e in session.individual.continuity.history
        if e["event_type"] == name and e["session_id"] == session.session_id
    ]


def test_timeout_holds_slot_through_late_reply_while_perception_reflex_and_saver_run(root):
    async def scenario():
        backend = ControlledBackend()
        body = SurvivalWorld(health=20, threat=0)
        stop, worker, session = await started(root, backend, body, inference=0.02)
        cognition = session.execution.cognition
        try:
            await until(lambda: len(backend.requests) == 1)
            first = backend.requests[0]
            await asyncio.wait_for(first.stop_requested.wait(), 2)
            assert cognition.slot.locked()
            assert cognition.latest["status"] == "STOPPING"
            assert cognition.latest["selected"] is None
            timed_out_view = cognition.latest
            cognition.inference_timeout = 5

            # Valid-looking original choice arrives after invalidation, but before stop proof.
            first.reply.set_result("A")
            body.threat, body.hunger = 1, 9
            seq = body.publish()
            await session.perception.wait_through(seq)
            await until(lambda: body.threat == 0)
            await until(lambda: any(r["skill_id"] == "BRACE" for r in events(session, "RUN_ENDED")))
            initial_generation = session.individual.generation
            assert session.persistence.accept("save", False)["status"] == "ACCEPTED"
            await until(lambda: (session.persistence.last or {}).get("status") == "SUCCESS")
            assert restore(root).generation != initial_generation
            assert body.hunger == 9 and body.bread == 1
            assert not events(session, "SELECTED")
            assert len(backend.requests) == 1 and cognition.slot.locked()

            first.proof.set_result(True)
            await until(lambda: len(backend.requests) == 2)
            assert backend.prompts[-1]["current"]["hunger"] == 9
            assert timed_out_view["status"] == "TIMEOUT"
            assert timed_out_view["selected"] is None and first.stop_calls == 1
            backend.requests[-1].reply.set_result("B")  # DEFER
            await until(lambda: session.execution.defers == 1)
            assert len(backend.requests) == 2
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
        assert not backend.connected and not body.connected

    asyncio.run(scenario())


def test_normal_shutdown_invalidates_reply_without_closing_backend_early(root):
    async def scenario():
        backend = ControlledBackend()
        body = SurvivalWorld(health=20)
        stop, worker, session = await started(root, backend, body)
        await until(lambda: len(backend.requests) == 1)
        first = backend.requests[0]
        stop.set()
        await asyncio.wait_for(first.stop_requested.wait(), 2)
        first.reply.set_result("A")
        await asyncio.sleep(0)
        assert not worker.done() and backend.connected
        assert session.execution.cognition.slot.locked()
        first.proof.set_result(True)
        await asyncio.wait_for(worker, 2)
        assert first.stop_calls == 1 and len(backend.requests) == 1
        assert not backend.connected and not body.connected
        assert not events(session, "SELECTED")
        assert session.execution.cognition.latest["status"] == "CANCELLED"
        assert body.bread == 1

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "proof", [False, 1, "error", "missing"],
    ids=["negative", "non-boolean", "transport-error", "deadline"],
)
def test_unknown_stop_fault_keeps_backend_unusable_even_on_late_answer(root, proof):
    async def scenario():
        backend = ControlledBackend()
        body = SurvivalWorld(health=20)
        _, worker, session = await started(
            root, backend, body, inference=0.01, confirmation=0.2
        )
        await until(lambda: len(backend.requests) == 1)
        first = backend.requests[0]
        await asyncio.wait_for(first.stop_requested.wait(), 2)
        if proof == "error":
            first.proof.set_exception(ConnectionError("stop control disconnected"))
        elif proof != "missing":
            first.proof.set_result(proof)
        with pytest.RaisesGroup(BackendStopUnknown, flatten_subgroups=True):
            await asyncio.wait_for(worker, 2)
        first.reply.set_result("A")
        if not first.proof.done():
            first.proof.set_result(True)
        with pytest.raises(BackendStopUnknown, match="not reusable"):
            await session.execution.cognition.decide()
        assert session.execution.cognition.latest["status"] == "STOP_UNKNOWN"
        assert not events(session, "SELECTED")
        assert not backend.connected and first.stop_calls == len(backend.requests) == 1
        assert body.bread == 1

    asyncio.run(scenario())


def test_disconnect_requests_stop_before_runtime_reports_fault(root):
    async def scenario():
        backend = ControlledBackend()
        body = SurvivalWorld(health=20)
        _, worker, session = await started(root, backend, body)
        await until(lambda: len(backend.requests) == 1)
        first = backend.requests[0]
        first.reply.set_exception(ConnectionError("reply transport disconnected"))
        await asyncio.wait_for(first.stop_requested.wait(), 2)
        assert backend.connected and session.execution.cognition.slot.locked()
        assert not worker.done()
        first.proof.set_result(True)
        with pytest.RaisesGroup(ConnectionError, flatten_subgroups=True):
            await asyncio.wait_for(worker, 2)
        assert session.execution.cognition.latest["status"] == "ERROR"
        assert not backend.connected and not events(session, "SELECTED")
        assert len(backend.requests) == 1

    asyncio.run(scenario())


def test_cancel_pick_holds_the_shared_slot_and_does_not_start_child_action(root):
    async def scenario():
        backend = ControlledBackend()
        body = SurvivalWorld(health=20, apple=1)
        stop, worker, session = await started(root, backend, body)
        execution = session.execution
        try:
            await until(lambda: len(backend.requests) == 1)
            backend.requests[0].reply.set_result("A")  # EAT routine
            await until(lambda: len(backend.requests) == 2)
            assert backend.prompts[-1]["profile"] == "PICK"
            pick = backend.requests[-1]
            (run_id,) = execution.runs
            assert execution.cancel(run_id) and not execution.cancel(run_id)
            await asyncio.wait_for(pick.stop_requested.wait(), 2)
            pick.reply.set_result("B")  # an obsolete target choice
            body.health = 16  # independent REST goal to exercise the waiting SELECT
            await session.perception.wait_through(body.publish())
            assert execution.cognition.slot.locked() and len(backend.requests) == 2
            assert body.bread == body.apple == 1 and body.hunger == 12

            pick.proof.set_result(True)
            await until(lambda: len(backend.requests) == 3)
            options = backend.prompts[-1]["options"]
            assert options["A"]["skill"]["operation"] == "REST"
            backend.requests[-1].reply.set_result(next(k for k, v in options.items() if v == "DEFER"))
            await until(lambda: execution.defers == 1)
            assert [
                (r["skill_id"], r["reason"]) for r in events(session, "RUN_ENDED")
            ] == [("PICK", "CANCELLED"), ("EAT_FOOD", "CANCELLED")]
            assert body.bread == body.apple == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())
