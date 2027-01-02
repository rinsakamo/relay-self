"""Private Studio-to-Chibi readback of exactly one Body-authorized speech.

Only the configured IPv4 loopback bridge and its existing server-held API
credential are used. No browser text, credentials, URL or speaker selection is
forwarded. PCM is not durable Self state, cognition, or playback evidence.
"""
import os
import re
import stat
from dataclasses import dataclass, field

from .state import require

RATE = 24000
MAX_PCM = RATE * 2 * 60
MAX_SPEECH_TEXT = 400
MAX_WAITERS = 8
EVENT_TTL = 150.0
VOICE_PROFILE = "relm-ja-111000"
MAX_SAFE_SEQUENCE = 2**53 - 1
EPOCH = re.compile(r"[0-9a-f]{32}\Z")


def valid_epoch(value):
    return type(value) is str and EPOCH.fullmatch(value) is not None


def valid_sequence(value):
    return type(value) is int and 0 < value <= MAX_SAFE_SEQUENCE


def supported_text(text):
    return (type(text) is str and bool(text.strip()) and len(text) <= MAX_SPEECH_TEXT
            and "\x00" not in text and not any(0xD800 <= ord(c) <= 0xDFFF for c in text))


@dataclass(frozen=True)
class PhoneAudioEvent:
    """An in-process read of a currently admitted viewer's delivered speech."""
    session_id: str
    epoch: str
    sequence: int
    actor: str
    text: str

    def __post_init__(self):
        require(type(self.session_id) is str and bool(self.session_id)
                and valid_epoch(self.epoch) and valid_sequence(self.sequence)
                and type(self.actor) is str and bool(self.actor) and supported_text(self.text),
                "invalid Studio audio event")

    def wire(self):
        # The approved Japanese PC provider emits this same event shape.
        return dict(epoch=self.epoch, sequence=self.sequence, text=self.text, language="ja")

    def matches(self, fields):
        return (self.session_id == fields["session_id"] and self.epoch == fields["epoch"]
                and self.sequence == fields["sequence"])


@dataclass(frozen=True)
class PhoneAudioConfig:
    bridge_port: int
    api_token_file: str

    def __post_init__(self):
        require(type(self.bridge_port) is int and 1024 <= self.bridge_port <= 65535,
                "invalid private Studio audio bridge port")
        require(type(self.api_token_file) is str and bool(self.api_token_file.strip())
                and self.api_token_file == self.api_token_file.strip() and self.api_token_file.isprintable(),
                "invalid private Studio audio token path")

    @classmethod
    def from_config(cls, value):
        require(type(value) is dict and set(value) == {"bridge_port", "api_token_file"},
                "invalid private Studio phone audio configuration")
        return cls(**value)

    def load(self, config, root):
        # Owner-provided local path only; secrets must not enter Self backup.
        path = config.resolve().parent / self.api_token_file
        actual = path.resolve(strict=True)
        require(not actual.is_relative_to(root.resolve()) and not path.is_symlink(),
                "Studio audio credential must be separate from Self")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077
                    and info.st_size <= 514, "Studio audio credential must be a private local file")
            raw = stream.read(515)
        try:
            token = raw.decode("ascii").rstrip("\r\n")
        except UnicodeError:
            raise ValueError("invalid private Studio audio credential") from None
        # Import only for explicit phone-audio opt in, prior to listeners.
        try:
            import aiohttp  # noqa: F401
        except ImportError:
            raise ValueError("Studio audio requires the Console aiohttp dependency") from None
        return PhoneAudioBridge(self.bridge_port, token)


class AudioUnavailable(Exception):
    def __init__(self, status=503):
        self.status = status
        super().__init__("private Studio audio unavailable")


@dataclass
class PhoneAudioBridge:
    port: int
    token: str = field(repr=False)
    timeout: float = 65.0
    _waiters: int = field(init=False, default=0)
    _retired: set = field(init=False, default_factory=set, repr=False)

    def __post_init__(self):
        require(type(self.port) is int and 1024 <= self.port <= 65535
                and type(self.token) is str and 32 <= len(self.token) <= 512
                and all(33 <= ord(c) <= 126 for c in self.token)
                and type(self.timeout) in (int, float) and 0 < self.timeout <= 65,
                "invalid private Studio audio bridge")

    def _headers(self):
        return {"Authorization": "Bearer " + self.token, "Accept-Encoding": "identity"}

    def _url(self, route):
        return f"http://127.0.0.1:{self.port}/relay-tts/{route}"

    async def synthesize(self, event):
        import aiohttp

        if type(event) is not PhoneAudioEvent or event.epoch in self._retired:
            raise AudioUnavailable(409)
        if self._waiters >= MAX_WAITERS:
            raise AudioUnavailable(429)
        self._waiters += 1
        try:
            async with aiohttp.ClientSession(trust_env=False, auto_decompress=False,
                                             timeout=aiohttp.ClientTimeout(total=self.timeout)) as client:
                async with client.post(self._url("phone-synthesize"), json=event.wire(),
                                       headers=self._headers(), allow_redirects=False) as response:
                    if response.status != 200:
                        raise AudioUnavailable(response.status if response.status in (409, 429, 503, 504) else 502)
                    headers = response.headers
                    expected = {"Content-Type": "application/octet-stream", "X-Sample-Rate": str(RATE),
                                "X-Relay-Epoch": event.epoch, "X-Relay-Sequence": str(event.sequence),
                                "X-Relay-Voice-Profile": VOICE_PROFILE}
                    if (any(headers.getall(k, []) != [value] for k, value in expected.items())
                            or headers.getall("Content-Encoding", []) not in ([], ["identity"])
                            or len(headers.getall("Content-Length", [])) > 1
                            or response.content_length is not None and not 0 < response.content_length <= MAX_PCM):
                        raise AudioUnavailable(502)
                    raw = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        raw.extend(chunk)
                        if len(raw) > MAX_PCM:
                            raise AudioUnavailable(502)
                    if (not raw or len(raw) % 2
                            or response.content_length is not None and len(raw) != response.content_length):
                        raise AudioUnavailable(502)
                    if event.epoch in self._retired:
                        raise AudioUnavailable(409)
                    return bytes(raw)
        except TimeoutError:
            raise AudioUnavailable(504) from None
        except (aiohttp.ClientError, OSError, ValueError):
            raise AudioUnavailable(503) from None
        finally:
            self._waiters -= 1

    async def retire(self, epoch):
        """Studio shutdown only, never an individual browser's mute/logout.

        Immediately tombstone issuance locally. Upstream acknowledgement is
        not acoustic playback proof. One bounded attempt, no retries.
        """
        import aiohttp

        if not valid_epoch(epoch) or epoch in self._retired:
            return
        self._retired.add(epoch)
        try:
            async with aiohttp.ClientSession(trust_env=False, auto_decompress=False,
                                             timeout=aiohttp.ClientTimeout(total=3)) as client:
                async with client.post(self._url("phone-retire"), json={"epoch": epoch},
                                       headers=self._headers(), allow_redirects=False):
                    pass
        except (TimeoutError, aiohttp.ClientError, OSError):
            pass
