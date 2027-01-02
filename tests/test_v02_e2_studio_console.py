"""End-to-end ASGI Studio routes with actual Body, no listener or model."""
import asyncio
import json
from uuid import uuid4

import pytest

from relay_v02.chat import SpeechBinding
from relay_v02.console import app_for
from relay_v02.console_auth import ConsoleSessions
from relay_v02.console_login import COOKIE, ConsoleLogin, PasswordVerifier
from relay_v02.disclosure import SharedContext
from relay_v02.plugins import Ref
from relay_v02.studio_body import StudioWorld
from test_v02_console_login import http


def uid():
    return str(uuid4())


async def response(app, path, **kwargs):
    data = []
    code, headers = await http(app, path, capture=data, **kwargs)
    return code, headers, json.loads(b"".join(data))


def test_real_studio_http_owner_boundary_and_stop(tmp_path):
    async def case():
        sid, session = uid(), uid()
        body = StudioWorld("studio", SharedContext(sid, "0" * 64))
        await body.connect(sid, session)
        await body.observe()
        stop = asyncio.Event()
        store = ConsoleSessions(tmp_path / "auth")
        auth = ConsoleLogin(store, PasswordVerifier(b"T" * 32, b"X" * 32))
        app = app_for(tmp_path / "self", tmp_path / "config", 8765, auth=auth,
                      studio_world=body, studio_stop=stop.set)
        cookie = f"{COOKIE}={store.issue()}"
        path = "/api/studio/"
        assert (await response(app, path + "status"))[0] == 401
        admit = {"session_id": session, "display_name": "<same>"}
        assert (await response(app, path + "viewer/admit", form=admit))[0] == 401
        assert (await response(app, path + "viewer/admit", form=admit, cookie=cookie, origin=False))[0] == 403
        assert (await response(app, path + "viewer/admit", raw=b'{"a":1,"a":2}', cookie=cookie))[0] == 400
        assert (await response(app, path + "comment", raw=b"x" * 4097, cookie=cookie))[0] == 413
        assert (await response(app, path + "viewer/admit", form={**admit, "actor": "fake"}, cookie=cookie))[0] == 400
        assert (await response(app, path + "viewer/admit", form={**admit, "session_id": uid()}, cookie=cookie))[0] == 409
        a = (await response(app, path + "viewer/admit", form=admit, cookie=cookie))[2]["handle"]
        b = (await response(app, path + "viewer/admit", form=admit, cookie=cookie))[2]["handle"]
        assert a != b
        comment = {"session_id": session, "handle": a, "text": "<script>alert(1)</script>"}
        assert (await response(app, path + "comment", form={**comment, "handle": "fake"}, cookie=cookie))[0] == 409
        assert (await response(app, path + "comment", form=comment, cookie=cookie))[2]["status"] == "ACCEPTED"
        binding = SpeechBinding(session, (await body.observe()).speech[0])
        ref = Ref(sid, session, uid(), uid())
        assert (await body.send_chat(binding, "caption", ref, expression="happy")).status == "SENT"
        state = (await response(app, path + "status", cookie=cookie))[2]
        assert state["comments"][0]["text"] == comment["text"]
        assert state["outputs"][0]["expression"] == "happy"
        assert state["outputs"][0]["response_to"] == state["comments"][0]["speech_sequence"]
        assert binding.speech.speaker not in json.dumps(state)
        assert (await response(app, path + "comment", form={**comment, "handle": b,
                    "response_to": ref.request_id, "reaction": "POSITIVE"}, cookie=cookie))[0] == 409
        assert (await response(app, path + "comment", form={**comment,
                    "response_to": ref.request_id, "reaction": "POSITIVE"}, cookie=cookie))[0] == 200
        assert (await response(app, path + "stop", form={"session_id": uid()}, cookie=cookie))[0] == 409
        assert not stop.is_set()
        assert (await response(app, path + "stop", form={"session_id": session}, cookie=cookie))[2] == {
            "status": "STOPPING"
        }
        assert stop.is_set() and body.connected and not body.accepting
        assert (await response(app, path + "comment", form=comment, cookie=cookie))[0] == 409
        await body.close()
        state = (await response(app, path + "status", cookie=cookie))[2]
        assert state == dict(connected=False, session_id=None, accepting=False,
                             viewers=[], comments=[], outputs=[], floor_open=False)
        store.revoke(cookie.split("=", 1)[1])
        code, headers, _ = await response(app, path + "status", cookie=cookie)
        assert code == 401 and b"set-cookie" not in headers

    asyncio.run(case())


def test_unconfigured_console_does_not_mount_studio(tmp_path):
    async def case():
        sid = uid()
        body = StudioWorld("studio", SharedContext(sid, "0" * 64))
        with pytest.raises(ValueError):
            app_for(tmp_path, tmp_path / "config", 8765, studio_world=body,
                    studio_stop=lambda: None)
        app = app_for(tmp_path, tmp_path / "config", 8765)
        assert (await http(app, "/studio", scheme="http"))[0] == 404
        assert (await http(app, "/assets/studio.js", scheme="http"))[0] == 404

    asyncio.run(case())


def test_revocation_at_final_issue_blocks_mutations_without_cookie(tmp_path, monkeypatch):
    async def case():
        sid, session = uid(), uid()
        body = StudioWorld("studio", SharedContext(sid, "0" * 64))
        await body.connect(sid, session)
        store = ConsoleSessions(tmp_path / "auth")
        auth = ConsoleLogin(store, PasswordVerifier(b"T" * 32, b"X" * 32))
        stop = asyncio.Event()
        app = app_for(tmp_path, tmp_path / "config", 8765, auth=auth,
                      studio_world=body, studio_stop=stop.set)
        token = store.issue()
        cookie = f"{COOKIE}={token}"
        original = store.while_current

        def revoked(value, issue):
            store.revoke(value)
            return original(value, issue)

        monkeypatch.setattr(store, "while_current", revoked)
        code, headers, result = await response(app, "/api/studio/stop",
                                               form={"session_id": session}, cookie=cookie)
        assert code == 401 and result == {"status": "LOGIN_REQUIRED"}
        assert b"set-cookie" not in headers and not stop.is_set() and body.accepting
        await body.close()

    asyncio.run(case())


def test_open_floor_is_an_observation_not_a_direct_reply(tmp_path):
    async def case():
        sid, session = uid(), uid()
        body = StudioWorld("studio", SharedContext(sid, "0" * 64))
        await body.connect(sid, session)
        await body.observe()
        store = ConsoleSessions(tmp_path / "auth")
        auth = ConsoleLogin(store, PasswordVerifier(b"T" * 32, b"X" * 32))
        app = app_for(tmp_path, tmp_path / "config", 8765, auth=auth,
                      studio_world=body, studio_stop=lambda: None)
        cookie = f"{COOKIE}={store.issue()}"
        path = "/api/studio/"
        assert (await response(app, path + "floor/open", form={"session_id": session}, cookie=cookie))[0] == 409
        body.admit_viewer("viewer", session_id=session)
        assert (await response(app, path + "floor/open",
                               form={"session_id": session, "text": "forced"}, cookie=cookie))[0] == 400
        assert (await response(app, path + "floor/open", form={"session_id": uid()}, cookie=cookie))[0] == 409
        code, _, receipt = await response(app, path + "floor/open", form={"session_id": session}, cookie=cookie)
        assert code == 200 and receipt["status"] == "ACCEPTED"
        assert not body.sent
        state = (await response(app, path + "status", cookie=cookie))[2]
        assert state["floor_open"] is True
        event = (await body.observe()).speaking_opportunity
        assert event.sequence == receipt["sequence"]
        assert body.decline_chat(SpeechBinding(session, event))
        assert (await response(app, path + "status", cookie=cookie))[2]["floor_open"] is False
        await body.close()

    asyncio.run(case())
