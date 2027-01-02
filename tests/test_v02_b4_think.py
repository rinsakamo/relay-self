"""CG05/UD11/UD12 through CPU Runtime: reply and Understanding are independent."""

import asyncio
import json
import sqlite3
from contextlib import closing

import pytest

from relay_v02.chat import Speech
from relay_v02.control import inspect
from relay_v02.decision import FOOD, Candidate
from relay_v02.storage import create, restore
from test_v02_a2 import until
from test_v02_b4_chat import ChatBody, TraceChat, events, running, seen


@pytest.fixture
def root(tmp_path):
    root = tmp_path / "self"
    create(root, "模擬Self", ["屋根は青だと思う。", "別件" * 2600])
    return root


class Structured(TraceChat):
    def __init__(self, produce):
        super().__init__(choose="CHAT")
        self.produce = produce
        self.inputs = []
        self.gate = None

    async def reply(self, request):
        self.inputs.append(request)
        if self.gate:
            await self.gate.wait()
        return self.produce(request)


def response(delta=None):
    return json.dumps(
        {"result": {"reply": "赤い屋根の続きをやろう。"}, "understanding_delta": delta},
        ensure_ascii=False,
    )


def modify(identifier, text="屋根は赤。"):
    return dict(op="MODIFY", id=identifier, text=text, epistemic_status="INFERRED")


def add():
    return dict(op="ADD", text="入口は東側から。", lenses=["WORLD"], epistemic_status="INFERRED")


def run_exchange(root, produce, verify):
    async def case():
        backend, body = Structured(produce), ChatBody()
        stop, worker, session = await running(root, backend, body)
        try:
            await seen(session, body, Speech(5, "屋根は赤だよ。", "speaker-1", "route-1"))
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            verify(backend.inputs[0], body, session, events(session, "RUN_ENDED")[0])
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_bound_revision_and_presented_ids_apply_both_then_persist(root):
    initial = restore(root).understanding
    visible, omitted = [e["id"] for e in initial.entries]

    def verify(req, body, session, result):
        current = session.individual.understanding
        assert req.presented_ids == {visible} and req.revision == initial.revision
        assert "屋根は赤だよ。" in req.prompt and "別件" not in req.prompt
        assert "route-1" not in req.prompt
        assert current.revision == initial.revision + 1
        first, second, third = current.entries
        assert first["id"] == visible and first["text"] == "屋根は赤。"
        assert second["id"] == omitted and second == initial.entries[1]
        assert third["text"] == "入口は東側から。" and third["goal_tags"] == []
        assert (
            first["refs"]
            == third["refs"]
            == [
                {
                    "session_id": session.session_id,
                    "run_id": result["run_id"],
                    "request_id": result["request_id"],
                    "speech_event": 5,
                }
            ]
        )
        assert body.sent[0][1] == "赤い屋根の続きをやろう。"
        assert result["reason"] == "CHAT_SENT" and result["understanding_update"] == "APPLIED"
        assert [r["op"] for r in result["understanding_changes"]] == ["MODIFY", "ADD"]
        assert result["understanding_changes"][0]["before"] == initial.entries[0]
        assert result["understanding_changes"][0]["after"] == first
        # Old/new change pairs belong to history/Memory, not implicit L1 Recent.
        compiled = session.execution.cognition.context.compile(
            4096, pick=Candidate(FOOD, "food", 1)
        )
        assert compiled is not None and "understanding_changes" not in compiled[0]

    run_exchange(root, lambda _: response([modify(visible), add()]), verify)
    saved = restore(root)
    assert saved.understanding.revision == initial.revision + 1
    assert saved.understanding.entries[0]["text"] == "屋根は赤。"
    with closing(sqlite3.connect(root / "memory.sqlite3")) as db:
        (experience,) = db.execute("SELECT payload FROM records WHERE kind='EXPERIENCE'").fetchall()
    assert (
        json.loads(experience[0])["payload"]["understanding_changes"][0]["before"]
        == initial.entries[0]
    )


@pytest.mark.parametrize("delta_shape", ["not-list", "delete", "new-general", "second-invalid"])
def test_invalid_optional_shape_keeps_reply_but_never_updates(root, delta_shape):
    initial = restore(root).understanding
    raw = {
        "not-list": {"op": "ADD"},
        "delete": [{"op": "DELETE", "id": initial.entries[0]["id"]}],
        "new-general": [{**add(), "goal_tags": ["GENERAL"]}],
        "second-invalid": [add(), {**add(), "epistemic_status": "CERTAIN"}],
    }[delta_shape]

    def verify(req, body, session, result):
        assert body.sent[0][1] == "赤い屋根の続きをやろう。"
        assert result["understanding_update"] == "INVALID"
        assert session.individual.understanding == initial

    run_exchange(root, lambda _: response(raw), verify)
    assert restore(root).understanding == initial


def test_valid_add_is_not_committed_if_other_operation_targets_omitted_entry(root):
    initial = restore(root).understanding
    omitted = initial.entries[1]["id"]

    def verify(req, body, session, result):
        assert omitted not in req.presented_ids
        assert body.sent[0][1] == "赤い屋根の続きをやろう。"
        assert result["understanding_update"] == "REJECTED"
        assert session.individual.understanding == initial

    run_exchange(root, lambda _: response([add(), modify(omitted)]), verify)


@pytest.mark.parametrize(
    "raw",
    [
        '{"result": ',
        '{"result":{"reply":" "},"understanding_delta":[]}',
        '{"result":{"reply":"first","reply":"second"}}',
        'prefix {"result":{"reply":"something"}}',
    ],
)
def test_invalid_main_or_envelope_never_sends_or_updates(root, raw):
    initial = restore(root).understanding

    def verify(req, body, session, result):
        assert not body.sent and result["reason"] == "NO_CHAT_REPLY"
        assert session.individual.understanding == initial

    run_exchange(root, lambda _: raw, verify)


def test_modification_without_change_does_not_advance_revision(root):
    initial = restore(root).understanding
    first = initial.entries[0]
    same = {**modify(first["id"], first["text"]), "epistemic_status": first["epistemic_status"]}

    def verify(req, body, session, result):
        assert body.sent and session.individual.understanding == initial
        assert result["understanding_update"] == "UNCHANGED"

    run_exchange(root, lambda _: response([same]), verify)


@pytest.mark.parametrize("stop_requested", [False, True])
def test_stale_revision_keeps_reply_but_cancelled_request_never_applies(root, stop_requested):
    async def case():
        backend, body = Structured(lambda _: response([add()])), ChatBody()
        backend.gate = asyncio.Event()
        stop, worker, session = await running(root, backend, body)
        previous = session.individual.understanding.revision
        try:
            await seen(session, body, Speech(3, "返事を待つよ。", "speaker", "route"))
            await until(lambda: bool(backend.inputs))
            if stop_requested:
                stop.set()
                await asyncio.wait_for(worker, 3)
                backend.gate.set()
                assert not body.sent
                assert session.individual.understanding.revision == previous
            else:
                session.individual.understanding.revision += 1
                backend.gate.set()
                await until(lambda: len(events(session, "RUN_ENDED")) == 1)
                assert body.sent
                assert events(session, "RUN_ENDED")[0]["understanding_update"] == "REJECTED"
                assert len(session.individual.understanding.entries) == 2
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_routine_console_inspection_does_not_expose_speech_binding(root):
    async def case():
        backend, body = Structured(lambda _: response()), ChatBody()
        backend.gate = asyncio.Event()
        stop, worker, session = await running(root, backend, body)
        try:
            await seen(session, body, Speech(1, "発話原文の印", "speaker-marker", "route-marker"))
            await until(lambda: bool(backend.inputs))
            for page in ("overview", "runtime", "cognition", "timeline"):
                result = json.dumps(inspect(session, page, {}), ensure_ascii=False)
                assert all(
                    s not in result for s in ("発話原文の印", "speaker-marker", "route-marker")
                )
                if page != "timeline":
                    assert "communication:RESPOND:self" in result
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())
