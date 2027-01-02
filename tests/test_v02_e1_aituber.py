"""Pinned protocol / actual Runtime CPU simulation; no socket or audio device."""
import asyncio
import json
from dataclasses import replace
from uuid import uuid4

import pytest

from relay_v02.aituber import _CAPABILITIES, AituberStartup, AituberWorld
from relay_v02.chat import SpeechBinding
from relay_v02.cli import config
from relay_v02.disclosure import SharedContext
from relay_v02.execution import Action
from relay_v02.plugins import ChatPlaybackPolicy, ChatReceipt, PresentationReceipt, Ref
from relay_v02.runtime import start
from relay_v02.storage import create, restore
from test_v02_a2 import until
from test_v02_e0_broadcast import PRIVATE, SOUL, Proxy, ends, first_world, running

NONCE = "z" * 32


class Renderer:
    """ASGI peer with the pinned external-linkage shape, no actual renderer."""

    def __init__(self, body, *, origin=b"http://localhost:3000", path="/ws/" + NONCE):
        self.incoming = asyncio.Queue()
        self.outgoing = asyncio.Queue()
        self.history = []
        self.session = "session_current"
        self.task = asyncio.create_task(body(
            {"type": "websocket", "path": path, "headers": [(b"origin", origin)],
             "query_string": b""}, self.incoming.get, self.send,
        ))
        self.incoming.put_nowait({"type": "websocket.connect"})

    async def send(self, event):
        if event["type"] == "websocket.send":
            event = json.loads(event["text"])
        self.history.append(event)
        await self.outgoing.put(event)

    async def tr(self, kind, payload=None, *, request=None, identifier=None, session=None):
        identifier = identifier or "msg_" + uuid4().hex
        event = {"version": "2", "id": identifier, "type": kind,
                 "sessionId": session or self.session, "payload": payload or {},
                 "timestamp": "2026-12-30T00:00:00Z"}
        if request is not None:
            event["requestId"] = request
        await self.incoming.put({"type": "websocket.receive", "text": json.dumps(event)})
        return identifier

    async def next(self, kind):
        while True:
            event = await asyncio.wait_for(self.outgoing.get(), 3)
            if event["type"] == kind:
                return event
            assert event["type"] != "websocket.close", event

    async def hello(self):
        await self.next("websocket.accept")
        ready = await self.next("session.ready")
        assert ready["payload"]["protocolVersion"] == "2"
        assert set(ready["payload"]["capabilities"]) == _CAPABILITIES
        event_id = await self.tr("session.hello", {
            "protocolVersion": "2", "capabilities": list(_CAPABILITIES),
        })
        assert (await self.next("ack"))["requestId"] == event_id

    async def comment(self, text="前の世界のことを教えて？", **extra):
        return await self.tr("chat.message", {"text": text, **extra})

    async def generated(self, request):
        for kind in ("chat.start", "chat.delta", "chat.done"):
            event = await self.next(kind)
            assert event["requestId"] == request
            if kind == "chat.delta":
                text = event["payload"]["text"]
                assert set(event["payload"]) == {"text", "role"}
        return text

    async def lifecycle(self, request, text, *, segment="segment_A", count=1):
        await self.tr("character.message.rendered", {"text": text, "role": "assistant"}, request=request)
        for kind in ("character.speech.start", "character.speech.done"):
            await self.tr(kind, {"speechSegmentId": segment, "text": text}, request=request)
        await self.tr("character.response.done", {"speechSegmentCount": count}, request=request)

    async def disconnect(self):
        await self.incoming.put({"type": "websocket.disconnect", "code": 1000})
        await asyncio.wait_for(self.task, 3)


def body(sid, version, **kwargs):
    return AituberWorld("studio", SharedContext(sid, version), nonce=NONCE, **kwargs)


async def launch(root, renderer_body, backend):
    stop, ready = asyncio.Event(), asyncio.get_running_loop().create_future()
    task = asyncio.create_task(start(root, backend, renderer_body, stop, ready.set_result))
    await until(lambda: renderer_body.identity is not None)
    renderer = Renderer(renderer_body)
    await renderer.hello()
    session = await asyncio.wait_for(ready, 3)
    return stop, task, session, renderer


async def shutdown(stop, task):
    stop.set()
    await asyncio.wait_for(task, 5)


@pytest.mark.parametrize("shared", [False, True])
def test_actual_runtime_native_presentation_evidence_is_not_acoustic_proof(tmp_path, shared):
    async def case():
        root = tmp_path / "self"
        sid = create(root, SOUL, [PRIVATE])
        ref = await first_world(root)
        before = restore(root)
        world = AituberWorld("studio", SharedContext(
            sid, before.soul.version, (ref,) if shared else ()), nonce=NONCE)
        backend = Proxy(inject_delta=True)
        stop, task, session, peer = await launch(root, world, backend)
        try:
            assert session.supported_operations == frozenset({"CHAT"})
            request = await peer.comment(viewer="forged", displayName="owner", reaction="POSITIVE")
            text = await peer.generated(request)
            assert not ends(session)  # generation ending does not prove playback
            assert PRIVATE not in text and "exp:1" not in text
            if shared:
                assert "満腹度は12から20" in text
            data = json.loads(backend.replies[0].prompt)
            assert data["dialogue_scope"]["speaker"] is None
            assert "relationship" not in data
            # Same text with a wrong request/session is not a playback terminal.
            await peer.tr("character.response.done", {"speechSegmentCount": 1},
                          request="old_request")
            await peer.tr("character.response.done", {"speechSegmentCount": 1},
                          request=request, session="old_session")
            await peer.tr("character.speech.start", {"speechSegmentId": "seg", "text": "wrong"},
                          request=request)
            await peer.tr("ping")
            await peer.next("pong")
            assert not ends(session)
            # Vendor callback can attest lifecycle, not successful TTS/acoustics.
            await peer.lifecycle(request, text)
            await until(lambda: len(ends(session)) == 1)
            payload = ends(session)[0]["payload"]
            assert (payload["reason"], payload["outcome"]) == ("CHAT_PRESENTATION_REPORTED", "UNKNOWN")
            assert payload["native_evidence"] == {
                "speech_segments": 1, "rendered": True, "playback_confirmed": False,
            }
            assert not world.playback_unconfirmed  # reported retirement, no duplicate dispatch
            assert not any(e["event_type"].startswith("SPEECH_CONTACT")
                           or e["event_type"].startswith("SPEECH_RESPONSE")
                           for e in session.individual.continuity.history)
            # Request ID replay cannot lead to another cognition or outgoing text.
            await peer.tr("chat.message", {"text": "replay"}, identifier=request)
            await peer.tr("ping")
            await peer.next("pong")
            assert len(backend.replies) == 1
            backend.defer = True
            request2 = await peer.comment("聞くだけです。返答不要。")
            done = await peer.next("chat.done")
            assert done["requestId"] == request2 and not done["payload"].get("text")
            assert len([x for x in peer.history if x["type"] == "chat.delta"]) == 1
            assert session.execution.defers == 1
            await peer.tr("character.response.done", {"speechSegmentCount": 0}, request=request2)
            await peer.tr("ping")
            await peer.next("pong")
            assert len(ends(session)) == 1
        finally:
            await shutdown(stop, task)
        after = restore(root)
        assert after.soul == before.soul
        assert after.long_goals.view() == before.long_goals.view()
        assert after.understanding.export() == before.understanding.export()
        assert world.restart_safe
        from test_v02_e0_broadcast import ScopedSurvival

        stop, task, resumed = await running(root, ScopedSurvival(hunger=20), Proxy(defer=True))
        try:
            assert resumed.individual.self_id == sid and resumed.session_id != session.session_id
            old_ref = Ref(sid, session.session_id, str(uuid4()), str(uuid4()))
            old_binding = backend.replies[0].binding
            assert (await world.send_chat(old_binding, "stale", old_ref)).status == "REJECTED"
        finally:
            await shutdown(stop, task)
    asyncio.run(case())


@pytest.mark.parametrize("failure", ["cancel", "error", "bad_count", "bad_segment", "timeout"])
def test_uncertain_playback_quarantined_and_no_diagnostic_is_spoken(tmp_path, failure):
    async def case():
        root = tmp_path / "self"
        sid = create(root, SOUL, [])
        world = body(sid, restore(root).soul.version, playback_policy=ChatPlaybackPolicy(2))
        stop, task, session, peer = await launch(root, world, Proxy())
        try:
            request = await peer.comment()
            text = await peer.generated(request)
            if failure == "cancel":
                await peer.tr("control.cancel", request=request)
            elif failure == "error":
                await peer.tr("character.speech.error", {"speechSegmentId": "A", "text": text}, request=request)
            elif failure == "bad_count":
                await peer.lifecycle(request, text, count=0)
            elif failure == "bad_segment":
                await peer.tr("character.speech.start", {"speechSegmentId": "A", "text": text}, request=request)
                await peer.tr("character.speech.done", {"speechSegmentId": "B", "text": text}, request=request)
                await peer.tr("character.response.done", {"speechSegmentCount": 1}, request=request)
            await until(lambda: len(ends(session)) == 1)
            assert ends(session)[0]["payload"]["outcome"] == "UNKNOWN"
            assert world.playback_unconfirmed
            newer = await peer.comment("second input")
            failed = await peer.next("chat.error")
            assert failed["requestId"] == newer and failed["payload"]["message"] == ""
            assert len([x for x in peer.history if x["type"] == "chat.delta"]) == 1
        finally:
            await shutdown(stop, task)
        assert not world.restart_safe
    asyncio.run(case())


def test_scope_handshake_and_predispatch_cancel_stale_binding():
    async def case():
        sid, session = str(uuid4()), str(uuid4())
        world = body(sid, "a" * 64)
        connect = asyncio.create_task(world.connect(sid, session))
        await until(lambda: world.identity is not None)
        origin = Renderer(world, origin=b"https://unknown")
        assert (await origin.next("websocket.close"))["code"] == 1008
        await origin.task
        path = Renderer(world, path="/ws/wrong-private-secret")
        assert (await path.next("websocket.close"))["code"] == 1008
        await path.task
        peer = Renderer(world)
        await peer.hello()
        assert await connect == {"CHAT"}
        assert (await world.observe()).percepts[0].type == "InterfaceReady"
        other = Renderer(world)
        assert (await other.next("websocket.close"))["code"] == 1008
        await other.task
        request = await peer.comment("hello")
        frame = await world.observe()
        binding = SpeechBinding(session, frame.speech[0])
        ref = Ref(sid, session, str(uuid4()), str(uuid4()))
        await peer.tr("control.cancel", request=request)
        assert (await peer.next("chat.done"))["payload"]["cancelled"]
        assert (await world.send_chat(binding, "old", ref)).status == "REJECTED"
        assert not world.playback_unconfirmed
        second = await peer.comment("hello again")
        assert second != request
        frame = await world.observe()
        assert frame.speech[0].speaker is None
        assert (await world.send_chat(binding, "replay", ref)).status == "REJECTED"
        assert (await world.send_chat(SpeechBinding(session, frame.speech[0]), "bad old ref",
                                      replace(ref, session_id=str(uuid4())))).status == "REJECTED"
        await world.close()
        await asyncio.gather(peer.task, return_exceptions=True)
        assert world.restart_safe
        with pytest.raises(ValueError):
            await world.connect(sid, str(uuid4()))
    asyncio.run(case())


def test_action_does_not_accept_plain_sent_as_playback():
    from types import SimpleNamespace

    async def case():
        from relay_v02.chat import Speech
        sid, session = str(uuid4()), str(uuid4())
        binding = SpeechBinding(session, Speech(1, "hello", None, "route"))
        ref = Ref(sid, session, str(uuid4()), str(uuid4()))

        class Fake:
            chat_playback = ChatPlaybackPolicy(20)

            async def send_chat(self, b, t, r):
                return ChatReceipt(r, b, "SENT")

        cap = SimpleNamespace(perception=SimpleNamespace(self_id=sid, session_id=session),
                              operations={"CHAT"})
        result = await Action(Fake(), cap).communicate(binding, "hello", ref)
        assert (result.reason, result.outcome) == ("CHAT_UNCONFIRMED", "UNKNOWN")
        with pytest.raises(ValueError):
            PresentationReceipt(ref, binding, "SENT", 1, True)
        with pytest.raises(ValueError):
            PresentationReceipt(ref, binding, "UNKNOWN", 0, True)

    asyncio.run(case())


def test_configuration_requires_explicit_scope_and_loopback(tmp_path):
    self_id = str(uuid4())
    data = (f'directory="self"\nworld="aituber_private"\n[aituber_private]\n'
            f'world_id="studio"\nself_id="{self_id}"\nsoul_version="{"a"*64}"\nnonce="{NONCE}"\n')
    path = tmp_path / "relay.toml"
    path.write_text(data)
    configured = config(path, False)[4]
    assert type(configured) is AituberStartup
    assert configured.body().route == "private-renderer:studio"
    assert NONCE not in repr(configured)
    path.write_text(data + 'origin="https://example.org"\n')
    with pytest.raises(ValueError, match="loopback Origin"):
        config(path, False)
    path.write_text(data + 'relationship_scope="fake"\n')
    with pytest.raises(ValueError):
        config(path, False)


class DelayedTerminalRenderer(Renderer):
    def __init__(self, body):
        self.terminal_entered = asyncio.Event()
        self.terminal_release = asyncio.Event()
        super().__init__(body)

    async def send(self, event):
        if event["type"] == "websocket.send":
            payload = json.loads(event["text"])
            if payload["type"] == "chat.done":
                self.terminal_entered.set()
                await self.terminal_release.wait()
        await super().send(event)


def test_silent_transport_retirement_blocks_competing_admission_until_terminal():
    async def case():
        sid, session = str(uuid4()), str(uuid4())
        world = body(sid, "a" * 64)
        connect = asyncio.create_task(world.connect(sid, session))
        await until(lambda: world.identity is not None)
        peer = DelayedTerminalRenderer(world)
        await peer.hello()
        await connect
        await world.observe()
        first = await peer.comment("first")
        frame = await world.observe()
        assert world.decline_chat(SpeechBinding(session, frame.speech[0]))
        await asyncio.wait_for(peer.terminal_entered.wait(), 2)
        assert world._pending is None and world._closing is not None
        second = await peer.comment("second")
        # Its ACK cannot overtake the held terminal and no observation is
        # admitted before the first transport request is settled.
        await asyncio.sleep(0)
        assert world._frames.empty() and world._closing is not None
        peer.terminal_release.set()
        assert (await peer.next("chat.done"))["requestId"] == first
        assert (await world.observe()).speech[0].text == "second"
        assert world._pending.request == second and world._closing is None
        await world.close()
        await asyncio.gather(peer.task, return_exceptions=True)
    asyncio.run(case())


def test_failed_l2_continuity_terminal_does_not_wait_for_renderer(tmp_path):
    class Malformed(Proxy):
        async def reply(self, request):
            return "invalid JSON"

    async def case():
        root = tmp_path / "self"
        sid = create(root, SOUL, [])
        world = body(sid, restore(root).soul.version)
        stop, ready = asyncio.Event(), asyncio.get_running_loop().create_future()
        task = asyncio.create_task(start(root, Malformed(), world, stop, ready.set_result))
        await until(lambda: world.identity is not None)
        peer = DelayedTerminalRenderer(world)
        await peer.hello()
        session = await asyncio.wait_for(ready, 2)
        try:
            await peer.comment("question")
            await asyncio.wait_for(peer.terminal_entered.wait(), 2)
            await until(lambda: len(ends(session)) == 1)
            terminal = ends(session)[0]["payload"]
            assert terminal["reason"] == "NO_CHAT_REPLY"
            assert not terminal["chat_delivery_started"]
            assert not session.execution.runs
            assert world._closing is not None
            assert not any(row["type"] == "chat.delta" for row in peer.history)
        finally:
            peer.terminal_release.set()
            await shutdown(stop, task)
    asyncio.run(case())
