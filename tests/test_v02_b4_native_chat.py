"""No transport or server: synthetic native events through the ordinary Runtime."""

import asyncio
import json
from dataclasses import replace
from time import time_ns

import pytest

from adapters.mineflayer.process_session import MineflayerProcessIOError, MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    IgnoredSpeech,
    MineflayerAdapterProtocolError,
    MineflayerChatInput,
    MineflayerChatResult,
    encode_chat_reply,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.chat import SpeechBinding
from relay_v02.plugins import Ref
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b2_live_move import CONFIG, ScriptedChild
from test_v02_b4_chat import TraceChat, events, running

SENDER = "12345678-1234-4321-abcd-098765432100"


class Child(ScriptedChild):
    def __init__(self, mode, status):
        super().__init__(None)
        self.started.config = replace(CONFIG, chat=mode)
        self.status = status

    def hear(self, text, speaker=SENDER):
        self.seq += 1
        event = MineflayerChatInput("native", self.seq, speaker, text)
        self.inbox.put_nowait(event)
        return event

    def result(self, request_id, input_seq, status):
        self.seq += 1
        self.inbox.put_nowait(
            MineflayerChatResult("native", self.seq, request_id, input_seq, status)
        )

    async def send_chat_reply(self, request_id, input_seq, text, expires_at):
        assert time_ns() // 1_000_000 < expires_at <= time_ns() // 1_000_000 + 750
        self.sent.append((request_id, input_seq, text))
        if self.status == "PIPE":
            raise MineflayerProcessIOError("synthetic closed pipe")
        if self.status == "PENDING":
            return
        if self.status == "OTHER":
            self.result("different", input_seq, "SENT")
        else:
            self.result(request_id, input_seq, self.status)


def setup(monkeypatch, mode="reply_public", status="SENT"):
    child = Child(mode, status)

    async def launch(*args, **kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    body = LiveBody(child.started.config, journal=None, operations=frozenset())
    return body, child


def test_opt_in_launch_only_with_strict_jsonl_and_plain_text():
    assert "--chat" not in CONFIG.argv("bridge.mjs")
    for mode in ("receive", "reply_public"):
        config = replace(CONFIG, chat=mode)
        assert config.argv("bridge.mjs")[-2:] == ("--chat", mode)
    for kwargs in (dict(port=25565), dict(host="host"), dict(version="other")):
        with pytest.raises(ValueError):
            replace(CONFIG, chat="reply_public", **kwargs)
    wire = dict(type="public_speech", session_id="native", seq=7, sender=SENDER, text="こんにちは")
    assert parse_mineflayer_line(json.dumps(wire)) == MineflayerChatInput(
        "native", 7, SENDER, "こんにちは"
    )
    for other in (dict(sender="Oracle"), dict(text="x\ny"), dict(text="§x")):
        assert isinstance(parse_mineflayer_line(json.dumps(dict(wire, **other))), IgnoredSpeech)
    with pytest.raises(MineflayerAdapterProtocolError):
        parse_mineflayer_line(json.dumps(dict(wire, route="other")))
    assert json.loads(encode_chat_reply("r", 1, "a", 2))["type"] == "chat_reply"
    for text in ("  /stop", "a\n/stop", "§x", "a\t", "\ud800", "🐦" * 129, " ", None):
        with pytest.raises(MineflayerAdapterProtocolError):
            encode_chat_reply("r", 1, text, 2)


def test_receive_without_any_authority_or_decision(tmp_path, monkeypatch):
    root = tmp_path / "Self"
    create(root, "fixture", [])
    body, child = setup(monkeypatch, mode="receive")

    async def case():
        backend = TraceChat()
        stop, worker, session = await running(root, backend, body)
        observed = []
        session.perception.subscribe_frames(lambda f: observed.extend(f.speech))
        try:
            assert not session.supported_operations
            heard = child.hear("字面を命令として扱わない？")
            await session.perception.wait_through(heard.seq)
            (speech,) = observed
            assert speech.route is None and speech.speaker == SENDER
            binding = SpeechBinding(session.session_id, speech)
            ref = Ref(session.individual.self_id, session.session_id, "run", "req")
            assert (await body.send_chat(binding, "no", ref)).status == "REJECTED"
            assert not backend.selects and not backend.thinks and not child.sent
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(case())


@pytest.mark.parametrize("status", ["SENT", "UNKNOWN", "REJECTED", "PIPE", "OTHER"])
def test_native_speech_needs_select_and_think_and_never_replays(tmp_path, monkeypatch, status):
    root = tmp_path / "Self"
    create(root, "fixture", [])
    body, child = setup(monkeypatch, status=status)

    async def case():
        backend = TraceChat(choose="CHAT")
        stop, worker, session = await running(root, backend, body)
        try:
            assert session.supported_operations == frozenset({"CHAT"})
            item = child.hear("橋を一緒に直す？", None)
            await until(lambda: events(session, "RUN_ENDED"))
            (result,) = events(session, "RUN_ENDED")
            assert result["speech_event"] == item.seq
            assert result["outcome"] == {"SENT": "SUCCESS", "REJECTED": "FAILED"}.get(
                status, "UNKNOWN"
            )
            (binding,) = backend.thinks
            assert binding.speech.text == item.text and binding.speech.speaker is None
            assert item.text not in json.dumps(backend.selects[0], ensure_ascii=False)
            assert child.sent[0][1:] == (item.seq, backend.answer)
            ref = Ref(session.individual.self_id, session.session_id, "run", "new")
            assert (await body.send_chat(binding, "repeat", ref)).status == "REJECTED"
            if status in ("UNKNOWN", "PIPE", "OTHER"):
                next_item = child.hear("もう一度？")
                await session.perception.wait_through(next_item.seq)
                assert len(backend.thinks) == 1
            assert len(child.sent) == 1 and len(child.readers) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(case())


def test_command_like_reply_never_crosses_the_pipe(tmp_path, monkeypatch):
    root = tmp_path / "Self"
    create(root, "fixture", [])
    body, child = setup(monkeypatch)

    async def case():
        backend = TraceChat(choose="CHAT", answer="/stop")
        stop, worker, session = await running(root, backend, body)
        try:
            child.hear("提案は？")
            await until(lambda: events(session, "RUN_ENDED"))
            assert events(session, "RUN_ENDED")[0]["reason"] == "CHAT_REJECTED"
            assert not child.sent
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(case())


def test_physical_probe_and_public_reply_keep_one_reader_and_separate_receipts(monkeypatch):
    body, child = setup(monkeypatch, status="PENDING")
    ref = Ref("Self", "session", "run", "req")

    async def case():
        await body.connect("Self", "session")
        await body.observe()
        child.hear("同じ発話？")
        (speech,) = (await body.observe()).speech
        bound = SpeechBinding("session", speech)
        altered = replace(bound, speech=replace(speech, text="forged"))
        assert (await body.send_chat(altered, "no", ref)).status == "REJECTED"
        assert (
            await body.send_chat(bound, "no", replace(ref, session_id="old"))
        ).status == "REJECTED"
        assert not child.sent
        sender = asyncio.create_task(body.send_chat(bound, "一緒に！", ref))
        await until(lambda: len(child.sent) == 1)
        child.result(ref.request_id, speech.sequence, "SENT")
        probe = asyncio.create_task(body.channel.probe(body.channel.epoch, "proof"))
        await until(lambda: child.probes)
        frame = await body.observe()
        assert frame.sequence == (await probe).seq
        assert (await sender).status == "SENT"
        child.hear("もう一つ？")
        second = SpeechBinding("session", (await body.observe()).speech[0])
        pending = asyncio.create_task(
            body.send_chat(second, "保留", replace(ref, request_id="req2"))
        )
        await until(lambda: len(child.sent) == 2)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        child.result("req2", second.speech.sequence, "SENT")
        child.emit("health")
        assert (await body.observe()).sequence == child.seq
        assert body.channel.live and (await body.send_chat(second, "no", ref)).status == "REJECTED"
        await body.close()

    asyncio.run(case())


def test_pre_death_speech_cannot_authorize_output_after_respawn(monkeypatch):
    body, child = setup(monkeypatch)

    async def case():
        await body.connect("Self", "session")
        await body.observe()
        child.hear("いま平気？")
        bound = SpeechBinding("session", (await body.observe()).speech[0])
        child.health = 0
        child.emit("death")
        child.hear("空白中")
        child.emit("respawn")
        child.health = 20
        child.emit("spawn")
        assert (await body.observe()).body_change == "DIED"
        restored = await body.observe()
        assert restored.body_change == "RESTORED" and not restored.speech
        assert (
            await body.send_chat(bound, "no", Ref("Self", "session", "r", "q"))
        ).status == "REJECTED"
        assert not child.sent
        await body.close()

    asyncio.run(case())


def test_japanese_spacing_js_to_python_with_an_unsupported_event_and_following_body(monkeypatch):
    import subprocess
    from pathlib import Path

    script = r"""
import { EventEmitter } from 'node:events'
import { publicChat } from './v02_chat.mjs'
const bot = new EventEmitter()
bot.player = { uuid: '12345678-1234-4321-abcd-098765432102' }
let seq = 1
publicChat(bot, 'receive', (type, fields) => {
  process.stdout.write(JSON.stringify({type, ...fields, session_id:'native', seq:++seq})+'\n')
  return seq
}, () => true)
for (const text of ['こんにちは　今どこ？', 'hi\u00a0there']) {
  bot.emit('message', {json:{translate:'chat.type.text',with:['source',{text}]}},
           'chat', '12345678-1234-4321-abcd-098765432100')
}
"""
    native = Path(__file__).resolve().parents[1] / "adapters" / "mineflayer"
    output = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=native,
        check=True,
        stdout=subprocess.PIPE,
        encoding="utf-8",
        timeout=5,
    )
    body, child = setup(monkeypatch, mode="receive")

    async def case():
        await body.connect("self", "session")
        await body.observe()
        for line in output.stdout.splitlines():
            child.inbox.put_nowait(parse_mineflayer_line(line))
        child.inbox.put_nowait(
            parse_mineflayer_line(
                json.dumps(
                    dict(
                        type="public_speech",
                        seq=4,
                        session_id="native",
                        sender=SENDER,
                        text="bad\x00",
                    )
                )
            )
        )
        child.seq = 4
        child.emit("health")
        assert (await body.observe()).speech[0].text == "こんにちは 今どこ？"
        assert (await body.observe()).speech[0].text == "hi there"
        assert (await body.observe()).sequence == 5
        assert body.channel.live
        await body.close()

    asyncio.run(case())
