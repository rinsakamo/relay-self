"""B4 reply receipt concurrency and cancellation on the ordinary Runtime path."""

import asyncio

import pytest

from relay_v02 import storage
from relay_v02.chat import Speech
from test_v02_a2 import until
from test_v02_b4_chat import ChatBody, TraceChat, events, running, seen
from test_v02_b4_think import Structured, add, response


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "self"
    storage.create(path, "模擬", [])
    return path


def test_next_l1_and_think_run_while_previous_chat_receipt_is_waiting(root):
    async def case():
        backend, body = TraceChat(choose="CHAT"), ChatBody()
        body.ack_gate = asyncio.Event()
        stop, worker, session = await running(root, backend, body)
        try:
            a = Speech(1, "赤い屋根を作ろう？", "A", "route-A")
            b = Speech(2, "青い壁を作ろう？", "B", "route-B")
            await seen(session, body, a)
            await until(lambda: len(body.sent) == 1)
            (a_run,) = session.execution.runs.values()
            await seen(session, body, a, b)
            # A is still awaiting receipt, while B already had a separate L1/THINK.
            await until(lambda: len(body.sent) == 2)
            assert a_run.ref.run_id in session.execution.runs
            assert not events(session, "RUN_ENDED")
            assert [s.speech for s in backend.thinks] == [a, b]
            assert [s[0].speech.route for s in body.sent] == ["route-A", "route-B"]
            assert len(backend.selects) == 2
            body.ack_gate.set()
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            assert {r["speech_event"] for r in events(session, "RUN_ENDED")} == {1, 2}
        finally:
            body.ack_gate.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_cancelling_sent_chat_after_understanding_acceptance_is_unknown_not_rollback(root):
    async def case():
        backend, body = Structured(lambda _: response([add()])), ChatBody()
        body.ack_gate = asyncio.Event()
        stop, worker, session = await running(root, backend, body)
        try:
            await seen(session, body, Speech(1, "入口はこちら？", "A", "route-A"))
            await until(lambda: len(body.sent) == 1)
            (run_id,) = session.execution.runs
            assert session.individual.understanding.entries[0]["text"] == add()["text"]
            assert session.execution.cancel(run_id)
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            (terminal,) = events(session, "RUN_ENDED")
            assert terminal["reason"] == "CANCELLED_AFTER_DISPATCH"
            assert terminal["outcome"] == "UNKNOWN"
            assert terminal["understanding_update"] == "APPLIED"
            assert session.individual.understanding.entries[0]["text"] == add()["text"]
            assert not session.execution.cancel(run_id)
        finally:
            body.ack_gate.set()
            stop.set()
            await asyncio.wait_for(worker, 3)
        assert storage.restore(root).understanding.entries[0]["text"] == add()["text"]

    asyncio.run(case())
