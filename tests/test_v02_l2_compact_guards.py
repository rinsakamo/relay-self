"""Guard the one optional-context rebuild at the ordinary Runtime boundary.

HTTP/tokenization and proof order are controlled CPU fixtures, not live Gemma.
No synthetic candidate, Context patch, or direct call to Cognition._think.
"""

import asyncio
import json

import pytest

from relay_v02.budget import CognitionBudgets, RequestBudget
from relay_v02.chat import Speech
from relay_v02.decision import CHAT_GOAL, BackendStopUnknown
from relay_v02.llama_backend import CONTEXT
from relay_v02.plugins import (
    ContextOverflow,
    MockBackend,
    MockInference,
    PreDispatchContextOverflow,
)
from relay_v02.runtime import start
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import ControlledInference, events
from test_v02_b4_chat import ChatBody, seen
from test_v02_c2_question import QuestionBackend
from test_v02_choice_restoration import Body

SOUL = "見たことについて慎重に考え、相手に丁寧に返事をする。"
NOTE = "未確認の想像を本当の知識と混同しない。"
SPEECH = Speech(7, "近くに何かいる？", "synthetic-visitor", "synthetic-route")


class SameMinimum(QuestionBackend):
    """Actual Llama preparation overflow with no optional input at all."""

    def __init__(self):
        super().__init__()
        self.prepared = []

    def _http(self, path, payload=None):
        if path == "/apply-template":
            view = json.loads(payload["messages"][1]["content"])
            if view["profile"] == "THINK_REPLY":
                self.prepared.append(view)
                return {"prompt": "REPLY_TOO_LARGE"}
        if path == "/tokenize" and payload["content"] == "REPLY_TOO_LARGE":
            return {"tokens": [{"id": 0}] * CONTEXT}
        return super()._http(path, payload)


class GuardBackend(MockBackend):
    """Control actual request-bound stop proof, not a fabricated fit decision.

    The first L2 request remains in preparation until the test settles its
    reply. A second begins only if the Runtime really asks for one; its admit
    gate (when applicable) is called and a valid typed result returned.
    """

    def __init__(self, skill):
        self.skill = skill
        self.selects = []
        self.inputs = []
        self.requests = []
        self.submissions = []
        self.resume_next = False

    async def select(self, prompt, identifiers):
        view = json.loads(prompt)
        self.selects.append(view)
        if len(self.selects) == 1 or self.resume_next:
            self.resume_next = False
            return next(key for key, row in view["options"].items()
                        if row != "DEFER" and row["skill"]["skill_id"] == self.skill)
        return next(key for key, row in view["options"].items() if row == "DEFER")

    def _prepare(self, request, answer, admit=None):
        self.inputs.append(request)
        if len(self.inputs) == 1:
            req = ControlledInference()
            self.requests.append(req)
            return req

        async def generate():
            if admit is not None and not admit():
                return ""
            self.submissions.append(request)
            return json.dumps(answer, ensure_ascii=False)

        return MockInference(asyncio.create_task(generate()))

    def begin_reply(self, request, *, max_tokens=None):
        return self._prepare(
            request, {"result": {"reply": "今のところ危険は見えない。"}, "understanding_delta": None}
        )

    def begin_question(self, request, *, admit, max_tokens=None):
        return self._prepare(
            request, {"result": {"question": "豚はこの辺で何をしている？", "hypotheses": []}}, admit
        )


async def opened(root, backend, body, notes, *, seconds=1):
    create(root, SOUL, notes)
    stop, ready = asyncio.Event(), asyncio.get_running_loop().create_future()

    def active(session):
        cog = session.execution.cognition
        cog.configure_budgets(CognitionBudgets(RequestBudget(4096, 1, 1),
                                               RequestBudget(4096, 128, seconds)))
        cog.stop_timeout = 1
        ready.set_result(session)

    worker = asyncio.create_task(start(root, backend, body, stop, active, interval=60))
    return stop, worker, await asyncio.wait_for(ready, 2)


async def stable(session, body):
    for _ in range(20):
        await session.perception.wait_through(body.publish())
    await until(lambda: not session.execution.runs
                and not session.execution.pending.is_set()
                and not session.execution.cognition.slot.locked())
    await asyncio.sleep(.015)


def test_l2_same_minimum_does_not_prepare_identical_rejected_prompt_twice(tmp_path):
    async def run():
        backend, body = SameMinimum(), ChatBody()
        stop, worker, session = await opened(tmp_path / "self", backend, body, [])
        try:
            await seen(session, body, SPEECH)
            await until(lambda: bool(events(session, "RUN_ENDED")))
            (ended,) = events(session, "RUN_ENDED")
            assert (ended["outcome"], ended["reason"]) == (None, "CHAT_INPUT_BUDGET")
            await stable(session, body)
            assert len(backend.prepared) == len(backend.selects) == 1
            assert not backend.prepared[0]["understanding"] and not backend.requests and not body.sent
            assert session.execution.capability.goals[CHAT_GOAL].speech.speech == SPEECH
            assert session.execution.cognition._reusable
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(run())


@pytest.mark.parametrize("case", ["positive", "generic", "unknown-stop", "expired"])
def test_l2_rebuild_requires_proven_unsubmitted_stop_and_remaining_time(tmp_path, case):
    async def run():
        backend, body = GuardBackend("REPLY"), ChatBody()
        stop, worker, session = await opened(tmp_path / "self", backend, body, [NOTE],
                                             seconds=.06 if case == "expired" else 1)
        cog = session.execution.cognition
        try:
            await seen(session, body, SPEECH)
            await until(lambda: len(backend.requests) == 1)
            first = backend.requests[0]
            full = json.loads(backend.inputs[0].prompt)
            assert full["understanding"] and full["speech"] == SPEECH.text
            exc = (ContextOverflow("post disposition is not known") if case == "generic"
                   else PreDispatchContextOverflow("prepared input too large"))
            first.reply.set_exception(exc)
            await asyncio.wait_for(first.stop_requested.wait(), 1)
            assert cog.slot.locked() and cog.latest_think["status"] == "STOPPING"
            assert len(backend.inputs) == 1 and not body.sent
            if case == "expired":
                # STOP itself remains allowed, but a new preparation cannot
                # receive a second inference timeout after the original one.
                await asyncio.sleep(.10)
            assert len(backend.inputs) == 1
            first.proof.set_result(case != "unknown-stop")
            if case == "unknown-stop":
                with pytest.RaisesGroup(BackendStopUnknown, flatten_subgroups=True):
                    await asyncio.wait_for(worker, 2)
                assert cog.latest_think["status"] == "STOP_UNKNOWN" and not cog._reusable
                assert len(backend.inputs) == 1 and not body.sent and not backend.submissions
                return
            await until(lambda: bool(events(session, "RUN_ENDED")))
            (ended,) = events(session, "RUN_ENDED")
            await stable(session, body)
            if case == "positive":
                assert len(backend.inputs) == 2 and len(backend.submissions) == len(body.sent) == 1
                compact = json.loads(backend.inputs[1].prompt)
                assert compact == dict(full, understanding=[])
                assert backend.inputs[0].ref == backend.inputs[1].ref
                assert ended["outcome"] == "SUCCESS"
            else:
                assert len(backend.inputs) == 1 and not body.sent and not backend.submissions
                assert ended["outcome"] != "SUCCESS"
                if case == "generic":
                    assert ended["reason"] == "NO_CHAT_REPLY"
                    assert not cog.context._adapter_input_rejections
                else:
                    assert (ended["outcome"], ended["reason"]) == (None, "THINK_REBUILD_DEADLINE")
                    assert not cog.context._adapter_input_rejections
                    assert session.execution.capability.goals[CHAT_GOAL].speech.speech == SPEECH
                    assert "REPLY" in {c.skill.skill_id for c in cog.context.presentable()}
                    assert len(backend.selects) == 1  # No autonomous re-exposure on identical frames.

                    # A genuinely new ordinary choice is independent of a
                    # timed-out compact attempt; the original speech survives.
                    backend.resume_next = True
                    body.hunger = 12
                    await session.perception.wait_through(body.publish())
                    await until(lambda: len(body.sent) == 1)
                    await stable(session, body)
                    assert len(backend.inputs) == 2 and len(backend.submissions) == 1
                    assert body.sent[0][0].speech == SPEECH
                    assert any(row["outcome"] == "SUCCESS" for row in events(session, "RUN_ENDED"))
            assert first.stop_calls == 1 and cog._reusable
        finally:
            if not worker.done():
                for req in backend.requests:
                    if not req.proof.done():
                        req.proof.set_result(True)
                stop.set()
                await asyncio.wait_for(worker, 2)

    asyncio.run(run())


@pytest.mark.parametrize("change", ["unchanged", "lost-interest", "different-world"])
def test_unsubmitted_question_rebuild_uses_still_valid_run_owned_evidence(tmp_path, change):
    async def run():
        backend, body = GuardBackend("QUESTION"), Body((), kinds=("pig",))
        stop, worker, session = await opened(tmp_path / "self", backend, body, [])
        try:
            await until(lambda: len(backend.requests) == 1)
            first = backend.requests[0]
            full = json.loads(backend.inputs[0].prompt)
            assert full["observed_nearby_kind"] == "pig" and full["observed_objects"]
            first.reply.set_exception(PreDispatchContextOverflow("prepare rejected optional observation"))
            await asyncio.wait_for(first.stop_requested.wait(), 1)
            if change == "lost-interest":
                body.kinds = ()
            elif change == "different-world":
                body.world = "minecraft:the_nether"
            await session.perception.wait_through(body.publish())
            assert len(backend.inputs) == 1 and not backend.submissions
            first.proof.set_result(True)
            await until(lambda: bool(events(session, "RUN_ENDED")))
            (ended,) = events(session, "RUN_ENDED")
            await stable(session, body)
            if change == "unchanged":
                assert len(backend.inputs) == 2 and len(backend.submissions) == 1
                compact = json.loads(backend.inputs[1].prompt)
                assert compact["goal"] == full["goal"] and compact["observed_nearby_kind"] == "pig"
                assert "observed_objects" not in compact
                assert backend.inputs[0].ref == backend.inputs[1].ref
                assert ended["reason"] == "QUESTION_REGISTERED"
                assert session.memory.inspect(ended["question_id"])["kind"] == "QUESTION"
            else:
                assert len(backend.inputs) == 1 and not backend.submissions
                assert ended["reason"] == "STALE_QUESTION" and "question_id" not in ended
            assert not body.writes and first.stop_calls == 1
        finally:
            for req in backend.requests:
                if not req.proof.done():
                    req.proof.set_result(True)
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(run())
