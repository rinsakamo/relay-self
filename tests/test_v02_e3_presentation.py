"""Private presentation projection tests; no listening sockets or devices."""
import asyncio
import hashlib
import json
import os
import struct
import zlib
from uuid import uuid4

import pytest

from relay_v02.chat import SpeechBinding
from relay_v02.console import app_for
from relay_v02.console_auth import ConsoleSessions
from relay_v02.console_login import COOKIE, ConsoleLogin, PasswordVerifier
from relay_v02.disclosure import SharedContext
from relay_v02.plugins import Ref
from relay_v02.studio_body import StudioWorld
from relay_v02.studio_presentation import PresentationView, StudioPresentation
from relay_v02.studio_runner import StudioStartup
from test_v02_console_login import http


def uid():
    return str(uuid4())


def chunk(kind, contents):
    return struct.pack(">I", len(contents)) + kind + contents + struct.pack(">I", zlib.crc32(kind + contents))


def png(width=2, height=1, compressed=None):
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\0" + b"\xff" * 6) if compressed is None else compressed)
            + chunk(b"IEND", b""))


def test_profile_and_exact_owner_artwork_loaded_once(tmp_path):
    root = tmp_path / "self"
    root.mkdir()
    config = tmp_path / "studio.toml"
    config.write_text("owner config")
    directory = tmp_path / "studio-assets"
    directory.mkdir()
    portrait = directory / "avatar.png"
    raw = png()
    portrait.write_bytes(raw)
    profile = StudioPresentation.from_config(dict(name="リルム", portrait="avatar.png"))
    view = profile.load(config, root)
    assert view == PresentationView("リルム", raw)
    portrait.write_bytes(png(compressed=zlib.compress(b"\0" * 7)))
    assert view.portrait == raw
    assert StudioPresentation().load(config, root) == PresentationView()
    assert not root.joinpath("avatar.png").exists()
    startup = StudioStartup.from_config(dict(world_id="stage", self_id=uid(), soul_version="0" * 64,
                                             presentation=dict(name="リルム", portrait="avatar.png")))
    assert startup.presentation == profile


@pytest.mark.parametrize("value", [
    "../avatar.png", "dir/avatar.png", "/tmp/avatar.png", "C:\\avatar.png", "bad.svg",
    "https://example.com/x.png", "bad?.png", "", 4,
])
def test_no_dynamic_or_arbitrary_portrait_paths(value):
    with pytest.raises(ValueError):
        StudioPresentation(portrait=value)


@pytest.mark.parametrize("value", ["", "<script>\n", "x" * 49, " name ", 7])
def test_bad_name(value):
    with pytest.raises(ValueError):
        StudioPresentation(name=value)


@pytest.mark.parametrize("raw", [
    b"not a png",
    png()[:-1],
    png() + b"secret-tail",
    png(width=2049),
    png(height=2049),
    png(compressed=b"not zlib"),
    png(compressed=zlib.compress(b"\0" * 100_000)),
    png(compressed=zlib.compress(b"\x05" + b"\0" * 6)),
    png(compressed=zlib.compress(b"\0" * 7) + b"extra"),
    png()[:-12] + chunk(b"acTL", b"frame") + png()[-12:],
    png()[:33] + chunk(b"zTXt", b"bad compressed metadata") + png()[33:],
    png()[:33] + chunk(b"iCCP", b"bad compressed profile") + png()[33:],
    png()[:33] + chunk(b"iTXt", b"bad compressed metadata") + png()[33:],
])
def test_reject_unqualified_portrait_data(raw):
    with pytest.raises(ValueError):
        PresentationView("Self", raw)


def test_source_path_is_separate_regular_and_not_a_symlink(tmp_path):
    config = tmp_path / "studio.toml"
    config.touch()
    root = tmp_path / "self"
    root.mkdir()
    source = root / "secret.png"
    source.write_bytes(png())
    profile = StudioPresentation(portrait="avatar.png")
    directory = tmp_path / "studio-assets"
    directory.symlink_to(root, target_is_directory=True)
    with pytest.raises(ValueError):
        profile.load(config, root)
    directory.unlink()
    directory.mkdir()
    portrait = directory / "avatar.png"
    portrait.symlink_to(source)
    with pytest.raises(OSError):
        profile.load(config, root)
    portrait.unlink()
    os.mkfifo(portrait)
    with pytest.raises(ValueError):
        profile.load(config, root)
    portrait.unlink()
    portrait.write_bytes(png())
    with pytest.raises(ValueError):
        profile.load(config, tmp_path)
    assert source.read_bytes() == png()


def test_oversized_and_missing_asset_fail_before_display(tmp_path):
    config = tmp_path / "studio.toml"
    config.touch()
    directory = tmp_path / "studio-assets"
    directory.mkdir()
    profile = StudioPresentation(portrait="avatar.png")
    with pytest.raises(OSError):
        profile.load(config, tmp_path / "self")
    with (directory / "avatar.png").open("wb") as stream:
        stream.truncate(4 * 1024 * 1024 + 1)
    with pytest.raises(ValueError):
        profile.load(config, tmp_path / "self")


async def read(app, path, **kwargs):
    capture = []
    status, headers = await http(app, path, capture=capture, **kwargs)
    return status, headers, b"".join(capture)


def test_stage_and_projection_authorized_exact_current_body(tmp_path):
    async def case():
        sid, session = uid(), uid()
        body = StudioWorld("test", SharedContext(sid, "0" * 64))
        await body.connect(sid, session)
        await body.observe()
        auth = ConsoleLogin(ConsoleSessions(tmp_path / "auth"), PasswordVerifier(b"T" * 32, b"X" * 32))
        view = PresentationView("リルム", png())
        app = app_for(tmp_path / "self", tmp_path / "config", 8765, auth=auth,
                      studio_world=body, studio_stop=lambda: None, studio_presentation=view)
        page = "/studio/stage"
        state = "/api/studio/presentation"
        portrait = "/api/studio/portrait"
        token = auth.sessions.issue()
        cookie = f"{COOKIE}={token}"
        for path in (page, state, portrait):
            assert (await read(app, path))[0] == 401

        status, headers, content = await read(app, page, cookie=cookie)
        assert status == 200 and b"PRIVATE PREVIEW" in content and b"ReLM" not in content
        assert headers[b"cache-control"] == b"no-store"
        assert b"frame-ancestors 'none'" in headers[b"content-security-policy"]
        assert b"img-src 'self' blob:" in headers[b"content-security-policy"]
        status, headers, content = await read(app, portrait, cookie=cookie)
        assert status == 200 and headers[b"content-type"] == b"image/png" and content == png()
        version = hashlib.sha256(png()).hexdigest()
        assert headers[b"x-relay-studio-portrait"].decode() == version

        blank = dict(active=True, name="リルム", portrait_version=version, comments=[], latest=None)
        assert json.loads((await read(app, state, cookie=cookie))[2]) == blank
        handle = body.admit_viewer("<same>", session_id=session)
        for i in range(10):
            body.submit_comment(handle, f"<script>comment {i}</script>", session_id=session)
        observation = await body.observe()
        binding = SpeechBinding(session, observation.speech[0])
        ref = Ref(sid, session, uid(), uid())
        assert (await body.send_chat(binding, "text <b>only</b>", ref, expression="happy")).status == "SENT"
        code, _, payload = await read(app, state, cookie=cookie)
        value = json.loads(payload)
        assert code == 200 and len(value["comments"]) == 8
        assert value["comments"][0] == dict(display_name="<same>", text="<script>comment 2</script>")
        assert value["latest"] == dict(text="text <b>only</b>", expression="happy")
        assert set(value.keys()) == set(blank.keys())
        for secret in (sid, session, handle, ref.request_id, binding.speech.speaker):
            assert secret not in payload.decode()
        assert body.stop_studio(session) and body.connected
        inactive = dict(active=False, name=None, portrait_version=None, comments=[], latest=None)
        assert json.loads((await read(app, state, cookie=cookie))[2]) == inactive
        assert (await read(app, portrait, cookie=cookie))[0] == 404
        await body.close()
        assert json.loads((await read(app, state, cookie=cookie))[2]) == inactive
        # No old caption/comment is reintroduced by fresh Session.
        await body.connect(sid, uid())
        assert json.loads((await read(app, state, cookie=cookie))[2]) == blank
        auth.sessions.revoke(token)
        for path in (page, state, portrait):
            assert (await read(app, path, cookie=cookie))[0] == 401
        await body.close()
    asyncio.run(case())


def test_read_routes_have_exact_request_and_final_authorization(tmp_path, monkeypatch):
    async def case():
        sid, session = uid(), uid()
        body = StudioWorld("test", SharedContext(sid, "0" * 64))
        await body.connect(sid, session)
        auth = ConsoleLogin(ConsoleSessions(tmp_path / "auth"), PasswordVerifier(b"T" * 32, b"X" * 32))
        app = app_for(tmp_path / "self", tmp_path / "config", 8765, auth=auth,
                      studio_world=body, studio_stop=lambda: None)
        token = auth.sessions.issue()
        cookie = f"{COOKIE}={token}"

        async def altered(path, **overrides):
            async def wrap(scope, receive, send):
                await app(dict(scope, **overrides), receive, send)
            return await read(wrap, path, cookie=cookie)

        for path in ("/studio/stage", "/api/studio/presentation", "/api/studio/portrait"):
            assert (await altered(path, query_string=b"file=secret"))[0] == 400
            assert (await altered(path, raw_path=b"/wrong"))[0] == 400
            assert (await read(app, path+"/", cookie=cookie))[0] == 400
            assert (await read(app, path, cookie=cookie, form={}))[0] in (404, 405)
        assert not body.sent and body.accepting
        assert (await read(app, "/api/studio/portrait", cookie=cookie))[0] == 404
        original = auth.sessions.while_current

        def revoke(value, issue):
            auth.sessions.revoke(value)
            return original(value, issue)

        monkeypatch.setattr(auth.sessions, "while_current", revoke)
        assert (await read(app, "/api/studio/presentation", cookie=cookie))[0] == 401
        assert body.accepting and not body.sent
        await body.close()
    asyncio.run(case())


def test_no_stage_on_unconfigured_console(tmp_path):
    async def case():
        with pytest.raises(ValueError):
            app_for(tmp_path, tmp_path / "config", 8765, studio_presentation=PresentationView())
        app = app_for(tmp_path, tmp_path / "config", 8765)
        for path in ("/studio/stage", "/api/studio/presentation", "/api/studio/portrait",
                     "/assets/stage.js", "/assets/stage.css"):
            assert (await read(app, path, scheme="http"))[0] == 404
    asyncio.run(case())
