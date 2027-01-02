"""Private local Chibi speech transport. No Self/renderer or device authority.

An external, explicitly prepared ChibiTinyEngine supplies PCM. This adapter
never selects another voice/model or claims sound was heard. All network
destinations are fixed IPv4 loopback. Browser requests must enter via a trusted
same-origin private host that injects a server-held mount bearer.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import json
import math
import re
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

from aiohttp import ClientSession, ClientTimeout, web

LOOPBACK = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}
FORWARDED = {"Forwarded", "X-Forwarded-For", "X-Forwarded-Host", "X-Real-IP",
             "CF-Connecting-IP", "X-Forwarded-Proto", "X-Original-URL"}
MAX_TEXT = 400
RATE = 24000
MAX_SECONDS = 60
MAX_PCM = RATE * 2 * MAX_SECONDS
MAX_SHARED_PCM = 4
SHARED_PCM_TTL = 90.0
MAX_EVENT_WAITERS = 16
MAX_EPOCH_EVENTS = 4096
EVENT_REQUEST_TIMEOUT = 65.0
MAX_MP3 = 16 * 1024 * 1024
EPOCH = re.compile(r"[0-9a-f]{32}\Z")
MAX_EPOCHS = 1024
MAX_SAFE_SEQUENCE = 2**53 - 1
APPROVED_PROFILE_SHA = "4447e598d1d79636c3732fa5534846f84a21c8c9fae029393f5f21ef1c76787a"


class Rejected(Exception):
    def __init__(self, status: int, reason: str):
        self.status = status
        self.reason = reason
        super().__init__(reason)


def _token(value: str) -> bool:
    return (type(value) is str and 32 <= len(value) <= 512
            and all(33 <= ord(c) <= 126 for c in value))


def _port(value: int) -> bool:
    return type(value) is int and 1024 <= value <= 65535


def _origin(value: str, hostname: str) -> bool:
    pattern = re.fullmatch(r"http://" + re.escape(hostname) + r":([1-9][0-9]{0,4})", value)
    return bool(pattern and _port(int(pattern[1])))


@dataclass(frozen=True, slots=True)
class BridgeSettings:
    upstream_port: int
    api_port: int
    upstream_token: str = field(repr=False)
    api_token: str = field(repr=False)
    mount_token: str | None = field(default=None, repr=False)
    renderer_origin: str | None = None
    synthesis_timeout: float = 65.0
    health_timeout: float = 3.0

    def __post_init__(self):
        if not _port(self.upstream_port) or not _port(self.api_port) or self.api_port == self.upstream_port:
            raise ValueError("Choose distinct local ports")
        if not _token(self.upstream_token) or not _token(self.api_token):
            raise ValueError("Private service tokens required")
        tokens = [self.upstream_token, self.api_token]
        if self.renderer_origin is not None:
            if not _origin(self.renderer_origin, "localhost") or not _token(self.mount_token):
                raise ValueError("Expected distinct private localhost browser mount")
            browser_port = int(self.renderer_origin.rsplit(":", 1)[1])
            if browser_port in (self.api_port, self.upstream_port):
                raise ValueError("Browser mount must be a distinct private origin")
            tokens.append(self.mount_token)
        elif self.mount_token is not None:
            raise ValueError("A mount token without owner-configured origin is invalid")
        if len(set(tokens)) != len(tokens):
            raise ValueError("Use isolated credentials")
        if not 0 < self.synthesis_timeout <= 65 or not 0 < self.health_timeout <= 10:
            raise ValueError("Invalid timeout")

    @property
    def upstream(self):
        return f"http://127.0.0.1:{self.upstream_port}"

    @property
    def api_origin(self):
        return f"http://127.0.0.1:{self.api_port}"


def _json_unique(raw: bytes) -> dict:
    def pairs(rows):
        result = {}
        for k, v in rows:
            if k in result:
                raise ValueError("Duplicate field")
            result[k] = v
        return result
    def no_constants(_):
        raise ValueError("Invalid JSON number")
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=no_constants)
    if not isinstance(value, dict):
        raise ValueError("Expected JSON object")
    return value


def _event_id(epoch, sequence):
    if not isinstance(epoch, str) or not EPOCH.fullmatch(epoch):
        raise Rejected(400, "invalid_event")
    if type(sequence) is not int or not 0 < sequence <= MAX_SAFE_SEQUENCE:
        raise Rejected(400, "invalid_event")
    return epoch, sequence


def _text(value):
    if (not isinstance(value, str) or not value.strip() or len(value) > MAX_TEXT
            or "\x00" in value or any(0xD800 <= ord(c) <= 0xDFFF for c in value)):
        raise Rejected(400, "invalid_text")
    return value


@dataclass(frozen=True, slots=True)
class Speech:
    text: str
    language: str
    speed: float
    response_format: str
    event: tuple[str, int] | None = None

    def wire(self, voice):
        return {"text": self.text, "voice": voice, "model": "chibi-tts",
                "language": self.language, "speed": self.speed, "response_format": "pcm"}


def parse_speech(obj, profile, browser: bool) -> Speech:
    if browser:
        if set(obj) != {"epoch", "sequence", "text", "language"}:
            raise Rejected(400, "invalid_event")
        event = _event_id(obj["epoch"], obj["sequence"])
        text = _text(obj["text"])
        language = obj["language"]
        speed = 1.0
        output = "pcm"
    else:
        event = None
        if set(obj) - {"model", "voice", "input", "speed", "response_format", "sample_rate", "language"}:
            raise Rejected(400, "invalid_request")
        if obj.get("voice") != profile.voice or obj.get("model") not in profile.aliases:
            raise Rejected(400, "voice_unavailable")
        text = _text(obj.get("input"))
        language = obj.get("language", profile.language)
        speed = obj.get("speed", 1)
        output = obj.get("response_format", "mp3")
        if type(speed) not in (int, float) or not .5 <= speed <= 2 or not math.isfinite(speed):
            raise Rejected(400, "invalid_speed")
        if output not in ("pcm", "mp3"):
            raise Rejected(400, "unsupported_format")
        required_rate = RATE if output == "pcm" else 48000
        sr = obj.get("sample_rate", required_rate)
        if type(sr) is not int or sr != required_rate:
            raise Rejected(400, "unsupported_rate")
    if language != profile.language:
        raise Rejected(400, "language_unavailable")
    return Speech(text, language, float(speed), output, event)


def _authorise(request, settings, browser: bool):
    if request.remote not in LOOPBACK or any(h in request.headers for h in FORWARDED):
        raise Rejected(403, "local_only")
    if request.headers.get("Sec-Fetch-Site") == "cross-site":
        raise Rejected(403, "local_only")
    if browser:
        if settings.renderer_origin is None:
            raise Rejected(404, "mount_unavailable")
        expect = settings.renderer_origin
        token = settings.mount_token
        # This origin/Host is provided by the trusted same-origin private
        # host. A server-created bearer is never returned to the browser.
        if request.headers.get("Origin") != expect:
            raise Rejected(403, "origin")
    else:
        expect = settings.api_origin
        token = settings.api_token
        if request.headers.get("Origin") not in (None, expect):
            raise Rejected(403, "origin")
    if request.headers.get("Host") != expect.removeprefix("http://"):
        raise Rejected(403, "host")
    if any(len(request.headers.getall(h, [])) > 1 for h in ("Authorization", "Host", "Origin")):
        raise Rejected(403, "ambiguous_headers")
    supplied = request.headers.get("Authorization", "").encode("utf-8")
    if not hmac.compare_digest(supplied, ("Bearer " + token).encode("ascii")):
        raise Rejected(401, "auth")


class Admission:
    """Single engine ownership shared by event scheduler and legacy Kit calls."""

    def __init__(self):
        self.current_epoch: str | None = None
        self.high = 0
        self.retired: set[str] = set()
        self.cancelled_high: dict[str, int] = {}
        self.active: tuple[tuple[str, int] | None, asyncio.Task] | None = None
        self.upstream_uncertain = False
        self.browser_sealed = False

    def enter(self, event):
        if event is not None:
            epoch, sequence = event
            if self.browser_sealed:
                raise Rejected(503, "session_limit")
            if (epoch in self.retired or sequence <= self.cancelled_high.get(epoch, 0)
                    or (epoch == self.current_epoch and sequence <= self.high)):
                raise Rejected(409, "duplicate_or_retired")
        if self.active is not None:
            raise Rejected(429, "busy")
        if event is not None:
            if epoch != self.current_epoch:
                if len(self.retired) >= MAX_EPOCHS:
                    self.browser_sealed = True
                    raise Rejected(503, "session_limit")
                if self.current_epoch is not None:
                    self.retired.add(self.current_epoch)
                self.current_epoch, self.high = epoch, self.cancelled_high.pop(epoch, 0)
            self.high = sequence
        record = (event, asyncio.current_task())
        self.active = record
        return record

    def leave(self, record):
        if self.active is record:
            self.active = None

    def cancel_event(self, event):
        # An AbortSignal can beat the first HTTP request to admission. Retain
        # the highest cancelled sequence without cancelling another utterance
        # or forbidding a later fresh event in the same live epoch.
        epoch, sequence = event
        if epoch not in self.retired and not self.browser_sealed:
            if epoch == self.current_epoch:
                self.high = max(self.high, sequence)
            elif epoch in self.cancelled_high or len(self.cancelled_high) < MAX_EPOCHS:
                self.cancelled_high[epoch] = max(self.cancelled_high.get(epoch, 0), sequence)
            else:
                self.browser_sealed = True
        if self.active is not None and self.active[0] == event:
            self.upstream_uncertain = True
            self.active[1].cancel()

    def stop(self, epoch):
        # An owner STOP may arrive before the first event body is read.
        # Tombstone that exact epoch even if we have not admitted it yet.
        # At bounded storage exhaustion, seal future browser admission rather
        # than drop a STOP. Other active epochs/Kit calls are not cancelled.
        if epoch not in self.retired:
            if len(self.retired) >= MAX_EPOCHS:
                self.browser_sealed = True
            else:
                self.retired.add(epoch)
        self.cancelled_high.pop(epoch, None)
        if epoch == self.current_epoch:
            self.current_epoch, self.high = None, 0
        if self.active is not None and self.active[0] and self.active[0][0] == epoch:
            self.upstream_uncertain = True
            self.active[1].cancel()


@dataclass(slots=True)
class _SharedPCM:
    speech: Speech
    pc_used: bool
    ready: asyncio.Future
    task: asyncio.Task | None = None
    expires: float | None = None
    waiters: int = 0


class SharedPCM:
    """One engine, ordered PC cursor and bounded exact-event tombstones.

    Trusted Studio serves multiple viewers, so phone events have no shared
    cursor; each viewer's freshness is enforced by Studio. Phone traffic never
    advances the PC cursor. Cross-sink contention uses bounded waiting slots.
    """

    def __init__(self, gate, *, clock=None, request_timeout=EVENT_REQUEST_TIMEOUT):
        self.gate = gate
        self.entries = OrderedDict()
        self.pending = {}
        self.seen = set()
        self.future_cancels = set()
        self.clock = clock
        self.request_timeout = request_timeout

    def _now(self):
        return self.clock() if self.clock is not None else asyncio.get_running_loop().time()

    def _prune(self):
        stamp = self._now()
        for event, entry in tuple(self.entries.items()):
            if (event[0] != self.gate.current_epoch or event[0] in self.gate.retired
                    or entry.expires is not None and stamp >= entry.expires):
                self.entries.pop(event, None)
        completed = sorted((event for event, entry in self.entries.items() if entry.expires is not None),
                           key=lambda event: self.entries[event].expires)
        for event in completed[:-MAX_SHARED_PCM]:
            self.entries.pop(event, None)

    def _discard(self, event):
        entry = self.entries.pop(event, None)
        if entry is not None and not entry.task.done():
            entry.task.cancel()

    def cancel_event(self, event):
        self._discard(event)
        epoch, _ = event
        if epoch not in self.gate.retired:
            target = self.seen if epoch == self.gate.current_epoch else self.future_cancels
            if len(target) >= MAX_EPOCH_EVENTS and event not in target:
                self.gate.browser_sealed = True
            else:
                target.add(event)
        if self.gate.active is not None and self.gate.active[0] == event:
            self.gate.upstream_uncertain = True
            self.gate.active[1].cancel()

    def stop(self, epoch):
        for event in tuple(self.entries):
            if event[0] == epoch:
                self._discard(event)
        self.future_cancels = {event for event in self.future_cancels if event[0] != epoch}
        self.gate.stop(epoch)

    def _check_epoch(self, event):
        epoch, _ = event
        if self.gate.browser_sealed:
            raise Rejected(503, "session_limit")
        if epoch in self.gate.retired or event in self.future_cancels:
            raise Rejected(409, "duplicate_or_retired")

    def _switch_epoch(self, epoch):
        if epoch == self.gate.current_epoch:
            return
        if self.gate.active is not None or self.pending:
            raise Rejected(429, "busy")
        if len(self.gate.retired) >= MAX_EPOCHS:
            self.gate.browser_sealed = True
            raise Rejected(503, "session_limit")
        if self.gate.current_epoch is not None:
            self.gate.retired.add(self.gate.current_epoch)
        self.gate.current_epoch = epoch
        self.gate.high = 0
        self.seen = {event for event in self.future_cancels if event[0] == epoch}
        self.future_cancels.difference_update(self.seen)
        self._prune()

    def _promote(self):
        if self.gate.active is not None:
            return
        # PC gets the next engine slot once its valid request is queued.
        for phone in (False, True):
            entry = self.pending.pop(phone, None)
            if entry is None or entry.task.done() or entry.task.cancelling():
                continue
            event = entry.speech.event
            if self.entries.get(event) is entry and event[0] == self.gate.current_epoch:
                self.gate.active = (event, entry.task)
                entry.ready.set_result(None)
                return

    async def _work(self, entry, engine, deadline):
        dispatched = False
        try:
            async with asyncio.timeout_at(deadline):
                await entry.ready
                if asyncio.get_running_loop().time() >= deadline:
                    raise TimeoutError
                if await engine.status() != 0:
                    self.gate.upstream_uncertain = True
                    raise Rejected(429, "upstream_busy")
                self.gate.upstream_uncertain = False
                if asyncio.get_running_loop().time() >= deadline:
                    raise TimeoutError
                dispatched = True
                audio = await engine.synthesize(entry.speech)
                if type(audio) is not bytes or not 0 < len(audio) <= MAX_PCM or len(audio) % 2:
                    raise Rejected(502, "invalid_pcm")
                entry.expires = self._now() + SHARED_PCM_TTL
                return audio
        except BaseException:
            if dispatched:
                self.gate.upstream_uncertain = True
            raise

    def _finished(self, event, entry, task):
        record = self.gate.active
        if record is not None and record[1] is task:
            self.gate.leave(record)
        for phone in (False, True):
            if self.pending.get(phone) is entry:
                self.pending.pop(phone)
        if task.cancelled() or task.exception() is not None:
            if self.entries.get(event) is entry:
                self.entries.pop(event, None)
        self._prune()
        self._promote()

    async def synthesize(self, speech, *, phone, engine):
        event = speech.event
        epoch, sequence = event
        self._prune()
        self._check_epoch(event)
        entry = self.entries.get(event)
        if entry is not None:
            if entry.speech != speech:
                raise Rejected(409, "event_conflict")
            if not phone and (entry.pc_used or sequence <= self.gate.high):
                raise Rejected(409, "duplicate_or_retired")
            if entry.waiters >= MAX_EVENT_WAITERS:
                raise Rejected(429, "busy")
            if not phone:
                entry.pc_used = True
                self.gate.high = sequence
                # A PC joining a queued phone event upgrades its priority.
                if self.pending.get(True) is entry and False not in self.pending:
                    self.pending.pop(True)
                    self.pending[False] = entry
        else:
            self._switch_epoch(epoch)
            if event in self.seen or (not phone and sequence <= self.gate.high):
                raise Rejected(409, "duplicate_or_retired")
            active = self.gate.active
            if active is not None:
                current = self.entries.get(active[0])
                if current is None or (not phone and current.pc_used) or phone in self.pending:
                    raise Rejected(429, "busy")
            if len(self.seen) >= MAX_EPOCH_EVENTS:
                self.gate.browser_sealed = True
                raise Rejected(503, "session_limit")
            self.seen.add(event)
            if not phone:
                self.gate.high = sequence
            loop = asyncio.get_running_loop()
            entry = _SharedPCM(speech, pc_used=not phone, ready=loop.create_future())
            task = asyncio.create_task(self._work(entry, engine, loop.time()+self.request_timeout))
            entry.task = task
            self.entries[event] = entry
            self.pending[phone] = entry
            task.add_done_callback(lambda done: self._finished(event, entry, done))
            self._promote()
        entry.waiters += 1
        try:
            result = await asyncio.shield(entry.task)
            self._prune()
            if self.gate.browser_sealed or self.entries.get(event) is not entry:
                raise Rejected(409, "duplicate_or_retired")
            return result
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                if not phone:
                    self.cancel_event(event)
                raise
            if phone:
                raise Rejected(409, "duplicate_or_retired") from None
            raise
        finally:
            entry.waiters -= 1

    async def close(self):
        tasks = {entry.task for entry in self.entries.values() if not entry.task.done()}
        if self.gate.active is not None and self.gate.active[0] is not None:
            tasks.add(self.gate.active[1])
        self.entries.clear()
        self.pending.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


class EngineHTTP:
    """Verified wire, no redirects, no ambient proxy. Local CPU engine may be
    busy after an interrupted request: authenticated in_flight is authoritative.
    """
    def __init__(self, session, settings, profile):
        self.session = session
        self.settings = settings
        self.profile = profile
        self.headers = {"Authorization": "Bearer " + settings.upstream_token,
                        "Accept-Encoding": "identity"}

    async def status(self):
        async with self.session.get(
            self.settings.upstream + "/health", headers=self.headers, allow_redirects=False,
            timeout=ClientTimeout(total=self.settings.health_timeout)
        ) as resp:
            if resp.status != 200 or resp.content_type != "application/json":
                raise Rejected(503, "upstream_profile_unavailable")
            raw = bytearray()
            async for chunk in resp.content.iter_chunked(4096):
                raw.extend(chunk)
                if len(raw) > 8192:
                    raise Rejected(503, "upstream_profile_unavailable")
            try:
                health = _json_unique(raw)
            except (ValueError, UnicodeError, json.JSONDecodeError):
                raise Rejected(503, "upstream_profile_unavailable") from None
        expected = {"status": "ok", "voice": self.profile.voice,
                    "precision": "fp32", "sample_rate": RATE,
                    "languages": [self.profile.language], "default_language": self.profile.language,
                    "workers": self.profile.workers, "threads": self.profile.threads,
                    "queue_size": self.profile.queue_size, "capacity": self.profile.capacity}
        for k, v in expected.items():
            if type(health.get(k)) is not type(v) or health[k] != v:
                raise Rejected(503, "upstream_profile_mismatch")
        pending = health.get("in_flight")
        if type(pending) is not int or not 0 <= pending <= self.profile.capacity:
            raise Rejected(503, "upstream_profile_mismatch")
        return pending

    async def synthesize(self, speech):
        async with self.session.post(
            self.settings.upstream + "/synthesize", json=speech.wire(self.profile.voice),
            headers=self.headers, allow_redirects=False,
            timeout=ClientTimeout(total=self.settings.synthesis_timeout)
        ) as resp:
            if resp.status != 200:
                raise Rejected(resp.status if resp.status in (400, 422, 429, 503, 504) else 502,
                               "upstream_rejected")
            if (resp.content_type != "application/octet-stream"
                    or resp.headers.get("X-Sample-Rate") != str(RATE)
                    or resp.headers.get("Content-Encoding") not in (None, "identity")):
                raise Rejected(502, "invalid_pcm")
            if resp.content_length is not None and not 0 < resp.content_length <= MAX_PCM:
                raise Rejected(502, "invalid_pcm")
            data = bytearray()
            async for chunk in resp.content.iter_chunked(65536):
                data.extend(chunk)
                if len(data) > MAX_PCM:
                    raise Rejected(502, "invalid_pcm")
            if not data or len(data) % 2:
                raise Rejected(502, "invalid_pcm")
            seconds = len(data) / (2 * RATE)
            reported = resp.headers.get("X-Audio-Seconds")
            try:
                duration = float(reported) if reported is not None else seconds
            except ValueError:
                raise Rejected(502, "invalid_pcm") from None
            if not math.isfinite(duration) or abs(seconds - duration) > .001:
                raise Rejected(502, "invalid_pcm")
            return bytes(data)


async def pcm_to_mp3(pcm):
    # Preserve the E1 Kit buffer compatibility; this is not a cloud TTS.
    process = await asyncio.create_subprocess_exec(
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
        "-f", "s16le", "-ar", str(RATE), "-ac", "1", "-i", "pipe:0",
        "-ar", "48000", "-ac", "1", "-codec:a", "libmp3lame", "-b:a", "128k",
        "-f", "mp3", "pipe:1", stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        async with asyncio.timeout(10):
            data, _ = await process.communicate(pcm)
    except BaseException:
        if process.returncode is None:
            process.kill()
            await process.wait()
        raise
    if process.returncode or not data or len(data) > MAX_MP3:
        raise Rejected(502, "local_conversion_failed")
    return data


def make_app(settings: BridgeSettings, profile, *, convert=pcm_to_mp3):
    if (profile.sample_rate != RATE or profile.language not in ("ja", "en", "zh")
            or (profile.workers, profile.threads, profile.queue_size, profile.capacity) != (1, 2, 0, 1)):
        raise ValueError("Expected an explicitly selected light single-voice profile")
    app = web.Application(client_max_size=16384)
    gate = Admission()
    shared = SharedPCM(gate)
    engine_key = web.AppKey("engine", EngineHTTP)

    async def lifespan(app):
        async with ClientSession(trust_env=False, auto_decompress=False,
                                 timeout=ClientTimeout(total=settings.synthesis_timeout)) as client:
            app[engine_key] = EngineHTTP(client, settings, profile)
            try:
                yield
            finally:
                await shared.close()

    app.cleanup_ctx.append(lifespan)

    def fail(status, reason):
        # Never send upstream text, private paths, credential or vendor diagnostics.
        return web.json_response({"error": reason}, status=status, headers={"Cache-Control": "no-store"})

    async def read_obj(request):
        if request.content_type != "application/json":
            raise Rejected(415, "json_required")
        try:
            async with asyncio.timeout(5):
                raw = await request.read()
                return _json_unique(raw)
        except (ValueError, UnicodeError, RecursionError, TimeoutError, web.HTTPRequestEntityTooLarge):
            raise Rejected(400, "invalid_request") from None

    async def health(request):
        try:
            _authorise(request, settings, False)
            pending = await request.app[engine_key].status()
            if pending == 0 and gate.active is None:
                gate.upstream_uncertain = False
            return web.json_response({"status": "ok", "profile": profile.profile_id,
                                      "voice": profile.voice, "language": profile.language,
                                      "sample_rate": RATE, "upstream_in_flight": pending,
                                      "local_busy": gate.active is not None,
                                      "browser_sealed": gate.browser_sealed,
                                      "upstream_uncertain": gate.upstream_uncertain,
                                      "playback_confirmed": False},
                                     headers={"Cache-Control": "no-store"})
        except Rejected as exc:
            return fail(exc.status, exc.reason)
        except (TimeoutError, OSError):
            return fail(503, "upstream_unavailable")
        except Exception:
            return fail(503, "upstream_unavailable")

    async def speech(request):
        browser = request.path == "/relay-tts/synthesize"
        phone = request.path == "/relay-tts/phone-synthesize"
        record = None
        dispatched = False
        try:
            _authorise(request, settings, browser)
            if phone and request.query_string:
                raise Rejected(400, "invalid_event")
            obj = await read_obj(request)
            selected = parse_speech(obj, profile, browser or phone)
            engine = request.app[engine_key]
            if selected.event is not None:
                audio = await shared.synthesize(selected, phone=phone, engine=engine)
            else:
                record = gate.enter(None)
                if await engine.status() != 0:
                    # No submit while a cancelled or other upstream job has not retired.
                    gate.upstream_uncertain = True
                    raise Rejected(429, "upstream_busy")
                gate.upstream_uncertain = False
                dispatched = True
                audio = await engine.synthesize(selected)
            # A successful synthesized clip is not playback; correlation belongs to E4.
            if selected.response_format == "mp3":
                audio = await convert(audio)
                if not isinstance(audio, bytes) or not 0 < len(audio) <= MAX_MP3:
                    raise Rejected(502, "local_conversion_failed")
            headers = {"X-Sample-Rate": "24000" if selected.response_format == "pcm" else "48000",
                       "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                       "X-Relay-Voice-Profile": profile.profile_id}
            if selected.event is not None:
                headers["X-Relay-Epoch"], seq = selected.event
                headers["X-Relay-Sequence"] = str(seq)
            mime = ("application/octet-stream" if browser or phone else "audio/pcm") if selected.response_format == "pcm" else "audio/mpeg"
            return web.Response(body=audio, content_type=mime, headers=headers)
        except Rejected as exc:
            if dispatched:
                gate.upstream_uncertain = True
            return fail(exc.status, exc.reason)
        except TimeoutError:
            if dispatched:
                gate.upstream_uncertain = True
            return fail(504, "synthesis_timeout")
        except asyncio.CancelledError:
            if dispatched:
                gate.upstream_uncertain = True
            raise
        except Exception:
            if dispatched:
                gate.upstream_uncertain = True
            return fail(502, "local_synthesis_failed")
        finally:
            if record is not None:
                gate.leave(record)

    async def stop(request):
        try:
            server_retire = request.path == "/relay-tts/phone-retire"
            _authorise(request, settings, not server_retire)
            if server_retire and request.query_string:
                raise Rejected(400, "invalid_event")
            obj = await read_obj(request)
            if request.path == "/relay-tts/cancel":
                if set(obj) != {"epoch", "sequence"}:
                    raise Rejected(400, "invalid_event")
                shared.cancel_event(_event_id(obj["epoch"], obj["sequence"]))
                disposition = "CANCEL_REQUESTED"
            else:
                if set(obj) != {"epoch"} or not isinstance(obj["epoch"], str) or not EPOCH.fullmatch(obj["epoch"]):
                    raise Rejected(400, "invalid_event")
                shared.stop(obj["epoch"])
                disposition = "STOP_REQUESTED"
            # This is a transport cancellation, not an audio-device stop receipt.
            try:
                idle = (await request.app[engine_key].status()) == 0
            except Exception:
                idle = False
            if idle and gate.active is None:
                gate.upstream_uncertain = False
            return web.json_response({"status": disposition, "upstream_idle": idle,
                                      "playback_confirmed": False}, headers={"Cache-Control": "no-store"})
        except Rejected as exc:
            return fail(exc.status, exc.reason)

    app.router.add_get("/health", health)
    app.router.add_post("/v1/audio/speech", speech)
    app.router.add_post("/relay-tts/synthesize", speech)
    app.router.add_post("/relay-tts/phone-synthesize", speech)
    app.router.add_post("/relay-tts/stop", stop)
    app.router.add_post("/relay-tts/phone-retire", stop)
    app.router.add_post("/relay-tts/cancel", stop)
    return app


def _read_token(path: Path):
    # Tokens are operator-created private files, not config or client content.
    if path.is_symlink() or not path.is_file():
        raise ValueError("Expected a private token file")
    if path.stat().st_mode & 0o077:
        raise ValueError("Token file must be private (mode 0600)")
    token = path.read_text(encoding="ascii").rstrip("\r\n")
    if not _token(token):
        raise ValueError("Invalid private token")
    return token


def main(argv=None):
    from voice_profile import VoiceProfile

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--profile", type=Path, required=True)
    p.add_argument("--voice-dir", type=Path, required=True)
    p.add_argument("--upstream-port", type=int, required=True)
    p.add_argument("--api-port", type=int, required=True)
    p.add_argument("--upstream-token-file", type=Path, required=True)
    p.add_argument("--api-token-file", type=Path, required=True)
    p.add_argument("--renderer-origin")
    p.add_argument("--mount-token-file", type=Path)
    p.add_argument("--serve", action="store_true", help="Explicitly start loopback bridge after voice verification")
    a = p.parse_args(argv)
    if a.profile.is_symlink() or not a.profile.is_file() or a.profile.stat().st_size > 8192:
        raise ValueError("Expected the owner-approved local profile file")
    if hashlib.sha256(a.profile.read_bytes()).hexdigest() != APPROVED_PROFILE_SHA:
        raise ValueError("Voice profile is not the approved ReLM Japanese profile")
    profile = VoiceProfile.load(a.profile)
    profile.verify_voice(a.voice_dir)
    settings = BridgeSettings(a.upstream_port, a.api_port, _read_token(a.upstream_token_file),
                              _read_token(a.api_token_file),
                              _read_token(a.mount_token_file) if a.mount_token_file else None,
                              a.renderer_origin)
    if not a.serve:
        print("Local voice and private bridge configuration verified; no service started.")
        return
    web.run_app(make_app(settings, profile), host="127.0.0.1", port=settings.api_port,
                handler_cancellation=True, access_log=None, print=None, shutdown_timeout=20)


if __name__ == "__main__":
    main()
