"""SEND-only bounded private speech projection, real Runtime CPU and ASGI auth."""
import asyncio
import json
from uuid import uuid4

from relay_v02.chat import SpeechBinding
from relay_v02.console import app_for
from relay_v02.console_auth import ConsoleSessions
from relay_v02.console_login import COOKIE, ConsoleLogin, PasswordVerifier
from relay_v02.disclosure import SharedContext
from relay_v02.plugins import Ref
from relay_v02.storage import create, restore
from relay_v02.studio_body import StudioWorld
from test_v02_a2 import until
from test_v02_e0_broadcast import close, running
from test_v02_e2_autonomous import Initiating
from test_v02_e3_presentation import read

PATH = "/api/studio/speech-events"


def uid():
    return str(uuid4())


def test_runtime_send_only_and_auth(tmp_path):
    async def case():
        root = tmp_path / "self"
        sid = create(root, "話すのが好き", ["PRIVATE-MARKER"])
        body = StudioWorld("private", SharedContext(sid, restore(root).soul.version))
        auth = ConsoleLogin(ConsoleSessions(tmp_path / "auth"), PasswordVerifier(b"T"*32, b"X"*32))
        app = app_for(root, tmp_path / "config", 8765, auth=auth,
                      studio_world=body, studio_stop=lambda: None)
        token = auth.sessions.issue()
        cookie = f"{COOKIE}={token}"
        backend = Initiating()
        sample = "私はリルム。できないこともあるけど、もう一回やってみるね！"
        backend.result["speech"] = sample
        stop, task, runtime = await running(root, body, backend)
        try:
            async def snapshot():
                code, headers, body_bytes = await read(app, PATH, cookie=cookie)
                assert code == 200 and headers[b"cache-control"] == b"no-store"
                return json.loads(body_bytes)

            assert (await read(app, PATH))[0] == 401
            assert (await read(app, PATH+"/", cookie=cookie))[0] == 400
            initial = await snapshot()
            assert initial["active"] and initial["head"] == 0 and not initial["events"]
            assert initial["epoch"] not in (sid, runtime.session_id)
            assert (await read(app, "/assets/speech_feed.mjs", cookie=cookie))[0] == 200
            handle = body.admit_viewer("viewer")
            body.submit_comment(handle, "COMMENT-MARKER")
            await until(lambda: len(body.sent) == 1)
            body.open_floor()
            await until(lambda: len(body.sent) == 2)
            backend.defer = True
            body.submit_comment(handle, "DEFER-MARKER")
            await until(lambda: body.studio_status()["comments"][-1]["status"] == "DECLINED")
            snap = await snapshot()
            assert snap["head"] == 2 and len(snap["events"]) == 2
            assert all(event["text"] == sample for event in snap["events"])
            assert snap["events"] == [
                dict(sequence=i+1,text=out.text,expression=out.expression)
                for i,out in enumerate(body.sent)
            ]
            for secret in (sid, runtime.session_id, handle, body.sent[0].ref.request_id, "COMMENT-MARKER",
                           "DEFER-MARKER", "PRIVATE-MARKER"):
                assert secret not in json.dumps(snap)
            auth.sessions.revoke(token)
            assert (await read(app, PATH, cookie=cookie))[0] == 401
            assert body.stop_studio(runtime.session_id)
            assert body.speech_events() == dict(active=False, epoch=None, head=0, events=[])
        finally:
            await close(stop, task)
    asyncio.run(case())


def test_bounded_gap_duplicate_stop_reconnect():
    async def case():
        sid, session = uid(), uid()
        body = StudioWorld("private", SharedContext(sid, "0"*64))
        await body.connect(sid, session)
        await body.observe()
        handle = body.admit_viewer("viewer")
        epoch = body.speech_events()["epoch"]
        for i in range(40):
            body.submit_comment(handle, "request")
            binding = SpeechBinding(session, (await body.observe()).speech[0])
            ref = Ref(sid, session, uid(), uid())
            assert (await body.send_chat(binding, "answer", ref, expression="happy")).status == "SENT"
            assert (await body.send_chat(binding, "duplicate", ref)).status == "REJECTED"
        data = body.speech_events()
        assert data["head"] == 40 and [x["sequence"] for x in data["events"]] == list(range(9, 41))
        assert all(x["text"] == "answer" and x["expression"] == "happy" for x in data["events"])
        data["events"].clear()
        assert len(body.speech_events()["events"]) == 32
        await body.close()
        await body.connect(sid, uid())
        assert body.speech_events()["epoch"] != epoch
        assert body.speech_events()["head"] == 0 and body.speech_events()["events"] == []
        await body.close()
    asyncio.run(case())
