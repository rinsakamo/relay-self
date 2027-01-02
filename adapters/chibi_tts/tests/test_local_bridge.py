"""Pure private-wire fixtures: no Chibi import, voice files, actual audio, or external traffic."""
import asyncio
import json
import socket
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

from aiohttp import ClientConnectionError, ClientSession, web
from aiohttp.test_utils import TestServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from local_bridge import (  # noqa: E402
    MAX_EPOCH_EVENTS,
    MAX_EPOCHS,
    MAX_PCM,
    MAX_SHARED_PCM,
    SHARED_PCM_TTL,
    Admission,
    BridgeSettings,
    Rejected,
    SharedPCM,
    Speech,
    make_app,
)

UP = "u" * 40
API = "a" * 40
MOUNT = "m" * 40
ORIGIN = "http://localhost:18781"
E1, E2, E3 = "a" * 32, "b" * 32, "c" * 32
PROFILE = SimpleNamespace(profile_id="relm-ja-111000", voice="relay",
                          aliases=("tts-1", "relm-ja-111000"), language="ja",
                          sample_rate=24000, workers=1, threads=2, queue_size=0, capacity=1)
PCM = b"\x00\x00\x99\x01\x00\xfe" * 10


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class TestLocalBridge(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.health_mutation = {}
        self.pending = 0
        self.delay = False
        self.started = asyncio.Event()
        self.worker_tasks = set()
        self.release = asyncio.Event()
        self.mode = "normal"
        self.mp3_calls = []
        self.upstream = web.Application()

        async def health(req):
            if req.headers.get("Authorization") != "Bearer " + UP:
                return web.json_response({"status": "ok"})
            value = {"status": "ok", "voice": "relay", "precision": "fp32",
                     "sample_rate": 24000, "languages": ["ja"], "default_language": "ja",
                     "workers": 1, "threads": 2, "queue_size": 0, "capacity": 1,
                     "in_flight": self.pending}
            value.update(self.health_mutation)
            return web.json_response(value)

        async def synth(req):
            self.assertEqual(req.headers.get("Authorization"), "Bearer " + UP)
            self.calls.append(await req.json())
            self.pending += 1
            self.started.set()
            delayed = self.delay
            try:
                if delayed:
                    # Pinned Chibi's dispatcher future may outlive cancelled HTTP
                    # request coroutine. Track worker lifetime independently.
                    async def work():
                        try:
                            await self.release.wait()
                        finally:
                            self.pending -= 1
                    worker = asyncio.create_task(work())
                    self.worker_tasks.add(worker)
                    worker.add_done_callback(self.worker_tasks.discard)
                    await asyncio.shield(worker)
                if self.mode == "redirect":
                    raise web.HTTPTemporaryRedirect("/bad")
                if self.mode == "error":
                    return web.json_response({"error": "private upstream text"}, status=503)
                rate = "22050" if self.mode == "rate" else "24000"
                mime = "audio/wav" if self.mode == "mime" else "application/octet-stream"
                body = PCM[:-1] if self.mode == "odd" else PCM
                if self.mode == "big":
                    body = b"\x01" * (MAX_PCM + 2)
                headers = {"X-Sample-Rate": rate, "X-Audio-Seconds": "1" if self.mode == "duration" else str(len(body) / 48000)}
                if self.mode == "encoding":
                    headers["Content-Encoding"] = "gzip"
                return web.Response(body=body, content_type=mime, headers=headers)
            finally:
                if not delayed:
                    self.pending -= 1

        async def bad(_):
            self.calls.append({"unexpected": "redirect"})
            return web.Response()
        self.upstream.router.add_get("/health", health)
        self.upstream.router.add_post("/synthesize", synth)
        self.upstream.router.add_post("/bad", bad)
        self.ups = TestServer(self.upstream, host="127.0.0.1")
        await self.ups.start_server()
        port = free_port()
        self.cfg = BridgeSettings(self.ups.port, port, UP, API, MOUNT, ORIGIN,
                                  synthesis_timeout=.35, health_timeout=.3)

        async def convert(data):
            self.mp3_calls.append(data)
            return b"MP3-fake"

        self.bridge = TestServer(make_app(self.cfg, PROFILE, convert=convert),
                                 host="127.0.0.1", port=port, handler_cancellation=True)
        await self.bridge.start_server()
        self.client = ClientSession()

    async def asyncTearDown(self):
        self.release.set()
        if self.worker_tasks:
            await asyncio.gather(*self.worker_tasks)
        await self.client.close()
        await self.bridge.close()
        await self.ups.close()

    def browser_headers(self):
        return {"Authorization": "Bearer " + MOUNT, "Host": ORIGIN.removeprefix("http://"),
                "Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"}

    def api_headers(self):
        return {"Authorization": "Bearer " + API}

    def event(self, epoch=E1, sequence=1, text="こんにちは。", language="ja"):
        return {"epoch": epoch, "sequence": sequence, "text": text, "language": language}

    async def post(self, path, payload, headers):
        async with self.client.post(self.bridge.make_url(path), json=payload, headers=headers) as r:
            data = await r.read()
            return r.status, dict(r.headers), data

    async def browser(self, event=None, headers=None):
        return await self.post("/relay-tts/synthesize", event or self.event(), headers or self.browser_headers())

    async def api(self, **kw):
        payload = {"model": "tts-1", "voice": "relay", "input": "試験", "response_format": "pcm", **kw}
        return await self.post("/v1/audio/speech", payload, self.api_headers())

    async def test_browser_pcm_exact(self):
        status, h, raw = await self.browser()
        self.assertEqual((status, raw), (200, PCM))
        self.assertEqual(h["X-Sample-Rate"], "24000")
        self.assertEqual(h["X-Relay-Epoch"], E1)
        self.assertEqual(h["X-Relay-Sequence"], "1")
        self.assertEqual(h["Content-Type"], "application/octet-stream")
        self.assertEqual(self.calls, [{"text": "こんにちは。", "voice": "relay", "model": "chibi-tts",
                                      "language": "ja", "speed": 1.0, "response_format": "pcm"}])

    async def phone(self, event=None, headers=None):
        return await self.post("/relay-tts/phone-synthesize", event or self.event(), headers or self.api_headers())

    async def test_phone_pc_share_exact_pcm_both_orders_and_duplicate(self):
        for epoch, first, second in ((E1, self.phone, self.browser), (E2, self.browser, self.phone)):
            event = self.event(epoch)
            one = await first(event)
            two = await second(event)
            self.assertEqual((one[0], two[0], one[2], two[2]), (200, 200, PCM, PCM))
            for status, headers, _ in (one, two):
                self.assertEqual(headers["X-Relay-Epoch"], epoch)
                self.assertEqual(headers["X-Relay-Sequence"], "1")
                self.assertEqual(headers["X-Relay-Voice-Profile"], PROFILE.profile_id)
                self.assertEqual(headers["X-Sample-Rate"], "24000")
                self.assertEqual(headers["Content-Type"], "application/octet-stream")
                self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual((await self.phone(event))[0], 200)
            self.assertEqual((await self.browser(event))[0], 409)
            self.assertEqual((await self.phone({**event, "text": "conflict"}))[0], 409)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual((await self.phone(self.event(E1)))[0], 409)

    async def test_phone_ahead_does_not_consume_pc_cursor(self):
        self.assertEqual((await self.phone(self.event(E1, 2)))[0], 200)
        self.assertEqual((await self.browser(self.event(E1, 1)))[0], 200)
        self.assertEqual((await self.browser(self.event(E1, 2)))[0], 200)
        self.assertEqual((await self.phone(self.event(E1, 1)))[0], 200)
        self.assertEqual(len(self.calls), 2)

    async def test_trusted_phone_viewers_can_arrive_out_of_order(self):
        self.assertEqual((await self.phone(self.event(E1, 3)))[0], 200)
        self.assertEqual((await self.phone(self.event(E1, 1)))[0], 200)
        self.assertEqual((await self.phone(self.event(E1, 3)))[0], 200)
        self.assertEqual((await self.browser(self.event(E1, 1)))[0], 200)
        self.assertEqual((await self.browser(self.event(E1, 3)))[0], 200)
        self.assertEqual((await self.browser(self.event(E1, 2)))[0], 409)
        self.assertEqual(len(self.calls), 2)

    async def test_cross_sink_queue_pc_priority_and_distinct_exact_events(self):
        self.delay = True
        active = asyncio.create_task(self.phone(self.event(E1, 2, "two")))
        await asyncio.wait_for(self.started.wait(), 1)
        phone3 = asyncio.create_task(self.phone(self.event(E1, 3, "three")))
        await asyncio.sleep(.02)
        pc1 = asyncio.create_task(self.browser(self.event(E1, 1, "one")))
        await asyncio.sleep(.02)
        self.assertEqual((await self.phone(self.event(E1, 4)))[0], 429)
        self.assertEqual([call["text"] for call in self.calls], ["two"])
        self.release.set()
        for task in (active, pc1, phone3):
            self.assertEqual((await task)[0], 200)
        self.assertEqual([call["text"] for call in self.calls], ["two", "one", "three"])
        self.assertEqual((await self.browser(self.event(E1, 2, "two")))[0], 200)
        self.assertEqual(len(self.calls), 3)

    async def test_exact_cancel_queued_pc_and_stop_queued_phone(self):
        self.delay = True
        active = asyncio.create_task(self.phone(self.event(E1, 2)))
        await asyncio.wait_for(self.started.wait(), 1)
        waiting = asyncio.create_task(self.browser(self.event(E1, 1)))
        phone3 = asyncio.create_task(self.phone(self.event(E1, 3)))
        await asyncio.sleep(.02)
        self.assertEqual((await self.post("/relay-tts/cancel", {"epoch": E1, "sequence": 1},
                                         self.browser_headers()))[0], 200)
        with self.assertRaises((ClientConnectionError, asyncio.CancelledError)):
            await waiting
        self.assertFalse(active.done())
        self.assertEqual((await self.post("/relay-tts/phone-retire", {"epoch": E1},
                                         self.api_headers()))[0], 200)
        self.assertEqual((await active)[0], 409)
        self.assertEqual((await phone3)[0], 409)
        self.assertEqual(len(self.calls), 1)

    async def test_shared_queue_deadline_and_exact_tombstone_cap(self):
        class Engine:
            def __init__(self):
                self.calls = []
                self.release = asyncio.Event()
            async def status(self):
                return 0
            async def synthesize(self, speech):
                self.calls.append(speech.event)
                await self.release.wait()
                return PCM
        engine = Engine()
        gate = Admission()
        cache = SharedPCM(gate, request_timeout=1.)
        async def send(seq, phone):
            return await cache.synthesize(Speech("x", "ja", 1., "pcm", (E1, seq)),
                                          phone=phone, engine=engine)
        active = asyncio.create_task(send(2, True))
        await asyncio.sleep(.01)
        cache.request_timeout = .05
        queued = asyncio.create_task(send(1, False))
        with self.assertRaises(TimeoutError):
            await queued
        self.assertEqual(engine.calls, [(E1, 2)])
        engine.release.set()
        self.assertEqual(await active, PCM)
        with self.assertRaises(Rejected) as error:
            await send(1, False)
        self.assertEqual(error.exception.status, 409)
        cache.seen = {(E1, i) for i in range(1, MAX_EPOCH_EVENTS+1)}
        with self.assertRaises(Rejected) as capped:
            await send(MAX_EPOCH_EVENTS+1, True)
        self.assertEqual(capped.exception.status, 503)
        self.assertTrue(gate.browser_sealed)
        await cache.close()

    async def test_cancel_future_high_does_not_poison_other_exact_events(self):
        self.assertEqual((await self.post("/relay-tts/cancel", {"epoch": E1, "sequence": 3},
                                         self.browser_headers()))[0], 200)
        self.assertEqual((await self.phone(self.event(E1, 2)))[0], 200)
        self.assertEqual((await self.browser(self.event(E1, 1)))[0], 200)
        self.assertEqual((await self.browser(self.event(E1, 3)))[0], 409)
        self.assertEqual((await self.phone(self.event(E1, 3)))[0], 409)
        self.assertEqual(len(self.calls), 2)

    async def test_simultaneous_phone_pc_shared_job_phone_disconnect(self):
        self.delay = True
        first = asyncio.create_task(self.phone())
        await asyncio.wait_for(self.started.wait(), 1)
        pc = asyncio.create_task(self.browser())
        phone = asyncio.create_task(self.phone())
        await asyncio.sleep(.02)
        self.assertEqual(len(self.calls), 1)
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        await asyncio.sleep(.02)
        self.assertFalse(pc.done())
        self.assertFalse(phone.done())
        self.release.set()
        self.assertEqual((await pc)[2], PCM)
        self.assertEqual((await phone)[2], PCM)
        self.assertEqual(len(self.calls), 1)

    async def test_pc_disconnect_retires_shared_phone_waiter(self):
        self.delay = True
        pc = asyncio.create_task(self.browser())
        await asyncio.wait_for(self.started.wait(), 1)
        phone = asyncio.create_task(self.phone())
        await asyncio.sleep(.02)
        pc.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await pc
        self.assertEqual((await phone)[0], 409)
        self.assertEqual((await self.phone())[0], 409)
        self.assertEqual(len(self.calls), 1)

    async def test_cancel_completed_cached_exact_event(self):
        self.assertEqual((await self.phone(self.event(E1, 1)))[0], 200)
        self.assertEqual((await self.phone(self.event(E1, 2)))[0], 200)
        self.assertEqual((await self.post("/relay-tts/cancel", {"epoch": E1, "sequence": 1},
                                         self.browser_headers()))[0], 200)
        self.assertEqual((await self.browser(self.event(E1, 1)))[0], 409)
        self.assertEqual((await self.browser(self.event(E1, 2)))[0], 200)
        self.assertEqual(len(self.calls), 2)

    async def test_shared_stop_and_cancel_prevent_cached_replay(self):
        self.delay = True
        first = asyncio.create_task(self.browser())
        await asyncio.wait_for(self.started.wait(), 1)
        phone = asyncio.create_task(self.phone())
        await asyncio.sleep(.02)
        self.assertEqual((await self.post("/relay-tts/cancel", {"epoch": E1, "sequence": 1},
                                         self.browser_headers()))[0], 200)
        with self.assertRaises((ClientConnectionError, asyncio.CancelledError)):
            await first
        self.assertEqual((await phone)[0], 409)
        self.assertEqual((await self.phone())[0], 409)
        self.release.set()
        for _ in range(100):
            if not self.pending:
                break
            await asyncio.sleep(.01)
        self.delay = False
        self.assertEqual((await self.phone(self.event(E1, 2)))[0], 200)
        self.assertEqual((await self.post("/relay-tts/phone-retire", {"epoch": E1}, self.api_headers()))[0], 200)
        self.assertEqual((await self.browser(self.event(E1, 2)))[0], 409)
        self.assertEqual((await self.phone(self.event(E1, 3)))[0], 409)

    async def test_phone_api_authority_and_retire_exact(self):
        self.assertEqual((await self.phone(headers=self.browser_headers()))[0], 403)
        self.assertEqual((await self.phone(headers={"Authorization": "Bearer " + MOUNT}))[0], 401)
        for header in ({"Origin": ORIGIN}, {"Host": "localhost:1234"}, {"X-Forwarded-For": "127.0.0.1"}):
            self.assertEqual((await self.phone(headers={**self.api_headers(), **header}))[0], 403)
        self.assertEqual((await self.post("/relay-tts/phone-retire", {"epoch": E1},
                                         {"Authorization": "Bearer " + MOUNT}))[0], 401)
        self.assertEqual((await self.post("/relay-tts/phone-retire", {"epoch": E1}, self.api_headers()))[0], 200)
        self.assertEqual((await self.phone())[0], 409)
        self.assertEqual((await self.phone(self.event(E2), {**self.api_headers(), "Origin": self.cfg.api_origin}))[0], 200)

    async def test_phone_retire_cancels_active_pc_exact_epoch(self):
        self.delay = True
        pc = asyncio.create_task(self.browser())
        await asyncio.wait_for(self.started.wait(), 1)
        phone = asyncio.create_task(self.phone())
        await asyncio.sleep(.02)
        self.assertEqual((await self.post("/relay-tts/phone-retire", {"epoch": E2}, self.api_headers()))[0], 200)
        self.assertFalse(pc.done())
        status, _, result = await self.post("/relay-tts/phone-retire", {"epoch": E1}, self.api_headers())
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(result)["playback_confirmed"])
        with self.assertRaises((ClientConnectionError, asyncio.CancelledError)):
            await pc
        self.assertEqual((await phone)[0], 409)

    async def test_shared_cache_expiry_and_overflow_are_tombstones(self):
        clock = [0.0]
        gate = Admission()
        cache = SharedPCM(gate, clock=lambda: clock[0])
        calls = []

        class FakeEngine:
            async def status(self):
                return 0
            async def synthesize(self, speech):
                calls.append(speech.event)
                return PCM

        engine = FakeEngine()
        async def send(seq, phone=True):
            speech = Speech("message", "ja", 1.0, "pcm", (E1, seq))
            return await cache.synthesize(speech, phone=phone, engine=engine)
        for seq in range(1, MAX_SHARED_PCM+2):
            self.assertEqual(await send(seq), PCM)
        self.assertEqual(len(cache.entries), MAX_SHARED_PCM)
        with self.assertRaises(Rejected) as old:
            await send(1)
        self.assertEqual(old.exception.status, 409)
        self.assertEqual(await send(MAX_SHARED_PCM+1, phone=False), PCM)
        clock[0] = SHARED_PCM_TTL
        with self.assertRaises(Rejected) as expired:
            await send(MAX_SHARED_PCM+1)
        self.assertEqual(expired.exception.status, 409)
        self.assertEqual(await send(MAX_SHARED_PCM+2), PCM)
        self.assertEqual(len(calls), MAX_SHARED_PCM+2)
        await cache.close()

    async def test_shared_failure_is_not_retried_across_transports(self):
        self.mode = "error"
        self.assertEqual((await self.phone())[0], 503)
        self.mode = "normal"
        self.assertEqual((await self.browser())[0], 409)
        self.assertEqual((await self.phone())[0], 409)
        self.assertEqual((await self.browser(self.event(E1, 2)))[0], 200)
        self.assertEqual(len(self.calls), 2)

    async def test_api_kit_pcm_and_mp3(self):
        status, h, raw = await self.api()
        self.assertEqual((status, h["Content-Type"], raw), (200, "audio/pcm", PCM))
        status, h, raw = await self.api(response_format="mp3", model="relm-ja-111000")
        self.assertEqual((status, h["Content-Type"], h["X-Sample-Rate"], raw), (200, "audio/mpeg", "48000", b"MP3-fake"))
        self.assertEqual(self.mp3_calls, [PCM])

    async def test_wrong_auth_origin_host_forwarded(self):
        for name, val, status in [("Authorization", "Bearer " + API, 401),
                                  ("Origin", "https://example.invalid", 403),
                                  ("Host", "evil.invalid", 403),
                                  ("Sec-Fetch-Site", "cross-site", 403),
                                  ("X-Forwarded-For", "127.0.0.1", 403)]:
            h = self.browser_headers()
            h[name] = val
            self.assertEqual((await self.browser(headers=h))[0], status)
        self.assertEqual(self.calls, [])

    async def test_kit_auth_required(self):
        event = {"model": "tts-1", "voice": "relay", "input": "試験"}
        self.assertEqual((await self.post("/v1/audio/speech", event, {}))[0], 401)
        self.assertEqual(self.calls, [])

    async def test_request_language_length_voice_no_fallback(self):
        for payload in [self.event(text="a" * 401), self.event(text=" "), self.event(language="en"),
                        self.event(language="zh"), {**self.event(), "voice": "yamato"},
                        self.event(sequence=True), self.event(epoch=".." * 16)]:
            self.assertEqual((await self.browser(payload))[0], 400)
        for options in [{"voice": "mio"}, {"model": "cloud"}, {"language": "zh"},
                        {"response_format": "wav"}, {"sample_rate": 48000}, {"speed": False}]:
            self.assertEqual((await self.api(**options))[0], 400)
        self.assertEqual(self.calls, [])

    async def test_400_unicode_accepted(self):
        status, _, _ = await self.browser(self.event(text="あ" * 400))
        self.assertEqual(status, 200)
        self.assertEqual(len(self.calls[0]["text"]), 400)

    async def test_duplicate_request_and_retired_epoch(self):
        self.assertEqual((await self.browser(self.event(E1, 5)))[0], 200)
        self.assertEqual((await self.browser(self.event(E1, 5)))[0], 409)
        self.assertEqual((await self.browser(self.event(E1, 4)))[0], 409)
        self.assertEqual((await self.browser(self.event(E2, 1)))[0], 200)
        self.assertEqual((await self.browser(self.event(E1, 6)))[0], 409)
        self.assertEqual(len(self.calls), 2)

    async def test_exact_authenticated_health_policy(self):
        for key, value in [("voice", "yamato"), ("sample_rate", 16000), ("languages", ["ja", "en"]),
                           ("default_language", "en"), ("precision", "int8"), ("workers", 2),
                           ("threads", 1), ("queue_size", 1), ("capacity", 2), ("in_flight", True)]:
            self.health_mutation = {key: value}
            self.assertEqual((await self.api())[0], 503)
        self.assertEqual(self.calls, [])
        self.health_mutation = {}
        async with self.client.get(self.bridge.make_url("/health"), headers=self.api_headers()) as response:
            value = await response.json()
            self.assertEqual(value["profile"], "relm-ja-111000")
            self.assertFalse(value["playback_confirmed"])

    async def test_no_queue_while_upstream_pending(self):
        self.pending = 1
        self.assertEqual((await self.api())[0], 429)
        self.assertEqual(self.calls, [])
        self.pending = 0
        self.assertEqual((await self.api())[0], 200)

    async def test_invalid_pcm_and_redirect(self):
        for mode in ("redirect", "rate", "mime", "odd", "duration", "big", "encoding"):
            self.mode = mode
            self.assertEqual((await self.api())[0], 502, mode)
        self.mode = "error"
        status, _, body = await self.api()
        self.assertEqual(status, 503)
        self.assertNotIn(b"private upstream", body)
        self.assertFalse(any("unexpected" in item for item in self.calls))

    async def test_explicit_stop_retires_no_queued_audio(self):
        self.delay = True
        active = asyncio.create_task(self.browser(self.event(E1, 1)))
        await asyncio.wait_for(self.started.wait(), 1)
        self.assertEqual((await self.browser(self.event(E1, 1)))[0], 409)
        self.assertEqual((await self.browser(self.event(E1, 2)))[0], 429)
        status, _, body = await self.post("/relay-tts/stop", {"epoch": E1}, self.browser_headers())
        self.assertEqual(status, 200)
        self.assertIn(b"STOP_REQUESTED", body)
        self.assertIn(b'"playback_confirmed": false', body)
        with self.assertRaises((ClientConnectionError, asyncio.CancelledError)):
            await active
        self.assertEqual((await self.browser(self.event(E1, 3)))[0], 409)
        self.assertEqual((await self.browser(self.event(E2, 1)))[0], 429)
        self.assertEqual(len(self.calls), 1)
        self.delay = False
        self.release.set()
        for _ in range(100):
            if not self.pending:
                break
            await asyncio.sleep(.01)
        self.assertEqual((await self.browser(self.event(E2, 2)))[0], 200)
        self.assertEqual(len(self.calls), 2)

    async def test_cancel_event_before_admission_keeps_fresh_same_epoch(self):
        event={"epoch":E1,"sequence":1}
        status,_,body=await self.post("/relay-tts/cancel",event,self.browser_headers())
        self.assertEqual(status,200)
        self.assertIn(b"CANCEL_REQUESTED",body)
        self.assertFalse(json.loads(body)["playback_confirmed"])
        self.assertEqual((await self.browser(self.event(E1,1)))[0],409)
        self.assertEqual(self.calls,[])
        self.assertEqual((await self.browser(self.event(E1,2)))[0],200)

    async def test_exact_cancel_ignores_unrelated_active_then_cancels_matching(self):
        self.delay=True
        task=asyncio.create_task(self.browser(self.event(E1,2)))
        await asyncio.wait_for(self.started.wait(),1)
        for event in [{"epoch":E1,"sequence":1},{"epoch":E2,"sequence":3}]:
            self.assertEqual((await self.post("/relay-tts/cancel",event,self.browser_headers()))[0],200)
            self.assertFalse(task.done())
        self.assertEqual((await self.post("/relay-tts/cancel",{"epoch":E1,"sequence":2},self.browser_headers()))[0],200)
        with self.assertRaises((ClientConnectionError,asyncio.CancelledError)):
            await task
        self.assertEqual((await self.browser(self.event(E1,3)))[0],429)
        self.delay=False
        self.release.set()
        for _ in range(100):
            if not self.pending:
                break
            await asyncio.sleep(.01)
        self.assertEqual((await self.browser(self.event(E1,4)))[0],200)
        self.assertEqual(len(self.calls),2)

    async def test_stop_before_first_event_is_tombstone(self):
        status, _, _ = await self.post("/relay-tts/stop", {"epoch": E1}, self.browser_headers())
        self.assertEqual(status, 200)
        # Idempotent before/after a late first event.
        self.assertEqual((await self.browser(self.event(E1, 1)))[0], 409)
        self.assertEqual((await self.post("/relay-tts/stop", {"epoch": E1}, self.browser_headers()))[0], 200)
        self.assertEqual(self.calls, [])
        self.assertEqual((await self.browser(self.event(E2, 1)))[0], 200)

    async def test_stop_future_epoch_does_not_cancel_active_other_epoch(self):
        self.delay = True
        task = asyncio.create_task(self.browser(self.event(E1, 1)))
        await asyncio.wait_for(self.started.wait(), 1)
        self.assertEqual((await self.post("/relay-tts/stop", {"epoch": E2}, self.browser_headers()))[0], 200)
        self.assertFalse(task.done())
        self.assertEqual((await self.browser(self.event(E2, 1)))[0], 409)
        self.delay = False
        self.release.set()
        self.assertEqual((await task)[0], 200)
        self.assertEqual((await self.browser(self.event(E1, 2)))[0], 200)

    async def test_epoch_tombstone_limit_seals_instead_of_dropping_stop(self):
        gate = Admission()
        for i in range(MAX_EPOCHS):
            gate.stop(f"{i:032x}")
        gate.stop("f" * 32)
        self.assertTrue(gate.browser_sealed)
        with self.assertRaises(Rejected):
            gate.enter(("f" * 32, 1))
        # Legacy private Kit route has no browser epoch; leave it independent.
        rec = gate.enter(None)
        gate.leave(rec)

    async def test_timeout_and_recovery_not_replay(self):
        self.delay = True
        self.assertEqual((await self.browser(self.event(E1, 1)))[0], 504)
        self.assertEqual((await self.browser(self.event(E1, 1)))[0], 409)
        self.assertEqual((await self.browser(self.event(E1, 2)))[0], 429)
        self.delay = False
        self.release.set()
        for _ in range(100):
            if not self.pending:
                break
            await asyncio.sleep(.01)
        self.assertEqual((await self.browser(self.event(E1, 3)))[0], 200)

    async def test_json_duplicate_rejected(self):
        async with self.client.post(self.bridge.make_url("/relay-tts/synthesize"),
            data=b'{"epoch":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","sequence":1,"sequence":2,"text":"x","language":"ja"}',
            headers={**self.browser_headers(), "Content-Type": "application/json"}) as r:
            self.assertEqual(r.status, 400)
        self.assertEqual(self.calls, [])

    def test_no_credential_repr_or_wrong_local_configuration(self):
        self.assertNotIn(UP, repr(self.cfg))
        self.assertNotIn(API, repr(self.cfg))
        self.assertNotIn(MOUNT, repr(self.cfg))
        with self.assertRaises(ValueError):
            BridgeSettings(8765, 8765, UP, API)
        with self.assertRaises(ValueError):
            BridgeSettings(8765, 8081, UP, API, API, ORIGIN)
        with self.assertRaises(ValueError):
            BridgeSettings(8765, 8081, UP, API, MOUNT, "https://other.invalid")


if __name__ == "__main__":
    unittest.main()
