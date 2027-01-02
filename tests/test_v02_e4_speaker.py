"""Optional owner speech bridge is loopback/hostname/auth bounded."""
import asyncio
import json
from uuid import uuid4

import pytest

from relay_v02.console import app_for
from relay_v02.console_auth import ConsoleSessions
from relay_v02.console_login import ConsoleLogin, PasswordVerifier
from relay_v02.disclosure import SharedContext
from relay_v02.studio_body import StudioWorld
from relay_v02.studio_presentation import PresentationView, StudioPresentation
from test_v02_e3_presentation import read as asgi_read

PAGE = "/studio/speaker"
ORIGIN = "http://localhost:18781"


async def read(app, path, **kwargs):
    async def local_app(scope, receive, send):
        await app({**scope, "client": ("127.0.0.1", 54321)}, receive, send)
    return await asgi_read(local_app, path, **kwargs)


@pytest.mark.parametrize("bad", [
    "http://127.0.0.1:18781", "http://localhost:80", "http://localhost:65536",
    "http://localhost:018781", "http://localhost:18781/anything",
    "http://localhost:18781?x=y", "https://localhost:18781",
    "http://localhost.example:18781", "http://localhost:18781;script-src *",
    "http://evil@localhost:18781", 2,
])
def test_renderer_origin_closed(bad):
    with pytest.raises(ValueError):
        StudioPresentation(renderer_origin=bad)


def test_speaker_auth_and_csp_cookie_host(tmp_path):
    async def case():
        sid = str(uuid4())
        body = StudioWorld("private", SharedContext(sid, "0" * 64))
        await body.connect(sid, str(uuid4()))
        await body.observe()
        auth = ConsoleLogin(ConsoleSessions(tmp_path/"auth"), PasswordVerifier(b"T"*32,b"X"*32),
                            secure_cookie=False)
        profile = StudioPresentation.from_config({"name":"Self","renderer_origin":ORIGIN})
        view = profile.load(tmp_path/"config", tmp_path/"self")
        app = app_for(tmp_path/"self",tmp_path/"config",8765,auth=auth,local_http=True,
                      studio_world=body,studio_stop=lambda:None,studio_presentation=view)
        token = auth.sessions.issue()
        cookie = f"{auth.cookie_name}={token}"
        async def local(path, **kwargs):
            return await read(app,path,host="127.0.0.1:8765",scheme="http",**kwargs)
        assert (await local(PAGE))[0] == 401
        code, hdr, html = await local(PAGE,cookie=cookie)
        assert code==200 and ORIGIN.encode() in html and b"__RELAY_RENDERER_ORIGIN__" not in html
        assert b"frame-src http://localhost:18781" in hdr[b"content-security-policy"]
        assert b"frame-ancestors 'none'" in hdr[b"content-security-policy"]
        assert b"referrerpolicy=\"no-referrer\"" in html
        assert token.encode() not in html and sid.encode() not in html
        # Do not allow authenticated cookie issuance or routes on renderer's
        # hostname, even at the Console port.
        assert (await read(app,PAGE,host="localhost:8765",scheme="http",cookie=cookie))[0] in (400,403)
        assert (await read(app,"/api/studio/speech-events",host="localhost:8765",scheme="http",cookie=cookie))[0] in (400,403)
        stage=await local("/studio/stage",cookie=cookie)
        assert b"frame-src" not in stage[1][b"content-security-policy"]
        assert b"speakerLink" in stage[2]
        assert json.loads((await local("/api/studio/presentation",cookie=cookie))[2])["speaker_available"]
        assert body.stop_studio(body.identity[1])
        assert "speaker_available" not in json.loads((await local("/api/studio/presentation",cookie=cookie))[2])
        for asset in ("speaker.mjs","renderer_port.mjs","speaker.css","speech_feed.mjs"):
            assert (await local("/assets/"+asset,cookie=cookie))[0]==200
        assert (await local("/assets/relay-speech-page.mjs",cookie=cookie))[0]==404
        auth.sessions.revoke(token)
        assert (await local(PAGE,cookie=cookie))[0]==401
        await body.close()
    asyncio.run(case())


def test_no_configuration_means_no_renderer(tmp_path):
    async def case():
        sid=str(uuid4())
        body=StudioWorld("private",SharedContext(sid,"0"*64))
        auth=ConsoleLogin(ConsoleSessions(tmp_path/"auth"),PasswordVerifier(b"T"*32,b"X"*32),secure_cookie=False)
        app=app_for(tmp_path/"self",tmp_path/"config",8765,auth=auth,local_http=True,
                    studio_world=body,studio_stop=lambda:None)
        token=auth.sessions.issue()
        r=await read(app,PAGE,host="127.0.0.1:8765",scheme="http",cookie=f"{auth.cookie_name}={token}")
        assert r[0]==404 and b"frame-src" not in r[1][b"content-security-policy"]
        secure=ConsoleLogin(ConsoleSessions(tmp_path/"other"),PasswordVerifier(b"T"*32,b"X"*32))
        with pytest.raises(ValueError):
            app_for(tmp_path/"self",tmp_path/"config",8765,auth=secure,studio_world=body,
                    studio_stop=lambda:None,studio_presentation=PresentationView(renderer_origin=ORIGIN))
    asyncio.run(case())
