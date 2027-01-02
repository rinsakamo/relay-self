"""Closed phone HTTP entrance and real local TTS wire with synthetic PCM only."""
import asyncio
import socket
from ipaddress import IPv4Interface
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from relay_v02.chat import SpeechBinding
from relay_v02.console import app_for
from relay_v02.console_auth import ConsoleSessions
from relay_v02.console_login import COOKIE, ConsoleLogin, PasswordVerifier, set_password
from relay_v02.console_settings import LanEndpoint, session_store
from relay_v02.disclosure import SharedContext
from relay_v02.plugins import Ref
from relay_v02.storage import create, restore
from relay_v02.studio_audio import EVENT_TTL, AudioUnavailable, PhoneAudioBridge, PhoneAudioConfig
from relay_v02.studio_body import StudioWorld
from relay_v02.studio_runner import StudioStartup, studio_session, validate_studio_lan
from test_v02_e0_broadcast import SOUL, Proxy
from test_v02_e2_studio_session import inprocess_control  # noqa: F401
from test_v02_e6_phone_boundary import call, token

CAP = "/api/studio/audio-capability"
STATUS = "/api/studio/audio/status"
PCM = "/api/studio/audio/pcm"
TEST_AUDIO = b"\x00\x00\x20\x09\x03\xff" * 20
UP, API, MOUNT = "u" * 40, "a" * 40, "m" * 40
ORIGIN = "http://localhost:18781"


def uid():
    return str(uuid4())


def lan_for(tmp_path):
    return LanEndpoint(IPv4Interface("192.168.50.10/24"), *(tmp_path / n for n in ("cert", "key", "ca")))


def phone_app(tmp_path, body, audio):
    store = ConsoleSessions(tmp_path / "phone-sessions")
    auth = ConsoleLogin(store, PasswordVerifier(b"T" * 32, b"X" * 32))
    app = app_for(tmp_path / "self", tmp_path / "config.toml", 8876, auth=auth,
                  lan=lan_for(tmp_path), studio_world=body, studio_stop=lambda: None,
                  studio_phone=True, local_start_only=True, studio_phone_audio=audio)
    return app, store, f"{COOKIE}={store.issue()}"


async def reply(body, handle, text):
    body.submit_comment(handle, "test comment")
    binding = SpeechBinding(body.identity[1], (await body.observe()).speech[0])
    ref = Ref(*body.identity, uid(), uid())
    assert (await body.send_chat(binding, text, ref)).status == "SENT"


async def ready_body():
    sid, session = uid(), uid()
    body = StudioWorld("world", SharedContext(sid, "0" * 64))
    await body.connect(sid, session)
    await body.observe()
    a, b = body.admit_viewer("same name"), body.admit_viewer("same name")
    return body, session, a, b


def test_phone_audio_real_bridge_one_pcm_pc_and_phone(tmp_path, monkeypatch):
    # Real aiohttp handlers for the production-local bridge and Console's
    # fixed client; synthetic engine, no model initialization/audio device.
    from aiohttp import ClientSession, web
    from aiohttp.test_utils import TestServer

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "adapters/chibi_tts"))
    from local_bridge import BridgeSettings, make_app

    async def scenario():
        calls = []
        upstream = web.Application()
        profile = SimpleNamespace(profile_id="relm-ja-111000", voice="relay", aliases=("tts-1",),
                                  language="ja", sample_rate=24000, workers=1, threads=2,
                                  queue_size=0, capacity=1)

        async def health(request):
            assert request.headers["Authorization"] == "Bearer " + UP
            return web.json_response(dict(status="ok", voice="relay", precision="fp32", sample_rate=24000,
                                          languages=["ja"], default_language="ja", workers=1, threads=2,
                                          queue_size=0, capacity=1, in_flight=0))

        async def synthesize(request):
            assert request.headers["Authorization"] == "Bearer " + UP
            calls.append(await request.json())
            await asyncio.sleep(.02)
            return web.Response(body=TEST_AUDIO, content_type="application/octet-stream",
                                headers={"X-Sample-Rate": "24000"})

        upstream.router.add_get("/health", health)
        upstream.router.add_post("/synthesize", synthesize)
        async with TestServer(upstream, host="127.0.0.1") as engine:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            cfg = BridgeSettings(engine.port, port, UP, API, MOUNT, ORIGIN)
            async with TestServer(make_app(cfg, profile), host="127.0.0.1", port=port,
                                  handler_cancellation=True) as bridge, ClientSession() as pc:
                body, session, a, b = await ready_body()
                app, auth, cookie = phone_app(tmp_path, body, PhoneAudioBridge(port, API))
                try:
                    async def post(path, fields, **kwargs):
                        return await call(app, path, cookie=cookie, form=fields, **kwargs)

                    def viewer(handle):
                        return dict(session_id=session, handle=handle)

                    async def pc_fetch(event):
                        async with pc.post(bridge.make_url("/relay-tts/synthesize"), json=event,
                                           headers={"Authorization": "Bearer " + MOUNT,
                                                    "Host": ORIGIN.removeprefix("http://"), "Origin": ORIGIN,
                                                    "Sec-Fetch-Site": "same-origin"}) as response:
                            return response.status, await response.read()

                    assert (await call(app, CAP))[0] == 401
                    assert (await call(app, CAP, cookie=cookie))[2] == {"available": True}
                    await reply(body, a, "answer A")
                    epoch = body.speech_events()["epoch"]
                    a_ref = dict(viewer(a), epoch=epoch, sequence=1)
                    assert (await post(STATUS, viewer(a)))[2] == dict(active=True, epoch=epoch, sequence=1)
                    assert (await post(STATUS, viewer(b)))[2] == dict(active=True, epoch=epoch, sequence=None)
                    for fields in (dict(a_ref, handle=b), dict(a_ref, epoch="f" * 32),
                                   dict(a_ref, sequence=2), dict(a_ref, session_id=uid())):
                        assert (await post(PCM, fields))[0] == 409
                    for fields in (dict(a_ref, text="unapproved"), dict(a_ref, sequence=True),
                                   dict(a_ref, sequence="1")):
                        assert (await post(PCM, fields))[0] == 400
                    assert (await call(app, PCM, form=a_ref))[0] == 401
                    assert (await post(PCM, a_ref, client="10.0.0.9"))[0] == 403
                    assert (await post(PCM, a_ref, origin=False))[0] == 403
                    assert (await call(app, "/relay-tts/phone-synthesize", cookie=cookie, form=a_ref))[0] == 404
                    assert calls == []
                    event_a = dict(epoch=epoch, sequence=1, text="answer A", language="ja")
                    phone_result, pc_result = await asyncio.gather(post(PCM, a_ref), pc_fetch(event_a))
                    assert phone_result[0] == 200 and phone_result[2] == TEST_AUDIO
                    assert phone_result[1][b"x-relay-epoch"] == epoch.encode()
                    assert phone_result[1][b"x-relay-sequence"] == b"1"
                    assert phone_result[1][b"cache-control"] == b"no-store"
                    assert pc_result == (200, TEST_AUDIO) and len(calls) == 1
                    assert calls[0]["text"] == "answer A"
                    assert (await post(PCM, a_ref))[2] == TEST_AUDIO and len(calls) == 1
                    await reply(body, b, "answer B")
                    b_ref = dict(viewer(b), epoch=epoch, sequence=2)
                    assert (await post(PCM, dict(b_ref, sequence=1)))[0] == 409
                    assert (await post(PCM, b_ref))[2] == TEST_AUDIO
                    assert (await pc_fetch(dict(epoch=epoch, sequence=2, text="answer B", language="ja"))) == (200, TEST_AUDIO)
                    assert len(calls) == 2
                    assert (await post(STATUS, viewer(a)))[2]["sequence"] == 1
                    # Phone sees a later reply while PC is still playing an
                    # older one. A faster phone must not strand the PC cursor.
                    await reply(body, a, "answer C")
                    await reply(body, b, "answer D")
                    later = dict(viewer(b), epoch=epoch, sequence=4)
                    assert (await post(PCM, later))[2] == TEST_AUDIO
                    assert (await pc_fetch(dict(epoch=epoch, sequence=3, text="answer C", language="ja"))) == (200, TEST_AUDIO)
                    assert (await pc_fetch(dict(epoch=epoch, sequence=4, text="answer D", language="ja"))) == (200, TEST_AUDIO)
                    assert [x["text"] for x in calls] == ["answer A", "answer B", "answer D", "answer C"]
                    body.revoke_viewer(b)
                    assert (await post(PCM, b_ref))[0] == 409
                    auth.revoke(cookie.split("=", 1)[1])
                    assert (await post(PCM, a_ref))[0] == 401
                    assert len(calls) == 4
                finally:
                    await body.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("loss", ["logout", "revoke", "stop", "newer", "epoch"])
def test_pcm_final_issue_checks_auth_body_scope_and_latest(tmp_path, monkeypatch, loss):
    async def scenario():
        body, session, a, _ = await ready_body()
        audio = PhoneAudioBridge(18782, API)
        started, release = asyncio.Event(), asyncio.Event()
        sent = []

        async def synth(self, event):
            sent.append(event)
            started.set()
            await release.wait()
            return TEST_AUDIO

        monkeypatch.setattr(PhoneAudioBridge, "synthesize", synth)
        app, auth, cookie = phone_app(tmp_path, body, audio)
        try:
            await reply(body, a, "speaker response")
            fields = dict(session_id=session, handle=a, epoch=body.speech_events()["epoch"], sequence=1)
            pending = asyncio.create_task(call(app, PCM, cookie=cookie, form=fields))
            await asyncio.wait_for(started.wait(), 1)
            if loss == "logout":
                auth.revoke(cookie.split("=", 1)[1])
            elif loss == "revoke":
                body.revoke_viewer(a)
            elif loss == "stop":
                body.stop_studio(session)
            elif loss == "newer":
                await reply(body, a, "newer response")
            else:
                sid = body.identity[0]
                await body.close()
                await body.connect(sid, uid())
                await body.observe()
            release.set()
            code, _, result = await pending
            assert code == (401 if loss == "logout" else 409)
            assert result != TEST_AUDIO and len(sent) == 1
        finally:
            release.set()
            await body.close()
    asyncio.run(scenario())


def test_optional_audio_latest_expiry_and_unavailable_without_arm(tmp_path, monkeypatch):
    async def scenario():
        body, session, a, b = await ready_body()
        from relay_v02 import studio_body
        clock = [100.0]
        monkeypatch.setattr(studio_body, "monotonic", lambda: clock[0])
        try:
            await reply(body, a, "valid audio")
            assert body.phone_audio(session, a)[2].text == "valid audio"
            assert body.phone_audio(session, b)[2] is None
            clock[0] += EVENT_TTL
            assert body.phone_audio(session, a)[2] is None
            await reply(body, a, "a" * 401)
            assert body.phone_audio(session, a)[2] is None
            app, _, cookie = phone_app(tmp_path, body, None)
            assert (await call(app, CAP, cookie=cookie))[2] == {"available": False}
            assert (await call(app, STATUS, cookie=cookie, form=dict(session_id=session, handle=a)))[0] == 404
            assert (await call(app, PCM, cookie=cookie, form=dict(session_id=session, handle=a,
                        epoch=body.speech_events()["epoch"], sequence=2)))[0] == 404
        finally:
            await body.close()
    asyncio.run(scenario())


def test_bridge_private_transport_failures_are_bounded_and_redacted(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    from relay_v02.studio_audio import PhoneAudioEvent

    async def scenario():
        mode = ["bad-sequence"]
        route_hits = []
        server = web.Application()
        epoch = "e" * 32
        event = PhoneAudioEvent(uid(), epoch, 1, "viewer", "safe text")

        async def serve(req):
            route_hits.append(req.path)
            assert req.headers["Authorization"] == "Bearer " + API
            if mode[0] == "timeout":
                await asyncio.sleep(.3)
            if mode[0] == "redirect":
                raise web.HTTPTemporaryRedirect("/elsewhere")
            if mode[0] == "unavailable":
                return web.Response(text="secret diagnostics", status=503)
            obj = await req.json()
            assert obj == event.wire()
            return web.Response(body=(b"x" if mode[0] == "odd" else TEST_AUDIO),
                                content_type="application/octet-stream", headers={
                                    "X-Sample-Rate": "24000", "X-Relay-Epoch": epoch,
                                    "X-Relay-Sequence": "2" if mode[0] == "bad-sequence" else "1",
                                    "X-Relay-Voice-Profile": "relm-ja-111000"})

        server.router.add_post("/relay-tts/phone-synthesize", serve)
        async with TestServer(server, host="127.0.0.1") as local:
            audio = PhoneAudioBridge(local.port, API, timeout=.1)
            for failure, expected in (("bad-sequence", 502), ("redirect", 502), ("odd", 502),
                                      ("unavailable", 503), ("timeout", 504)):
                mode[0] = failure
                with pytest.raises(AudioUnavailable) as error:
                    await audio.synthesize(event)
                assert error.value.status == expected
                assert "secret" not in str(error.value)
                assert audio._waiters == 0
            assert route_hits == ["/relay-tts/phone-synthesize"] * 5
    asyncio.run(scenario())


def test_phone_audio_config_and_studio_runtime_retirement(tmp_path, monkeypatch, inprocess_control):  # noqa: F811
    async def scenario():
        root = tmp_path / "self"
        sid = create(root, SOUL, [])
        lan = lan_for(tmp_path)
        config = tmp_path / "studio.toml"
        config.write_text("fixture")
        for local in (True, False):
            set_password(session_store(root, config, local_http=local), "test-only-strong-password")
        token_file = tmp_path / "bridge.token"
        token_file.write_text(API)
        token_file.chmod(0o600)
        audio = PhoneAudioConfig(18782, token_file.name)
        startup = StudioStartup("test", sid, restore(root).soul.version, phone_audio=audio)
        assert audio.load(config, root).port == 18782
        token_file.chmod(0o644)
        with pytest.raises(ValueError):
            audio.load(config, root)
        token_file.chmod(0o600)
        with pytest.raises(ValueError):
            validate_studio_lan(8765, startup, None, None)
        with pytest.raises(ValueError):
            validate_studio_lan(8765, startup, lan, 18782)
        monkeypatch.setattr(LanEndpoint, "tls", lambda self: dict(ssl_certfile=str(self.cert), ssl_keyfile=str(self.key)))
        active = asyncio.Event()
        retired = []

        async def synth(self, event):
            assert event.text
            return TEST_AUDIO

        async def retire(self, epoch):
            retired.append(epoch)

        monkeypatch.setattr(PhoneAudioBridge, "synthesize", synth)
        monkeypatch.setattr(PhoneAudioBridge, "retire", retire)

        async def local(app, port, stop):
            active.set()
            await stop.wait()

        async def phone(app, port, stop, endpoint, tls):
            await active.wait()
            code, headers, _ = await call(app, "/api/auth/login", form={"password": "test-only-strong-password"})
            assert code == 200
            cookie = token(headers)
            assert (await call(app, CAP, cookie=cookie))[2] == {"available": True}
            session = (await call(app, "/api/studio/status", cookie=cookie))[2]["session_id"]
            f = dict(session_id=session, display_name="viewer")
            handle = (await call(app, "/api/studio/viewer/admit", cookie=cookie, form=f))[2]["handle"]
            fields = dict(session_id=session, handle=handle)
            assert (await call(app, "/api/studio/comment", cookie=cookie, form=dict(fields, text="hi")))[0] == 200
            async with asyncio.timeout(4):
                while True:
                    data = (await call(app, STATUS, cookie=cookie, form=fields))[2]
                    if data["sequence"]:
                        break
                    await asyncio.sleep(.01)
            datum = dict(fields, epoch=data["epoch"], sequence=data["sequence"])
            assert (await call(app, PCM, cookie=cookie, form=datum))[2] == TEST_AUDIO
            stop.set()
            return data["epoch"]

        expected = []

        async def serve_phone(*args):
            expected.append(await phone(*args))

        await studio_session(root, config, 8765, startup, Proxy(), serve=local, lan=lan, lan_port=8876,
                             serve_lan_listener=serve_phone, signals=False)
        assert retired == expected and len(retired) == 1 and restore(root).self_id == sid
    asyncio.run(scenario())
