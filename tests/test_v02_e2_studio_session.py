"""The actual Studio composition with in-process ASGI and CPU proxy cognition."""
import asyncio
import errno
import json
from contextlib import asynccontextmanager
from http.cookies import SimpleCookie
from uuid import uuid4

import pytest

from relay_v02.chat import SpeakingOpportunity
from relay_v02.cli import config
from relay_v02.console_login import HTTP_COOKIE, set_password
from relay_v02.console_settings import session_store
from relay_v02.storage import create, exclusive, restore
from relay_v02.studio_presentation import StudioPresentation
from relay_v02.studio_runner import StudioStartup, studio_session
from test_v02_console_login import http
from test_v02_e0_broadcast import PRIVATE, SOUL, Proxy, first_world


def test_studio_config_has_separate_loopback_path(tmp_path):
    sid = str(uuid4())
    path = tmp_path / "studio.toml"
    text = f'''directory = "self"
world = "studio_private"
backend = "mock"
[studio_private]
world_id = "test"
self_id = "{sid}"
soul_version = "{'0' * 64}"
relationships = true
'''
    path.write_text(text)
    args = config(path, False)
    assert type(args[4]) is StudioStartup
    assert args[4].grant().relationship_scope == "private-studio:test"
    assert args[4].grant().self_id == sid
    path.write_text(text + "[console]\naccess = \"local\"\n")
    with pytest.raises(ValueError, match="loopback configuration"):
        config(path, False)


async def api(app, path, *, cookie=None, form=None, origin=True):
    async def local(scope, receive, send):
        await app(dict(scope, client=("127.0.0.1", 42000)), receive, send)

    capture = []
    status, headers = await http(local, path, capture=capture, host="127.0.0.1:8765",
                                 scheme="http", cookie=cookie, form=form, origin=origin)
    body = json.loads(b"".join(capture))
    return status, headers, body


class StudioProxy(Proxy):
    async def reply(self, request):
        if isinstance(request.binding.speech, SpeakingOpportunity):
            self.replies.append(request)
            return json.dumps(dict(result={
                "purpose": "SOCIAL", "basis": "NONE", "language": "ja", "refs": [],
                "speech": "今日はどんなことを話そうかな。", "expression": "happy",
            }, understanding_delta=None))
        result = json.loads(await super().reply(request))
        result["result"]["expression"] = "happy"
        return json.dumps(result)


@pytest.fixture
def inprocess_control(monkeypatch):
    # This cloud sandbox denies socket creation even for AF_UNIX. Exercise
    # the composed Runtime/Console directly; actual endpoint binding remains
    # production code and is not weakened for this CPU fixture.
    @asynccontextmanager
    async def window(*args):
        yield

    from relay_v02 import studio_runner

    monkeypatch.setattr(studio_runner, "endpoint", window)
    monkeypatch.setattr(studio_runner, "runtime_window", window)


def test_actual_single_runtime_authenticated_studio_all_lanes(tmp_path, inprocess_control):
    async def scenario():
        root = tmp_path / "self"
        sid = create(root, SOUL, [PRIVATE])
        ref = await first_world(root)
        before = restore(root)
        cfg = tmp_path / "studio.toml"
        cfg.write_text("studio test scope")
        set_password(session_store(root, cfg, local_http=True), "studio-fixture-password")
        world = StudioStartup("test", sid, before.soul.version, (ref,), True, StudioPresentation("fixture stage"))
        backend = StudioProxy()
        sessions = []
        counts = {}

        async def served(app, port, stop):
            assert port == 8765
            path = "/api/studio/"
            assert (await api(app, path + "status"))[0] == 401
            status, headers, _ = await api(app, "/api/auth/login", form={
                "password": "studio-fixture-password",
            })
            assert status == 200
            cookies = SimpleCookie()
            cookies.load(headers[b"set-cookie"].decode())
            cookie = f"{HTTP_COOKIE}={cookies[HTTP_COOKIE].value}"

            async def post(part, **form):
                code, _, data = await api(app, path + part, cookie=cookie, form=form)
                assert code == 200, data
                return data

            async def current():
                code, _, data = await api(app, path + "status", cookie=cookie)
                assert code == 200
                assert PRIVATE not in json.dumps(data)
                return data

            async def until(predicate):
                async with asyncio.timeout(4):
                    while True:
                        value = await current()
                        if predicate(value):
                            return value
                        await asyncio.sleep(.005)

            state = await current()
            session_id = state["session_id"]
            assert session_id == sessions[0].session_id
            a = (await post("viewer/admit", session_id=session_id, display_name="同名"))["handle"]
            b = (await post("viewer/admit", session_id=session_id, display_name="同名"))["handle"]
            assert a != b
            for i in range(12):
                await post("comment", session_id=session_id, handle=a if i % 2 == 0 else b,
                           text=f"前の世界のことを教えて？ {i}")
            state = await until(lambda row: len(row["outputs"]) == 12)
            assert all(out["expression"] == "happy" and "exp:" not in out["text"]
                       and PRIVATE not in out["text"] for out in state["outputs"])
            assert len({out["response_to"] for out in state["outputs"]}) == 12
            request_id = state["outputs"][0]["request_id"]
            code, _, _ = await api(app, path + "comment", cookie=cookie, form={
                "session_id": session_id, "handle": b, "text": "偽の反応",
                "response_to": request_id, "reaction": "POSITIVE",
            })
            assert code == 409
            await post("comment", session_id=session_id, handle=a, text="助かったよ",
                       response_to=request_id, reaction="POSITIVE")
            await until(lambda row: len(row["outputs"]) == 13)
            counts["viewer_replies"] = 13
            await post("floor/open", session_id=session_id)
            state = await until(lambda row: len(row["outputs"]) == 14)
            assert state["outputs"][-1]["response_to"] is None
            assert state["outputs"][-1]["text"] == "今日はどんなことを話そうかな。"
            assert state["outputs"][-1]["expression"] == "happy"
            stage_code, _, stage = await api(app, path + "presentation", cookie=cookie)
            assert stage_code == 200 and stage["active"] and stage["name"] == "fixture stage"
            assert stage["latest"] == dict(text=state["outputs"][-1]["text"], expression="happy")
            assert len(stage["comments"]) == 8 and PRIVATE not in json.dumps(stage)
            assert session_id not in json.dumps(stage) and a not in json.dumps(stage)
            counts["autonomous_sent"] = 1
            backend.defer = True
            await post("floor/open", session_id=session_id)
            await until(lambda row: not row.get("floor_open", row.get("floor", False)))
            # The explicit floor may be declined; no periodic repeated output.
            await asyncio.sleep(.05)
            state = await current()
            assert len(state["outputs"]) == 14
            assert sum(isinstance(r.binding.speech, SpeakingOpportunity) for r in backend.replies) == 1
            counts["autonomous_deferred"] = 1
            assert (await post("stop", session_id=session_id))["status"] == "STOPPING"
            assert stop.is_set()
            code, _, stage = await api(app, path + "presentation", cookie=cookie)
            assert code == 200 and stage == dict(active=False, name=None, portrait_version=None,
                                                 comments=[], latest=None)

        await studio_session(root, cfg, 8765, world, backend, serve=served,
                             on_active=sessions.append, signals=False)
        assert counts == dict(viewer_replies=13, autonomous_sent=1, autonomous_deferred=1)
        assert len(sessions) == 1 and not backend.connected
        assert any(r.shared_relationship is not None for r in backend.replies
                   if not isinstance(r.binding.speech, SpeakingOpportunity))
        assert not (root / "launcher.sock").exists() and not (root / "runtime.sock").exists()
        with exclusive(root):
            after = restore(root)
            assert after.self_id == sid
            assert before.soul.version == after.soul.version
            assert before.long_goals.export() == after.long_goals.export()

    asyncio.run(scenario())


def test_studio_serve_failure_joins_runtime_and_releases_individual(tmp_path, inprocess_control):
    async def scenario():
        root = tmp_path / "self"
        sid = create(root, SOUL, [])
        cfg = tmp_path / "studio.toml"
        cfg.write_text("fixture")
        set_password(session_store(root, cfg, local_http=True), "studio-fixture-password")
        world = StudioStartup("test", sid, restore(root).soul.version)
        backend = StudioProxy()
        activated = []

        async def failed_binding(app, port, stop):
            assert not stop.is_set()
            raise OSError(errno.EADDRINUSE, "synthetic occupied loopback port")

        with pytest.raises(OSError) as info:
            await studio_session(root, cfg, 8765, world, backend, serve=failed_binding,
                                 on_active=activated.append, signals=False)
        assert info.value.errno == errno.EADDRINUSE
        assert len(activated) == 1 and not backend.connected
        with exclusive(root):
            assert restore(root).self_id == sid

    asyncio.run(scenario())
