"""Immutable local Chibi voice admission; never installs or runs an engine."""
import json
import re
import shutil
import stat
from dataclasses import dataclass
from hashlib import sha256
from math import isfinite
from pathlib import Path

_CONFIG = "config.json"
_MODEL = "model.safetensors"
_MANIFEST = "voice.json"
_YOMI = (_CONFIG, _MODEL, "words.tsv")
_FIELDS = frozenset({
    "profile_id", "engine_revision", "trainer_revision", "step", "voices", "voice",
    "name", "aliases", "language", "sample_rate", "phase_noise",
    "config_bytes", "config_sha256", "model_bytes", "model_sha256",
    "workers", "threads", "queue_size",
})


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _bad_constant(_):
    raise ValueError("nonfinite JSON constant")


def _json(path):
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_object,
                      parse_constant=_bad_constant)
    if type(data) is not dict:
        raise ValueError("JSON object required")
    return data


def _name(value):
    return type(value) is str and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", value))


def _integer(value, minimum, maximum):
    return type(value) is int and minimum <= value <= maximum


def _digest(value, length):
    return type(value) is str and bool(re.fullmatch(r"[0-9a-f]{" + str(length) + r"}", value))


def _path(path):
    # absolute() deliberately does not canonicalize through symbolic links.
    value = Path(path).absolute()
    if ".." in value.parts:
        raise ValueError("path traversal is not permitted")
    for node in (*reversed(value.parents), value):
        if node.is_symlink():
            raise ValueError("symbolic links are not accepted")
    return value


def _regular(path):
    path = _path(path)
    if not path.exists() or not stat.S_ISREG(path.stat().st_mode):
        raise ValueError("regular local file required")
    return path


def _folder(path):
    path = _path(path)
    if not path.is_dir():
        raise ValueError("explicit local directory required")
    return path


def _verify(path, size, digest):
    path = _regular(path)
    if path.stat().st_size != size:
        raise ValueError(f"{path.name}: size mismatch")
    with path.open("rb") as stream:
        actual = sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            actual.update(block)
    if actual.hexdigest() != digest:
        raise ValueError(f"{path.name}: hash mismatch")


@dataclass(frozen=True, slots=True)
class VoiceProfile:
    profile_id: str
    engine_revision: str
    trainer_revision: str
    step: int
    voices: tuple[str, ...]
    voice: str
    name: str
    aliases: tuple[str, ...]
    language: str
    sample_rate: int
    phase_noise: float
    config_bytes: int
    config_sha256: str
    model_bytes: int
    model_sha256: str
    workers: int
    threads: int
    queue_size: int

    def __post_init__(self):
        if (
            not _name(self.profile_id) or not _digest(self.engine_revision, 40)
            or not _digest(self.trainer_revision, 40) or not _integer(self.step, 1, 2**31 - 1)
            or type(self.voices) is not tuple or not self.voices
            or not all(_name(v) for v in self.voices)
            or len(set(self.voices)) != len(self.voices) or self.voice not in self.voices
            or type(self.name) is not str or not self.name.strip()
            or len(self.name) > 64 or any(ord(c) < 32 for c in self.name)
            or type(self.aliases) is not tuple or not self.aliases
            or not all(_name(a) for a in self.aliases) or len(set(self.aliases)) != len(self.aliases)
            or set(self.aliases) & (set(self.voices) - {self.voice})
            or self.language != "ja" or self.sample_rate != 24000
            or type(self.sample_rate) is not int or type(self.phase_noise) not in (int, float)
            or not isfinite(self.phase_noise) or not 0 <= self.phase_noise <= 2
            or not _integer(self.config_bytes, 1, 1024 * 1024)
            or not _integer(self.model_bytes, 1, 2**31 - 1)
            or not _digest(self.config_sha256, 64) or not _digest(self.model_sha256, 64)
            or not _integer(self.workers, 1, 8) or not _integer(self.threads, 1, 16)
            or not _integer(self.queue_size, 0, 32)
        ):
            raise ValueError("invalid immutable Chibi voice profile")

    @classmethod
    def load(cls, path):
        data = _json(_regular(path))
        if set(data) != _FIELDS or not all(type(data[k]) is list for k in ("voices", "aliases")):
            raise ValueError("invalid Chibi voice profile fields")
        return cls(**{**data, "voices": tuple(data["voices"]), "aliases": tuple(data["aliases"])})

    @property
    def capacity(self):
        return self.workers + self.queue_size

    @property
    def voice_index(self):
        return self.voices.index(self.voice)

    def voice_manifest(self):
        return {
            "voice": self.voice, "name": self.name, "aliases": list(self.aliases),
            "default_language": self.language, "laugh": "off",
        }

    def verify_source(self, source_dir):
        """Inspect only the two frozen export files; never open weights as a model."""
        root = _folder(source_dir)
        _verify(root / _CONFIG, self.config_bytes, self.config_sha256)
        _verify(root / _MODEL, self.model_bytes, self.model_sha256)
        data = _json(root / _CONFIG)
        phase = data.get("phase_noise")
        if (
            type(data.get("format")) is not int or data["format"] != 1
            or data.get("model") != "chibi-tts" or type(data.get("step")) is not int
            or data["step"] != self.step or data.get("voices") != list(self.voices)
            or type(data.get("sample_rate")) is not int or data["sample_rate"] != self.sample_rate
            or type(phase) is not list or len(phase) != len(self.voices)
            or not all(type(v) in (int, float) and isfinite(v) for v in phase)
            or phase[self.voice_index] != self.phase_noise
        ):
            raise ValueError("exported model identity/phase/sample-rate mismatch")
        return root

    def verify_voice(self, voice_dir):
        """Admit only the exact Japanese model and explicit selected-speaker manifest."""
        root = self.verify_source(voice_dir)
        if {p.name for p in root.iterdir()} != {_CONFIG, _MODEL, _MANIFEST}:
            raise ValueError("staged voice contains unexpected files/language models")
        if _json(_regular(root / _MANIFEST)) != self.voice_manifest():
            raise ValueError("staged voice manifest mismatch")
        return root

    def stage_voice(self, source_dir, destination):
        """Only create a new isolation directory; never alter source or existing staging."""
        source = self.verify_source(source_dir)
        destination = _path(destination)
        if destination.exists() or not destination.parent.is_dir():
            raise ValueError("stage destination must be new, under an existing local directory")
        if source in destination.parents:
            raise ValueError("do not create staging inside the source export")
        destination.mkdir(mode=0o700, exist_ok=False)
        try:
            for name in (_CONFIG, _MODEL):
                # Exclusive creates disallow overwrite. Recheck staged bytes.
                with _regular(source / name).open("rb") as inp, (destination / name).open("xb") as out:
                    shutil.copyfileobj(inp, out)
            with (destination / _MANIFEST).open("x", encoding="utf-8") as out:
                json.dump(self.voice_manifest(), out, ensure_ascii=False, indent=2)
                out.write("\n")
            return self.verify_voice(destination)
        except BaseException:
            # Only files exclusively created here; never recurse/delete foreign files.
            for name in (_CONFIG, _MODEL, _MANIFEST):
                path = destination / name
                if path.is_file() and not path.is_symlink():
                    path.unlink()
            try:
                destination.rmdir()
            except OSError:
                pass
            raise

    def startup_argv(self, server, *, voice_dir, token_file, yomi, port=8765):
        """Produce a single local-only invocation; does not start or log a process."""
        if not _integer(port, 1, 65535):
            raise ValueError("invalid loopback port")
        staged = self.verify_voice(voice_dir)
        executable = _regular(server)
        token_path = _regular(token_file)
        # Read only enough to validate the upstream authorization contract.
        if token_path.stat().st_size > 4096:
            raise ValueError("invalid token file")
        token = token_path.read_bytes().rstrip(b"\r\n")
        if len(token) < 32 or any(c < 33 or c > 126 for c in token):
            raise ValueError("invalid token file")
        reader = _folder(yomi)
        for name in _YOMI:
            _regular(reader / name)
        return (str(executable), str(staged), "--host", "127.0.0.1", "--port", str(port),
                "--token-file", str(token_path), "--voice", self.voice,
                "--default-language", self.language, "--workers", str(self.workers),
                "--threads", str(self.threads), "--queue-size", str(self.queue_size),
                "--yomi", str(reader))
