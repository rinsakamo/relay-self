"""Exercise TOML -> real Studio CLI -> authorized TALK using local CPU recall."""
import asyncio
import json
import os
from functools import partial
from http.cookies import SimpleCookie
from pathlib import Path

import pytest

from relay_v02 import cli
from relay_v02.console_login import HTTP_COOKIE, set_password
from relay_v02.console_settings import session_store
from relay_v02.llama_think import reply_payload
from relay_v02.storage import create, exclusive, restore
from relay_v02.studio_runner import studio_session
from test_v02_e0_broadcast import PRIVATE, first_world
from test_v02_e2_studio_session import api, inprocess_control  # noqa: F401
from test_v02_e9_automatic_talk import TalkProxy
from test_v02_e9_recall_runtime import say

LOCAL_MODEL = os.environ.get("RELAY_E13_TEST_MODEL")
SOUL = "わたしはリルム。"
PASSWORD = "studio-test-fixture-password"


def studio_config(path, root, sid, soul_version, *, origin=None, automatic=True, model=""):
    model_line = f"semantic_recall_model_dir = {model}\n" if model else ""
    path.write_text(
        f'directory = {json.dumps(os.path.relpath(root, path.parent))}\n'
        'world = "studio_private"\nbackend = "mock"\nbackup_daily = false\n'
        '[studio_private]\nworld_id = "test"\n'
        f'self_id = "{sid}"\nsoul_version = "{soul_version}"\n'
        f'automatic_talk = {str(automatic).lower()}\ntalk_max_segments = 1\n'
        f'experience_refs = {json.dumps([origin] if origin else [])}\n'
        + model_line,
        encoding="utf-8",
    )


@pytest.mark.parametrize("model,automatic", [('""', True), ('"   "', True), ("42", True),
                                             ('["model"]', True), ('"model"', False)])
def test_studio_rejects_invalid_semantic_recall_setting(tmp_path, model, automatic):
    root = tmp_path / "self"
    sid = create(root, SOUL, [])
    path = tmp_path / "studio.toml"
    studio_config(path, root, sid, restore(root).soul.version, model=model, automatic=automatic)
    with pytest.raises(ValueError, match="semantic recall"):
        cli.config(path, False)


@pytest.mark.parametrize("case", [
    pytest.param("verified", marks=pytest.mark.skipif(
        not LOCAL_MODEL, reason="explicit local CPU model required")),
    "missing",
    "mismatch",
    "absent",
])
@pytest.mark.usefixtures("inprocess_control")
def test_semantic_recall_through_studio_cli(tmp_path, monkeypatch, caplog, case):
    # Real CLI config, Studio composition, authorize+comment+STOP routes,
    # Runtime, compiler and local embedding. Only listeners and LLM are mocked.
    root = tmp_path / "self"
    sid = create(root, SOUL, [PRIVATE])
    origin = asyncio.run(first_world(root))
    soul_version = restore(root).soul.version
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    cfg = config_dir / "studio.toml"
    healthy = case == "verified"
    monkeypatch.delenv("RELAY_BEKKO_MODEL_DIR", raising=False)
    if healthy:
        model = json.dumps(os.path.relpath(Path(LOCAL_MODEL).resolve(), config_dir))
        # Explicit TOML wins over an unrelated stale DEV environment.
        monkeypatch.setenv("RELAY_BEKKO_MODEL_DIR", str(tmp_path / "wrong-env-model"))
    elif case == "mismatch":
        # Early digest rejection; no opening XML in the inference library.
        local = config_dir / "model" / "openvino"
        local.mkdir(parents=True)
        (local / "openvino_model.xml").write_text("<unverified/>")
        model = json.dumps(str(local.parent))
    else:
        model = '"./model"' if case == "missing" else ""
    studio_config(cfg, root, sid, soul_version, origin=origin, model=model)
    set_password(session_store(root, cfg, local_http=True), PASSWORD)

    order = []
    sessions = []
    prompts = []

    class Probe(TalkProxy):
        async def select(self, prompt, identifiers):
            data = json.loads(prompt)
            assert not {"shared_experience", "recall"} & data.keys()
            order.append("L1")
            return await super().select(prompt, identifiers)

        async def reply(self, request):
            order.append("L2")
            data = json.loads(request.prompt)
            assert PRIVATE not in request.prompt
            assert request.recall_kind == "RELATED" and not request.recall_available
            rows = data.get("shared_experience", ())
            prompts.append(rows)
            if rows:
                row, = rows
                assert row["subject"] == {"item": "bread"}
                assert row["epistemic_status"] == "REMEMBERED"
                assert row.get("retrieval_basis") == ("SEMANTIC_CANDIDATE" if healthy else None)
                wire = reply_payload(request, model="mock", max_tokens=256)
                assert SOUL in wire["messages"][0]["content"]
            return say(request, "どうだったかな？")

    backend = Probe(segments=1)

    def active(session):
        sessions.append(session)
        assert session.memory.semantic_recall_ready == healthy
        original = session.memory.semantic_recall

        def search(*args, **kwargs):
            order.append("RETRIEVE")
            return original(*args, **kwargs)

        session.memory.semantic_recall = search

    async def served(app, port, stop):
        assert port == 8765
        base = "/api/studio/"
        assert (await api(app, base + "status"))[0] == 401
        status, headers, _ = await api(app, "/api/auth/login", form={"password": PASSWORD})
        assert status == 200
        cookies = SimpleCookie()
        cookies.load(headers[b"set-cookie"].decode())
        cookie = f"{HTTP_COOKIE}={cookies[HTTP_COOKIE].value}"

        async def get_status():
            code, _, state = await api(app, base + "status", cookie=cookie)
            assert code == 200
            payload = json.dumps(state)
            assert PRIVATE not in payload
            assert "retrieval_basis" not in payload and "semantic_recall_model_dir" not in payload
            return state

        session_id = (await get_status())["session_id"]

        async def post(route, **data):
            code, _, body = await api(app, base + route, cookie=cookie,
                                      form=dict(session_id=session_id, **data))
            assert code == 200, body
            return body

        handle = (await post("viewer/admit", display_name="視聴者"))["handle"]
        if healthy:
            backend.defer = True
            await post("comment", handle=handle, text="先に話さないテスト")
            async with asyncio.timeout(4):
                while sessions[0].execution.defers != 1:
                    await asyncio.sleep(.005)
            assert order == ["L1"] and not prompts and not (await get_status())["outputs"]
            backend.defer = False
            order.clear()
        await post("comment", handle=handle, text="前にパンは食べたかな？")
        async with asyncio.timeout(4):
            while len((await get_status())["outputs"]) < 1:
                await asyncio.sleep(.005)
        assert len(prompts) == 1 and bool(prompts[0]) == healthy
        assert order == (["L1", "RETRIEVE", "L2"] if healthy else ["L1", "L2"])
        if not healthy:
            # The original lexical route still works, not an empty stub.
            await post("comment", handle=handle, text="bread")
            async with asyncio.timeout(4):
                while len((await get_status())["outputs"]) < 2:
                    await asyncio.sleep(.005)
            assert len(prompts) == 2 and prompts[1]
            assert order == ["L1", "L2", "L1", "L2"]

        assert (await post("stop"))["status"] == "STOPPING"
        assert stop.is_set()

    monkeypatch.setattr(cli, "MockBackend", lambda: backend)
    monkeypatch.setattr(cli, "active", active)
    monkeypatch.setattr(cli, "studio_session", partial(studio_session, serve=served, signals=False))
    monkeypatch.setattr("sys.argv", [
        "relay", "studio", "--config", str(cfg), "--arm-private-aituber", "--local-console-http",
    ])
    assert cli.main() == 0
    assert len(sessions) == 1 and not backend.connected
    warning = "Semantic recall unavailable; lexical recall retained"
    assert (warning in caplog.text) == (case in ("missing", "mismatch"))
    assert str(config_dir) not in caplog.text
    with exclusive(root):
        saved = restore(root)
        assert saved.self_id == sid and saved.soul.version == soul_version
