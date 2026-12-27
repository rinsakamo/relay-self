"""Ordinary Runtime and real Adapter framing; no HTTP server or model is started."""

import asyncio
import json
from threading import Event

import pytest

from relay_v02.llama_backend import THINK_DEV_TOKENS
from relay_v02.memory import memory
from relay_v02.perception import State
from relay_v02.plugins import SurvivalWorld
from relay_v02.storage import create, restore
from test_v02_a2 import until
from test_v02_b4_chat import events, running
from test_v02_c2_question import MODEL, QuestionBackend

NOTES = ["私が見た足場を頼りに戻る。", "暗い森では余裕を持つ。", "私はRelay。"]
BEFORE = "森では暗くなる前に、見えた足場を頼りに戻る。"


@pytest.fixture
def root(tmp_path):
    root = tmp_path / "individual"
    create(root, "慎重に振る舞う。", NOTES)
    return root


class RestBody(SurvivalWorld):
    def __init__(self, resting=0):
        super().__init__(hunger=20, health=12, threat=0)
        self.resting = resting
        self.allow_rest_end = asyncio.Event()
        self.body_calls = []

    def states(self):
        return (*super().states(), State("Resting", self.resting))

    async def before_apply(self, operation):
        self.body_calls.append(operation)
        assert operation == "REST"
        self.resting = 1
        self.publish()
        try:
            await self.allow_rest_end.wait()
        finally:
            self.resting = 0


class DreamBackend(QuestionBackend):
    def __init__(self, *, choose_rest=False, mode="normal", result="change"):
        super().__init__()
        self.choose_rest = choose_rest
        self.dream_mode = mode
        self.dream_result = result
        self.preparing = Event()
        self.could_prepare = Event()
        self.offered = []

    def _http(self, path, payload=None):
        if path not in ("/apply-template", "/v1/chat/completions"):
            return super()._http(path, payload)
        data = json.loads(payload["messages"][1]["content"])
        if path == "/apply-template":
            if data["profile"] == "DREAM" and self.dream_mode == "prepare":
                self.preparing.set()
                assert self.could_prepare.wait(3), "test did not release preparation"
            return super()._http(path, payload)
        self.calls.append(path)
        if "grammar" in payload:
            ids = {
                value["skill"]["skill_id"]: key
                for key, value in data["options"].items() if value != "DEFER"
            }
            self.offered.append(ids)
            defer = next(key for key, value in data["options"].items() if value == "DEFER")
            reply = ids.get("DREAM") or (ids.get("REST") if self.choose_rest else None) or defer
            finish, tokens = "length", 1
        else:
            assert data["profile"] == "DREAM"
            self.requests.append(payload)
            if self.dream_mode == "hold":
                self.dispatched.set()
                assert self.release.wait(3), "test did not release response"
            ids = [e["id"] for e in data["subjects"]]
            changes = []
            if self.dream_result == "change":
                changes = [
                    {
                        "op": "MODIFY", "id": ids[0], "text": BEFORE,
                        "epistemic_status": "INFERRED",
                    },
                    {"op": "DELETE", "id": ids[1]},
                    {"op": "ADD", "text": "ほかの地形には同じ目印を仮定しない。",
                     "lenses": ["WORLD"], "epistemic_status": "HYPOTHETICAL"},
                ]
            if self.dream_result == "partial":
                ids = ids[:1]
            if self.dream_result == "unpresented":
                changes = [
                    {"op": "MODIFY", "id": ids[0], "text": BEFORE,
                     "epistemic_status": "INFERRED"},
                    {"op": "DELETE", "id": "8be50399-9c7e-49b7-a693-404d7eb80111"},
                ]
            if self.dream_result == "observed":
                changes = [{"op": "MODIFY", "id": ids[0], "text": BEFORE,
                            "epistemic_status": "OBSERVED"}]
            reply = json.dumps({"result": {"evaluated_ids": ids, "changes": changes}})
            finish, tokens = ("length" if self.dream_result == "truncated" else "stop"), 85
        return {
            "model": MODEL,
            "choices": [{"finish_reason": finish,
                         "message": {"role": "assistant", "content": reply}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": tokens},
        }


def dream_end(session):
    return next((row for row in events(session, "RUN_ENDED") if row["skill_id"] == "DREAM"), None)


def test_dream_is_an_ordinary_root_during_rest_and_changes_survive_reload(root):
    async def case():
        body, backend = RestBody(), DreamBackend(choose_rest=True)
        stop, worker, session = await running(root, backend, body)
        try:
            await until(lambda: dream_end(session) is not None)
            result = dream_end(session)
            assert result["reason"] == "DREAM_REVIEWED"
            assert "parent_run_id" not in result
            rest = [r for r in session.execution.active() if r["operation"] == "REST"]
            assert len(rest) == 1 and rest[0]["short_dream_target"] == result["target"]
            assert body.body_calls == ["REST"]
            assert list(backend.offered[0]) == ["REST"]
            assert list(backend.offered[1]) == ["DREAM"]

            (request,) = backend.requests
            assert request["max_tokens"] == THINK_DEV_TOKENS
            assert request["chat_template_kwargs"] == {"enable_thinking": False}
            assert list(request["response_format"]["schema"]["properties"]) == ["result"]
            data = json.loads(request["messages"][1]["content"])
            assert "understanding" not in data and data["current"]["resting"] == 1
            assert len(data["subjects"]) == 2 and data["soul"] == session.individual.soul.text
            assert {e["id"] for e in data["subjects"]} == set(result["dream_evaluated_ids"])
            assert [c["op"] for c in result["understanding_changes"]] == ["MODIFY", "DELETE", "ADD"]
            assert session.individual.understanding.revision == 2

            # New body frames within the same rest do not start another review.
            body.health = 13
            await session.perception.wait_through(body.publish())
            body.resting = None
            await session.perception.wait_through(body.publish())
            body.resting = 1
            await session.perception.wait_through(body.publish())
            await until(lambda: not session.execution.pending.is_set())
            assert len(backend.requests) == 1
            backend.choose_rest = False
            body.allow_rest_end.set()
            await until(lambda: any(r["skill_id"] == "REST" for r in events(session, "RUN_ENDED")))
            event = next(e for e in session.individual.continuity.history
                         if e["event_type"] == "RUN_ENDED" and e["payload"] == result)
            return result, event["session_id"] + ":" + event["event_id"]
        finally:
            body.allow_rest_end.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    row, experience = asyncio.run(case())
    saved = restore(root)
    assert saved.understanding.revision == 2
    changed = next(e for e in saved.understanding.entries if e["text"] == BEFORE)
    assert changed["source"] == "DREAM" and changed["reviewed_at"]
    assert changed["refs"][0]["request_id"] == row["request_id"]
    assert changed["refs"][0]["opening_sequence"] <= changed["refs"][0]["input_sequence"]
    assert any(e["source"] == "INITIAL" and e["reviewed_at"] is None
               for e in saved.understanding.entries)
    with memory(root, saved.self_id) as stored:
        assert stored.inspect(experience)["payload"]["payload"]["understanding_changes"] == (
            row["understanding_changes"]
        )


@pytest.mark.parametrize(
    ("result", "reason", "revision"),
    [("unchanged", "DREAM_UNCHANGED", 2), ("partial", "NO_DREAM_RESULT", 1),
     ("unpresented", "DREAM_REJECTED", 1), ("observed", "NO_DREAM_RESULT", 1),
     ("truncated", "NO_DREAM_RESULT", 1)],
)
def test_dream_no_change_is_distinct_from_an_unreviewed_or_rejected_result(
    root, result, reason, revision,
):
    async def case():
        body, backend = RestBody(resting=1), DreamBackend(result=result)
        stop, worker, session = await running(root, backend, body)
        try:
            await until(lambda: dream_end(session) is not None)
            row = dream_end(session)
            assert row["reason"] == reason
            assert "understanding_changes" not in row
            body.health = 13
            await session.perception.wait_through(body.publish())
            await until(lambda: not session.execution.pending.is_set())
            assert len(backend.requests) == 1 and not body.body_calls
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())
    saved = restore(root)
    assert saved.understanding.revision == revision
    assert [entry["text"] for entry in saved.understanding.entries] == NOTES
    assert sum(entry["reviewed_at"] is not None for entry in saved.understanding.entries) == (
        2 if revision == 2 else 0
    )


@pytest.mark.parametrize("mode", ["prepare", "hold"])
def test_wake_only_blocks_dream_before_dispatch(root, mode):
    async def case():
        body, backend = RestBody(resting=1), DreamBackend(mode=mode, result="unchanged")
        stop, worker, session = await running(root, backend, body)
        try:
            evidence = backend.preparing if mode == "prepare" else backend.dispatched
            assert await asyncio.to_thread(evidence.wait, 2)
            body.resting = 0
            await session.perception.wait_through(body.publish())
            backend.could_prepare.set()
            backend.release.set()
            await until(lambda: dream_end(session) is not None)
            row = dream_end(session)
            assert row["reason"] == (
                "DREAM_NOT_STARTED" if mode == "prepare" else "DREAM_UNCHANGED"
            )
            assert len(backend.requests) == (mode == "hold")
            assert bool(row.get("dream_started")) == (mode == "hold")
        finally:
            backend.could_prepare.set()
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())
    assert restore(root).understanding.revision == (1 if mode == "prepare" else 2)


def test_rest_unknown_blocks_post_but_does_not_consume_that_opening(root):
    async def case():
        body, backend = RestBody(resting=1), DreamBackend(mode="prepare", result="unchanged")
        stop, worker, session = await running(root, backend, body)
        try:
            assert await asyncio.to_thread(backend.preparing.wait, 2)
            original = session.execution.capability.rest_opening
            body.resting = None
            await session.perception.wait_through(body.publish())
            backend.could_prepare.set()
            await until(lambda: dream_end(session) is not None)
            assert dream_end(session)["reason"] == "DREAM_NOT_STARTED"
            assert not backend.requests
            body.resting = 1
            await session.perception.wait_through(body.publish())
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            assert session.execution.capability.rest_opening == original
            assert len(backend.requests) == 1
            assert [e["reason"] for e in events(session, "RUN_ENDED")] == [
                "DREAM_NOT_STARTED", "DREAM_UNCHANGED",
            ]
            body.resting = None
            await session.perception.wait_through(body.publish())
            body.resting = 1
            await session.perception.wait_through(body.publish())
            await until(lambda: not session.execution.pending.is_set())
            assert len(backend.requests) == 1
        finally:
            backend.could_prepare.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_dream_timeout_confirms_slot_before_discarding_late_review(root):
    async def case():
        body, backend = RestBody(), DreamBackend(mode="hold", result="unchanged")
        stop, worker, session = await running(root, backend, body)
        try:
            await until(lambda: bool(backend.offered))
            cognition = session.execution.cognition
            cognition.inference_timeout = 0.15
            body.resting = 1
            await session.perception.wait_through(body.publish())
            assert await asyncio.to_thread(backend.dispatched.wait, 2)
            await until(lambda: cognition.latest_think["status"] == "STOPPING")
            assert cognition.slot.locked() and dream_end(session) is None
            backend.release.set()
            await until(lambda: dream_end(session) is not None)
            assert cognition.latest_think["status"] == "TIMEOUT"
            assert dream_end(session)["reason"] == "NO_DREAM_RESULT"
            assert len(backend.requests) == 1
        finally:
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())
    assert restore(root).understanding.revision == 1


def test_cancelled_dream_result_cannot_write_understanding(root):
    async def case():
        body, backend = RestBody(resting=1), DreamBackend(mode="hold")
        stop, worker, session = await running(root, backend, body)
        try:
            assert await asyncio.to_thread(backend.dispatched.wait, 2)
            run = next(r for r in session.execution.active() if r["skill_id"] == "DREAM")
            assert session.execution.cancel(run["run_id"])
            cognition = session.execution.cognition
            await until(lambda: cognition.latest_think["status"] == "STOPPING")
            backend.release.set()
            await until(lambda: dream_end(session) is not None)
            assert dream_end(session)["reason"] == "CANCELLED"
            assert len(backend.requests) == 1
        finally:
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())
    assert restore(root).understanding.revision == 1


def test_health_or_stationary_alone_never_proves_rest(root):
    async def case():
        body, backend = RestBody(resting=None), DreamBackend()
        stop, worker, session = await running(root, backend, body)
        try:
            await until(lambda: bool(backend.offered))
            assert list(backend.offered[0]) == ["REST"]
            assert not backend.requests and not body.body_calls
            assert dream_end(session) is None
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())
