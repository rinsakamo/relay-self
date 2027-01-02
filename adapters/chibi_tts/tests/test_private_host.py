"""End-to-end private wire test with fixture PCM, actual HTTP host/bridge, and E4 JS port."""
import asyncio
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestServer
from test_local_bridge import API, MOUNT, ORIGIN, PCM, PROFILE, UP, free_port

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from local_bridge import BridgeSettings, make_app  # noqa: E402
from private_host import Stage, load_stage, make_host  # noqa: E402

HERE = Path(__file__).parent


class TestPrivateHost(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.staged = os.environ.get("RELM_STAGE_DIR")
        self.origin = ORIGIN if self.staged else f"http://localhost:{free_port()}"
        async def health(req):
            self.assertEqual(req.headers.get("Authorization"), "Bearer " + UP)
            return web.json_response({"status": "ok", "voice": "relay", "precision": "fp32",
                "sample_rate": 24000, "languages": ["ja"], "default_language": "ja",
                "workers": 1, "threads": 2, "queue_size": 0, "capacity": 1, "in_flight": 0})

        async def synth(req):
            self.assertEqual(req.headers.get("Authorization"), "Bearer " + UP)
            self.calls.append(await req.json())
            return web.Response(body=PCM, content_type="application/octet-stream",
                headers={"X-Sample-Rate": "24000", "X-Audio-Seconds": str(len(PCM)/48000)})
        app = web.Application()
        app.router.add_get("/health", health)
        app.router.add_post("/synthesize", synth)
        self.engine = TestServer(app)
        await self.engine.start_server()
        port = free_port()
        cfg = BridgeSettings(self.engine.port, port, UP, API, MOUNT, self.origin)
        self.bridge = TestServer(make_app(cfg, PROFILE), port=port, host="127.0.0.1", handler_cancellation=True)
        await self.bridge.start_server()
        if self.staged:
            stage = load_stage(Path(self.staged))
        else:
            stage = Stage(self.origin, "http://127.0.0.1:8765", {
                "index.html": b'<script type="module">import("./js/avatar.js")</script>',
                "relay-speech.html": b"controlled renderer fixture",
                "client_provider.mjs": b"private fixture",
            })
        self.stage = stage
        self.host = TestServer(make_host(stage, cfg.api_origin, MOUNT), host="127.0.0.1",
                               port=int(self.origin.rsplit(":", 1)[1]), handler_cancellation=True)
        await self.host.start_server()
        from aiohttp import ClientSession
        self.client = ClientSession()

    async def asyncTearDown(self):
        await self.client.close()
        await self.host.close()
        await self.bridge.close()
        await self.engine.close()

    def local(self, **extra):
        return {"Host": self.origin.removeprefix("http://"), **extra}

    def browser(self):
        return self.local(Origin=self.origin, **{"Sec-Fetch-Site":"same-origin", "Sec-Fetch-Mode":"same-origin"})

    async def test_parent_cross_site_frame_and_no_arbitrary_assets(self):
        headers = self.local(**{"Sec-Fetch-Site":"cross-site","Sec-Fetch-Dest":"iframe","Sec-Fetch-Mode":"navigate"})
        async with self.client.get(self.host.make_url("/relay-speech.html"), headers=headers) as r:
            self.assertEqual(r.status, 200)
            self.assertIn("frame-ancestors 'self' http://127.0.0.1:8765", r.headers["Content-Security-Policy"])
            self.assertIn("microphone=()", r.headers["Permissions-Policy"])
            self.assertEqual(await r.read(), self.stage.files["relay-speech.html"])
        for path in ["/.git/config","/private-token","/bundle-manifest.json","/models/not-approved/model.json"]:
            async with self.client.get(self.host.make_url(path),headers=self.local()) as r:
                self.assertEqual(r.status,404)
        async with self.client.get(self.host.make_url("/client_provider.mjs"),headers=headers) as r:
            self.assertEqual(r.status,403)

    async def test_local_host_forwards_only_original_event_and_server_mount_token(self):
        e={"epoch":"e"*32,"sequence":1,"text":"日本語の試験","language":"ja"}
        async with self.client.post(self.host.make_url("/relay-tts/synthesize"),json=e,headers=self.browser()) as r:
            self.assertEqual(r.status,200)
            self.assertEqual(await r.read(),PCM)
            self.assertEqual(r.headers["X-Relay-Epoch"],e["epoch"])
            self.assertEqual(r.headers["X-Relay-Sequence"],"1")
            self.assertNotIn(MOUNT,str(r.headers))
        self.assertEqual(self.calls,[{"text":e["text"],"voice":"relay","model":"chibi-tts","language":"ja","speed":1.0,"response_format":"pcm"}])
        async with self.client.post(self.host.make_url("/relay-tts/synthesize"),json=e,headers=self.browser()) as r:
            self.assertEqual(r.status,409)

    async def test_cross_origin_bearer_injection_and_bad_routes_rejected(self):
        e={"epoch":"e"*32,"sequence":1,"text":"試験","language":"ja"}
        for k,v in [("Host","example.invalid"),("Origin","https://evil.invalid"),
                    ("Authorization","Bearer evil"),("Sec-Fetch-Site","cross-site"),("X-Forwarded-For","127.0.0.1")]:
            hdr=self.browser()
            hdr[k]=v
            async with self.client.post(self.host.make_url("/relay-tts/synthesize"),headers=hdr,json=e) as r:
                self.assertEqual(r.status,403)
        async with self.client.post(self.host.make_url("/relay-tts/synthesize?url=https://evil.invalid"),
                                    headers=self.browser(),json=e) as r:
            self.assertEqual(r.status,403)
        self.assertEqual(self.calls, [])

    async def test_stop_before_delayed_event_through_host(self):
        epoch="f"*32
        async with self.client.post(self.host.make_url("/relay-tts/stop"),json={"epoch":epoch},headers=self.browser()) as r:
            self.assertEqual(r.status,200)
            self.assertFalse((await r.json())["playback_confirmed"])
        async with self.client.post(self.host.make_url("/relay-tts/synthesize"),
            json={"epoch":epoch,"sequence":1,"text":"遅着","language":"ja"},headers=self.browser()) as r:
            self.assertEqual(r.status,409)
        self.assertEqual(self.calls,[])

    async def test_exact_cancel_before_delayed_event_through_host(self):
        epoch="f"*32
        async with self.client.post(self.host.make_url("/relay-tts/cancel"),json={"epoch":epoch,"sequence":1},headers=self.browser()) as r:
            self.assertEqual(r.status,200)
            result=await r.json()
            self.assertEqual(result["status"],"CANCEL_REQUESTED")
            self.assertFalse(result["playback_confirmed"])
        for seq,status in [(1,409),(2,200)]:
            async with self.client.post(self.host.make_url("/relay-tts/synthesize"),
                json={"epoch":epoch,"sequence":seq,"text":"試験","language":"ja"},headers=self.browser()) as r:
                self.assertEqual(r.status,status)
        self.assertEqual(len(self.calls),1)

    async def test_static_stage_cannot_swap_js_and_reseal_own_manifest(self):
        if self.staged:
            with tempfile.TemporaryDirectory() as tmp:
                stage=Path(tmp)/"modified"
                shutil.copytree(self.staged,stage)
                client=stage/"client_provider.mjs"
                client.write_bytes(client.read_bytes()+b"\n// foreign script")
                manifest=stage/"bundle-manifest.json"
                details=json.loads(manifest.read_bytes())
                details["files"]["client_provider.mjs"]=hashlib.sha256(client.read_bytes()).hexdigest()
                manifest.write_text(json.dumps(details))
                with self.assertRaisesRegex(ValueError,"sealed static"):
                    load_stage(stage)

    async def test_existing_e4_feed_to_local_pcm_and_fake_graph(self):
        node=os.environ.get("RELAY_TEST_NODE","node")
        args=[node,"--dns-result-order=ipv4first",str(HERE/"e5_mock_port.mjs"),self.origin,self.origin]
        if self.staged:
            args.append(self.staged)
        env={k:v for k,v in os.environ.items() if "proxy" not in k.lower()}
        env["NODE_USE_ENV_PROXY"]="0"
        proc=await asyncio.create_subprocess_exec(*args,env=env,stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE)
        try:
            async with asyncio.timeout(10):
                out,err=await proc.communicate()
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise
        self.assertEqual(proc.returncode,0,err.decode("utf-8",errors="replace"))
        report=json.loads(out)
        self.assertEqual(report,{"observedOnly":True,"delivered":1,"sequence":2,"rate":24000,
                                "expression":"happy","muted":True,"actualBrowser":False,"realAudio":False,
                                "approvedStage":bool(self.staged)})
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.calls[0]["text"],"私はリルム。")

    async def test_real_staged_assets_when_supplied(self):
        if self.staged:
            self.assertEqual(len(self.stage.files),45)
            self.assertGreater(sum(map(len,self.stage.files.values())),14000000)
            original=self.stage.files["models/relm_preview_v6/parts/ReLM-original-neutral-reference.png"]
            self.assertEqual(hashlib.sha256(original).hexdigest(),"61bfdff71c404c7de4ae3e2f73aec78c8448bb3c73434b2f182736b946b08b88")

if __name__ == "__main__":
    unittest.main()
