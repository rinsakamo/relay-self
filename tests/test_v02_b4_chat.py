"""B4 CPU chat path through the real Runtime, no external chat service."""

import asyncio
import json
from dataclasses import replace

import pytest

from relay_v02.chat import Speech
from relay_v02.plugins import ChatReceipt, MockBackend, SurvivalWorld
from relay_v02.runtime import start
from relay_v02.storage import create, restore
from test_v02_a2 import until


@pytest.fixture
def root(tmp_path):
    root = tmp_path / "individual"
    create(root, "模擬Self", [])
    return root


class ChatBody(SurvivalWorld):
    def __init__(self, status="SENT", *, hunger=20, threat=0):
        super().__init__(health=20, hunger=hunger, threat=threat)
        self.handlers["CHAT"] = None  # Advertised via READY, dispatched via send_chat only.
        self.sent = []
        self.status = status
        self.ack_gate = None

    def say(self, *speech):
        super().publish()
        frame = self.frames.get_nowait()
        assert frame.sequence == self.sequence
        self.frames.put_nowait(replace(frame, speech=speech))
        return self.sequence

    async def send_chat(self, binding, text, ref):
        self.sent.append((binding, text, ref))
        if self.ack_gate:
            await self.ack_gate.wait()
        if self.status == "WRONG_ROUTE":
            wrong = replace(binding.speech, route="different")
            return ChatReceipt(ref, replace(binding, speech=wrong), "SENT")
        if self.status == "INTERRUPTED":
            raise ConnectionError("fake connection loss after attempted send")
        return ChatReceipt(ref, binding, self.status)


class TraceChat(MockBackend):
    def __init__(self, *, choose=None, answer="一緒に続きをやろう。"):
        self.selects = []
        self.thinks = []
        self.choose = choose
        self.answer = answer
        self.select_gate = None
        self.think_gate = None

    async def select(self, prompt, identifiers):
        data = json.loads(prompt)
        self.selects.append(data)
        if self.select_gate and len(self.selects) == 1:
            await self.select_gate.wait()
        if self.choose is None:
            return await super().select(prompt, identifiers)
        return next(
            k
            for k, v in data["options"].items()
            if (v == "DEFER" and self.choose == "DEFER")
            or (v != "DEFER" and v["skill"]["operation"] == self.choose)
        )

    async def reply(self, request):
        self.thinks.append(request.binding)
        if self.think_gate and len(self.thinks) == 1:
            await self.think_gate.wait()
        return json.dumps({"result": {"reply": self.answer}, "understanding_delta": None})


def events(session, kind):
    return [
        e["payload"]
        for e in session.individual.continuity.history
        if e["event_type"] == kind and e["session_id"] == session.session_id
    ]


async def running(root, backend, body):
    stop, ready = asyncio.Event(), asyncio.get_running_loop().create_future()
    worker = asyncio.create_task(start(root, backend, body, stop, ready.set_result))
    return stop, worker, await asyncio.wait_for(ready, 2)


async def seen(session, body, *speech):
    seq = body.say(*speech)
    await session.perception.wait_through(seq)


def test_original_speech_and_route_survive_new_speech_during_think(root):
    async def case():
        backend, body = TraceChat(choose="CHAT"), ChatBody()
        backend.think_gate = asyncio.Event()
        stop, worker, session = await running(root, backend, body)
        try:
            a = Speech(10, "青い箱、どこ？", "player-A", "chat-A")
            b = Speech(11, "赤い箱、どこ？", "player-B", "chat-B")
            await seen(session, body, a)
            await until(lambda: len(backend.thinks) == 1)
            assert session.execution.cognition.slot.locked()
            await seen(session, body, b)
            assert backend.thinks[0].speech == a
            assert not body.sent
            assert "青い箱" not in json.dumps(backend.selects[0], ensure_ascii=False)
            backend.think_gate.set()
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            assert [speech.speech for speech in backend.thinks] == [a, b]
            assert [s[0].speech for s in body.sent] == [a, b]
            assert [row["speech_event"] for row in events(session, "RUN_ENDED")] == [10, 11]
            assert [row["reason"] for row in events(session, "RUN_ENDED")] == ["CHAT_SENT"] * 2
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
        assert "青い箱" not in json.dumps(restore(root).continuity.history, ensure_ascii=False)

    asyncio.run(case())


def test_new_speech_before_select_applies_does_not_rebind_stale_choice(root):
    async def case():
        backend, body = TraceChat(choose="CHAT"), ChatBody()
        backend.select_gate = asyncio.Event()
        stop, worker, session = await running(root, backend, body)
        try:
            a = Speech(1, "青い箱、どこ？", "A", "chat-A")
            b = Speech(2, "赤い箱、どこ？", "B", "chat-B")
            await seen(session, body, a)
            await until(lambda: len(backend.selects) == 1)
            await seen(session, body, b)
            backend.select_gate.set()
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            assert len(backend.selects) == 2
            assert [b.speech for b in backend.thinks] == [b]
            assert [s[0].speech for s in body.sent] == [b]
            assert [row["speech_event"] for row in events(session, "SELECTED")] == [2]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


@pytest.mark.parametrize(
    "disposition", ["SENT", "REJECTED", "UNKNOWN", "WRONG_ROUTE", "INTERRUPTED"]
)
def test_duplicate_event_never_resends_during_or_after_chat(root, disposition):
    async def case():
        backend, body = TraceChat(choose="CHAT"), ChatBody(disposition)
        body.ack_gate = asyncio.Event()
        stop, worker, session = await running(root, backend, body)
        try:
            first = Speech(1, "ここに置く？", "A", "chat-A")
            await seen(session, body, first)
            await until(lambda: len(body.sent) == 1)
            await seen(session, body, first)
            assert len(backend.thinks) == 1
            body.ack_gate.set()
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            expected = {"SENT": "SUCCESS", "REJECTED": "FAILED"}.get(disposition, "UNKNOWN")
            assert events(session, "RUN_ENDED")[0]["outcome"] == expected
            await seen(session, body, first)
            await asyncio.sleep(0)
            assert len(body.sent) == len(backend.thinks) == 1
            replay_text = replace(first, sequence=2)
            await seen(session, body, replay_text)
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            assert [record[0].speech.sequence for record in body.sent] == [1, 2]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_self_echo_not_answered_unknown_speaker_not_guessed_and_no_route_not_sent(root):
    async def case():
        backend, body = TraceChat(choose="CHAT"), ChatBody()
        stop, worker, session = await running(root, backend, body)
        try:
            echo = Speech(1, "Oracleです。返事して？", session.individual.self_id, "lobby")
            unknown = Speech(2, echo.text, None, "lobby")
            no_route = Speech(3, "返事はどこ？", "player", None)
            await seen(session, body, echo, no_route)
            await asyncio.sleep(0)
            assert not backend.selects
            # A fresh unknown-source message with identical text is not presumed to be Self.
            unknown = replace(unknown, sequence=4)
            await seen(session, body, unknown)
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            assert [x[0].speech for x in body.sent] == [unknown]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_defer_means_no_think_and_chat_does_not_bypass_survival(root):
    async def case():
        backend, body = TraceChat(), ChatBody(hunger=12)
        stop, worker, session = await running(root, backend, body)
        try:
            await seen(session, body, Speech(1, "そこにいて。", "A", "chat-A"))
            await until(lambda: len(events(session, "RUN_ENDED")) >= 2)
            assert [e["operation"] for e in events(session, "RUN_ENDED")] == ["EAT", "CHAT"]
            assert len(backend.thinks) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

        backend, body = TraceChat(choose="DEFER"), ChatBody()
        stop, worker, session = await running(root, backend, body)
        try:
            await seen(session, body, Speech(1, "質問です？", "A", "chat-A"))
            await until(lambda: session.execution.defers == 1)
            assert not backend.thinks and not body.sent
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_shutdown_while_think_waits_cannot_send_old_reply(root):
    async def case():
        backend, body = TraceChat(choose="CHAT"), ChatBody()
        backend.think_gate = asyncio.Event()
        stop, worker, session = await running(root, backend, body)
        speech = Speech(1, "次は何をする？", "A", "chat-A")
        await seen(session, body, speech)
        await until(lambda: len(backend.thinks) == 1)
        stop.set()
        await asyncio.wait_for(worker, 3)
        assert not body.sent

        next_backend, next_body = TraceChat(choose="CHAT"), ChatBody()
        stop, worker, current = await running(root, next_backend, next_body)
        try:
            assert current.session_id != session.session_id
            old = backend.thinks[0]
            result = await current.execution.action.communicate(
                old, "遅れた返事", current.execution._ref()
            )
            assert result.reason == "STALE_CHAT_BINDING" and not next_body.sent
            await seen(current, next_body, speech)
            await until(lambda: len(events(current, "RUN_ENDED")) == 1)
            assert next_body.sent[0][0].session_id == current.session_id
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_invalid_think_output_is_not_dispatched(root):
    async def case():
        backend, body = TraceChat(choose="CHAT", answer="  "), ChatBody()
        stop, worker, session = await running(root, backend, body)
        try:
            await seen(session, body, Speech(1, "聞こえる？", "A", "chat-A"))
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            assert not body.sent
            assert events(session, "RUN_ENDED")[0]["reason"] == "NO_CHAT_REPLY"
            assert not events(session, "RUN_ENDED")[0]["chat_delivery_started"]
            assert not session.execution.pending.is_set()
            backend.answer = "聞こえているよ。"
            session.execution.pending.set()
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            assert events(session, "RUN_ENDED")[1]["chat_delivery_started"]
            assert events(session, "RUN_ENDED")[1]["reason"] == "CHAT_SENT"
            assert len(body.sent) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


@pytest.mark.parametrize("status", ["SENT", "UNKNOWN"])
def test_stale_schema_goal_cannot_bypass_execution_terminal_check(root, status):
    async def case():
        backend, body = TraceChat(choose="CHAT"), ChatBody(status)
        backend.think_gate = asyncio.Event()
        stop, worker, session = await running(root, backend, body)
        try:
            await seen(session, body, Speech(1, "もう一度？", "A", "chat-A"))
            await until(lambda: len(backend.thinks) == 1)
            (stale_goal,) = session.execution.capability.goals.values()
            backend.think_gate.set()
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            session.execution.capability.replace(stale_goal)
            session.execution.pending.set()
            await until(lambda: len(backend.selects) == 2)
            await asyncio.sleep(0)
            assert len(events(session, "SELECTED")) == 1
            assert len(backend.thinks) == len(body.sent) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())
