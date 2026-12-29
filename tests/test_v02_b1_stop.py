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


@pytest.mark.parametrize("proof", ["positive", "negative", "missing", "cancelled"])
def test_death_reader_fault_drains_one_stop_proof_before_runtime_error(root, proof):
    from relay_v02.perception import Frame, State

    class FaultyBody(SurvivalWorld):
        async def observe(self):
            row = await super().observe()
            if row is None:
                raise ConnectionError("independent reader fault")
            return row

    async def scenario():
        backend, body = ControlledBackend(), FaultyBody(health=20)
        _, worker, session = await started(root, backend, body, confirmation=0.25)
        cog = session.execution.cognition
        await until(lambda: len(backend.requests) == 1)
        first = backend.requests[0]

        # Body death cancels the old answer wait, and a subsequent receive
        # fault cancels the execution worker while its proof is still pending.
        body.sequence += 1
        body.frames.put_nowait(Frame(*body.identity, body.sequence, 1,
                                     (State("BodyHealth", 0),), body_change="DIED"))
        await asyncio.wait_for(first.stop_requested.wait(), 1)
        body.frames.put_nowait(None)
        await until(lambda: any(t.get_name() == "execution" and t.cancelling()
                                for t in asyncio.all_tasks()))
        assert cog.slot.locked() and cog.latest["status"] == "STOPPING" and not cog._reusable
        assert not worker.done() and backend.connected
        assert first.stop_calls == len(backend.requests) == 1
        first.reply.set_result("A")
        if proof == "positive":
            first.proof.set_result(True)
        elif proof == "negative":
            first.proof.set_result(False)
        elif proof == "cancelled":
            first.proof.cancel()

        expected = ("CANCELLED" if proof == "positive" else "STOP_UNKNOWN")
        exceptions = (ConnectionError,) if proof == "positive" else (ConnectionError, BackendStopUnknown)
        with pytest.RaisesGroup(*exceptions, flatten_subgroups=True):
            await asyncio.wait_for(worker, 3)
        assert cog.latest["status"] == expected
        assert cog._reusable is (proof == "positive")
        assert cog.phase == ("IDLE" if proof == "positive" else "STOP_UNKNOWN")
        assert first.stop_calls == len(backend.requests) == 1
        assert not events(session, "SELECTED")
        assert not backend.connected and not body.connected
        if not first.proof.done():
            first.proof.cancel()

    asyncio.run(scenario())


@pytest.mark.parametrize("terminal", ["matched", "missing", "busy"])
def test_reader_fault_retains_real_completion_handle_until_stop_result(root, terminal):
    """The actual llama request lifecycle runs against a local HTTP fixture."""
    from threading import Event

    from relay_v02.perception import Frame, State
    from test_v02_b1_llama_profile import FakeLlama

    class FaultyBody(SurvivalWorld):
        async def observe(self):
            row = await super().observe()
            if row is None:
                raise ConnectionError("independent reader fault")
            return row

    class DelayedLlama(FakeLlama):
        def __init__(self):
            super().__init__()
            self.posting, self.release = Event(), Event()
            self.posts = 0

        def _http(self, path, payload=None):
            if path == "/v1/chat/completions":
                self.posts += 1
                self.posting.set()
                if not self.release.wait(3):
                    raise TimeoutError("fixture gate")
                if terminal == "missing":
                    raise ConnectionError("completion missing")
            if path == "/slots" and self.posts and terminal == "busy":
                return [{"n_ctx": 8192, "is_processing": True}]
            return super()._http(path, payload)

    async def scenario():
        backend, body = DelayedLlama(), FaultyBody(health=20)
        _, worker, session = await started(root, backend, body, confirmation=1)
        cog = session.execution.cognition
        try:
            await until(backend.posting.is_set)
            handle = backend._active
            body.sequence += 1
            body.frames.put_nowait(Frame(*body.identity, body.sequence, 1,
                                         (State("BodyHealth", 0),), body_change="DIED"))
            await until(lambda: handle.stop_requested)
            body.frames.put_nowait(None)
            await until(lambda: any(t.get_name() == "execution" and t.cancelling()
                                    for t in asyncio.all_tasks()))
            assert cog.slot.locked() and cog.latest["status"] == "STOPPING"
            assert not handle.confirmed and not cog._reusable and backend.posts == 1
            backend.release.set()
            expected = terminal == "matched"
            exceptions = (ConnectionError,) if expected else (ConnectionError, BackendStopUnknown)
            with pytest.RaisesGroup(*exceptions, flatten_subgroups=True):
                await asyncio.wait_for(worker, 3)
            assert handle.confirmed is expected and cog._reusable is expected
            assert cog.latest["status"] == ("CANCELLED" if expected else "STOP_UNKNOWN")
            assert backend.restart_safe is expected
            assert backend.posts == 1 and not events(session, "SELECTED")
        finally:
            backend.release.set()

    asyncio.run(scenario())
