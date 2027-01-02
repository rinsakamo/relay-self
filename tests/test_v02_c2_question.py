"""C2 first rung through normal Runtime; only the llama HTTP boundary is simulated."""

import asyncio
import json
from threading import Event

import pytest

from relay_v02.llama_backend import BUILD, CONTEXT, LlamaBackend
from relay_v02.memory import memory
from relay_v02.perception import State
from relay_v02.plugins import SurvivalWorld
from relay_v02.storage import create, restore
from test_v02_a2 import until
from test_v02_b4_chat import events, running

MODEL = "relay-c2-fixture"
ANSWER = {
    "result": {
        "question": "どこで食べ物を探せそう？",
        "hypotheses": [
            {"claim": "近くにリンゴがあるかもしれない", "prediction": "探したらリンゴが見える"}
        ],
    }
}


@pytest.fixture
def root(tmp_path):
    root = tmp_path / "individual"
    create(root, "私は慎重だ。", ["見ていないことは断定しない。"])
    return root


class QuestionBackend(LlamaBackend):
    def __init__(self, *, result=ANSWER, finish="stop", mode="normal", completion_tokens=62):
        super().__init__("http://127.0.0.1:1234", MODEL)
        self.calls = []
        self.requests = []
        self.selects = []
        self.result = result
        self.finish = finish
        self.mode = mode
        self.completion_tokens = completion_tokens
        self.dispatched = Event()
        self.release = Event()

    def _http(self, path, payload=None):
        self.calls.append(path)
        if path == "/props":
            return dict(
                build_info=BUILD, model_alias=MODEL, total_slots=1,
                default_generation_settings={"n_ctx": CONTEXT},
            )
        if path == "/v1/models":
            return {"data": [{"id": MODEL}]}
        if path == "/slots":
            return [{"n_ctx": CONTEXT, "is_processing": False}]
        if path == "/apply-template":
            body = json.loads(payload["messages"][1]["content"])
            return {"prompt": "T:" if body["profile"] == "THINK_QUESTION" else "L:"}
        if path == "/tokenize":
            prompt = payload["content"]
            if self.mode == "capacity" and prompt == "T:":
                return {"tokens": [{"id": 0}] * CONTEXT}
            return {"tokens": [{"id": ord(c), "piece": c} for c in prompt]}
        assert path == "/v1/chat/completions"
        body = json.loads(payload["messages"][1]["content"])
        if "grammar" in payload:
            self.selects.append(body)
            content = next(
                (
                    key for key, option in body["options"].items()
                    if isinstance(option, dict) and option["skill"]["skill_id"] == "QUESTION"
                ),
                next(iter(body["options"])),
            )
            if self.mode == "defer-first" and len(self.selects) == 1:
                content = next(key for key, value in body["options"].items() if value == "DEFER")
            finish, tokens = "length", 1
        else:
            self.requests.append(payload)
            if self.mode == "hold":
                self.dispatched.set()
                assert self.release.wait(3), "test did not release the terminal response"
            content = json.dumps(self.result, ensure_ascii=False)
            finish, tokens = self.finish, self.completion_tokens
        return dict(
            model=MODEL,
            choices=[{"finish_reason": finish, "message": {"role": "assistant", "content": content}}],
            usage={"prompt_tokens": 3, "completion_tokens": tokens},
        )


@pytest.mark.parametrize("completion_tokens", [62, 200])
def test_question_is_selected_submitted_and_saved_without_body_action(root, completion_tokens):
    async def case():
        backend = QuestionBackend(completion_tokens=completion_tokens)
        world = SurvivalWorld(health=20, bread=0, apple=0)
        body_calls = []

        async def trace(operation, target, ref):
            body_calls.append(operation)
            raise AssertionError("QUESTION is not a WorldBody command")

        world.operate = trace
        stop, worker, session = await running(root, backend, world)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            (run,) = events(session, "RUN_ENDED")
            assert (run["skill_id"], run["outcome"], run["reason"]) == (
                "QUESTION", "SUCCESS", "QUESTION_REGISTERED"
            )
            (payload,) = backend.requests
            context = json.loads(payload["messages"][1]["content"])
            assert context["profile"] == "THINK_QUESTION"
            assert context["current"]["bread"] == context["current"]["apple"] == 0
            assert context["soul"] == session.individual.soul.text
            assert payload["max_tokens"] == 256  # Unconfigured QUESTION uses low.
            cog = session.execution.cognition
            assert cog.latest_think["budget"] == {
                "max_input_chars": 4096, "max_output_tokens": 256, "max_inference_time": 12,
            }
            assert cog.inference_timeout == 5  # SELECT and non-question profiles unchanged.
            assert payload["chat_template_kwargs"] == {"enable_thinking": False}
            assert "understanding_delta" not in payload["response_format"]["schema"]["properties"]
            assert backend.calls[-2:] == ["/v1/chat/completions", "/slots"]
            assert session.individual.understanding == original
            record = session.memory.inspect(run["question_id"])
            assert record["kind"] == "QUESTION"
            assert record["payload"]["result"]["question"] == ANSWER["result"]["question"]
            assert record["payload"]["result"]["hypotheses"][0]["status"] == "UNTESTED"
            assert record["payload"]["epistemic_status"] == "HYPOTHETICAL"
            assert record["payload"]["source"]["experience_refs"] == []
            assert record["payload"]["source"]["run_id"] == run["run_id"]
            assert record["payload"]["source"]["session_id"] == session.session_id
            assert record["payload"]["observation"]["input_sequence"] >= run["before_sequence"]
            # New frames and a stronger deficit do not cause retry of the same lack of food.
            world.publish()
            world.hunger = 10
            await session.perception.wait_through(world.publish())
            await until(lambda: not session.execution.pending.is_set())
            assert not body_calls and len(backend.requests) == 1
            return run["question_id"], record
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    original = restore(root).understanding
    key, record = asyncio.run(case())
    saved = restore(root)
    assert saved.understanding == original
    with memory(root, saved.self_id) as stored:
        assert stored.inspect(key) == record


@pytest.mark.parametrize(
    ("result", "finish", "mode", "status", "posts"),
    [
        (ANSWER, "length", "normal", "INVALID", 1),
        ({"result": {"question": "?"}, "understanding_delta": []}, "stop", "normal", "INVALID", 1),
        ({"result": {"question": "?", "hypotheses": [{"claim": "?"}]}}, "stop", "normal", "INVALID", 1),
        (ANSWER, "stop", "capacity", "CONTEXT_OVERFLOW", 0),
    ],
)
def test_rejected_question_does_not_register_or_retry(root, result, finish, mode, status, posts):
    async def case():
        backend = QuestionBackend(result=result, finish=finish, mode=mode)
        world = SurvivalWorld(health=20, bread=0, apple=0)
        stop, worker, session = await running(root, backend, world)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            (run,) = events(session, "RUN_ENDED")
            assert (run["outcome"], run["reason"]) == (
                (None, "THINK_INPUT_BUDGET") if mode == "capacity" else ("FAILED", "NO_QUESTION_RESULT")
            )
            assert "question_id" not in run and session.memory.inspect(run["request_id"]) is None
            assert session.execution.cognition.latest_think["status"] == status
            await session.perception.wait_through(world.publish())
            assert len(backend.requests) == posts
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_timeout_discards_late_terminal_output_before_slot_reuse(root):
    async def case():
        backend = QuestionBackend(mode="hold")
        world = SurvivalWorld(health=20, bread=1, apple=0, hunger=20)
        stop, worker, session = await running(root, backend, world)
        cog = session.execution.cognition
        cog.question_inference_timeout = 0.25
        try:
            world.bread, world.hunger = 0, 12
            world.publish()
            await until(backend.dispatched.is_set)
            await until(lambda: cog.latest_think["status"] == "STOPPING")
            assert cog.slot.locked() and not events(session, "RUN_ENDED")
            backend.release.set()
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            (run,) = events(session, "RUN_ENDED")
            assert cog.latest_think["status"] == "TIMEOUT"
            assert not cog.slot.locked() and len(backend.requests) == 1
            assert run["outcome"] == "FAILED" and session.memory.inspect(run["request_id"]) is None
        finally:
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())



def test_new_shortage_after_known_recovery_is_distinct(root):
    async def case():
        backend = QuestionBackend()
        world = SurvivalWorld(health=20, bread=0, apple=0)
        stop, worker, session = await running(root, backend, world)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            # Omitted observations must not reopen a previously attempted problem.
            world.apple = None
            await session.perception.wait_through(world.publish())
            world.apple = 0
            await session.perception.wait_through(world.publish())
            assert len(backend.requests) == 1
            world.hunger, world.bread = 20, 1
            await session.perception.wait_through(world.publish())
            world.hunger, world.bread = 12, 0
            await session.perception.wait_through(world.publish())
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            first, second = events(session, "RUN_ENDED")
            assert first["question_id"] != second["question_id"]
            records = [session.memory.inspect(run["question_id"]) for run in (first, second)]
            assert records[0]["payload"]["observation"]["opening_sequence"] < (
                records[1]["payload"]["observation"]["opening_sequence"]
            )
            assert len(backend.requests) == 2
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_unobserved_inventory_and_observation_only_world_do_not_offer_question(root):
    async def case():
        for observe_only in (False, True):
            backend = QuestionBackend()
            world = SurvivalWorld(health=20, bread=0, apple=0 if observe_only else None)
            if observe_only:
                world.handlers.clear()
            stop, worker, session = await running(root, backend, world)
            try:
                await session.perception.wait_through(world.publish())
                await until(lambda: not session.execution.pending.is_set())
                assert not backend.selects and not backend.requests
                assert not events(session, "RUN_STARTED")
            finally:
                stop.set()
                await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_hand_ready_grant_reoffers_unattempted_question_not_consumed_one(root):
    class HandWorld(SurvivalWorld):
        ready = 1

        def states(self):
            return (*super().states(), State("HandReady", self.ready))

    async def case():
        backend = QuestionBackend(mode="defer-first")
        world = HandWorld(health=20, bread=0, apple=0)
        stop, worker, session = await running(root, backend, world)
        try:
            await until(lambda: session.execution.defers == 1)
            assert not backend.requests and not events(session, "RUN_STARTED")
            for ready in (0, 1):
                world.ready = ready
                await session.perception.wait_through(world.publish())
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            assert len(backend.requests) == 1
            for ready in (0, 1):
                world.ready = ready
                await session.perception.wait_through(world.publish())
            await until(lambda: not session.execution.pending.is_set())
            assert len(backend.requests) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


@pytest.mark.parametrize("terminal", ["matched", "missing", "busy", "deadline"])
def test_cancelled_posted_question_drains_only_within_its_original_budget(root, terminal):
    """Native-shaped late QUESTION terminal; real Runtime, HTTP boundary fixture."""
    from relay_v02.cognition import BackendStopUnknown
    from test_v02_b1_stop import started

    class DrainingQuestion(QuestionBackend):
        def _http(self, path, payload=None):
            if path == "/slots" and self.requests and terminal == "busy":
                return [{"n_ctx": CONTEXT, "is_processing": True}]
            response = super()._http(path, payload)
            if path == "/v1/chat/completions":
                if "grammar" in payload and len(self.selects) > 1:
                    response["choices"][0]["message"]["content"] = next(
                        key for key, row in self.selects[-1]["options"].items()
                        if row == "DEFER"
                    )
                elif "grammar" not in payload and terminal == "missing":
                    raise ConnectionError("fixture terminal missing")
            return response

    async def unknown_stop(worker, *, wait=2):
        # The already-woken SELECT may also observe the same latch before
        # TaskGroup retires it. Both are the same safe fault, not a generation.
        with pytest.raises(ExceptionGroup) as error:
            await asyncio.wait_for(asyncio.shield(worker), wait)
        def leaves(group):
            for child in group.exceptions:
                if isinstance(child, BaseExceptionGroup):
                    yield from leaves(child)
                else:
                    yield child
        faults = tuple(leaves(error.value))
        assert faults and all(isinstance(fault, BackendStopUnknown) for fault in faults)
        assert any("Inference stop was not confirmed" in str(fault) for fault in faults)

    async def case():
        backend = DrainingQuestion(mode="hold")
        body = SurvivalWorld(health=20, bread=0, apple=0, threat=0)
        stop, worker, session = await started(
            root, backend, body,
            inference=1.2 if terminal == "deadline" else 1.4,
            confirmation=.08,
        )
        ex, cog = session.execution, session.execution.cognition
        original_understanding = session.individual.understanding.revision
        try:
            await until(backend.dispatched.is_set)
            handle, view = backend._active, cog.latest_think
            run_id = view["run_id"]
            assert handle is not None and not handle.confirmed
            if terminal == "deadline":
                # Cancel partway into the original budget, so renewing the
                # entire allowance at cancellation would be distinguishable.
                await asyncio.sleep(.5)
            assert ex.cancel(run_id)
            await until(lambda: handle.stop_requested)
            # More than the independent stop-confirmation window, still
            # within the originating L2's budget. Reflex must remain live.
            body.threat, body.hunger, body.bread = 1, 9, 1
            await session.perception.wait_through(body.publish())
            await until(lambda: body.threat == 0)
            await asyncio.sleep(.12)
            assert not worker.done()
            assert cog.slot.locked() and not cog._reusable and view["status"] == "STOPPING"
            assert len(backend.requests) == len(backend.selects) == 1
            assert any(e["skill_id"] == "BRACE" for e in events(session, "RUN_ENDED"))

            if terminal == "deadline":
                # An independent wake and repeated cancellation cannot renew
                # the original absolute deadline. There is <.8s remaining,
                # versus >1s if a fresh full budget were granted at cancel.
                assert not ex.cancel(run_id)
                body.health = 16
                await session.perception.wait_through(body.publish())
                await unknown_stop(worker, wait=.95)
                backend.release.set()
                await asyncio.wait_for(asyncio.shield(handle.reply), 1)
                assert handle.confirmed and not cog._reusable
            else:
                backend.release.set()
                if terminal == "matched":
                    await until(lambda: len(backend.selects) >= 2)
                    assert handle.confirmed and await handle.reply == ""
                    assert cog._reusable and view["status"] == "CANCELLED"
                    assert backend.selects[1]["current"]["hunger"] == 9
                    assert backend.selects[1]["current"]["bread"] == 1
                else:
                    await unknown_stop(worker)
                    assert not handle.confirmed
            assert len(backend.requests) == 1
            terminals = [e for e in events(session, "RUN_ENDED") if e.get("run_id") == run_id]
            assert all(e.get("question_id") is None for e in terminals)
            if terminal == "matched":
                assert len(terminals) == 1 and terminals[0]["reason"] == "CANCELLED"
            assert session.individual.understanding.revision == original_understanding
            if terminal != "matched":
                assert view["status"] == "STOP_UNKNOWN" and not cog._reusable
                assert len(backend.selects) == 1
        finally:
            backend.release.set()
            stop.set()
            if not worker.done():
                await asyncio.wait_for(worker, 3)

    asyncio.run(case())
