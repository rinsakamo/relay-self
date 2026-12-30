"""CB02: configuration-keyed performance measurements, separate from Self state."""

import json
import math
import os
import re
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from .persistence import joined_io
from .plugins import Backend
from .state import require
from .storage import sync_dir

FORMAT_VERSION = 1
MAX_PROFILE_BYTES = 1 << 20


def _sha256(value):
    require(isinstance(value, str) and re.fullmatch("[0-9a-fA-F]{64}", value), "invalid digest")
    return value.lower()


def _encode(data):
    return json.dumps(
        data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _object(pairs):
    parsed = dict(pairs)
    require(len(parsed) == len(pairs), "duplicate profile field")
    return parsed


@dataclass(frozen=True)
class ProfileConfiguration:
    cpu: str
    gpu: str
    vram_bytes: int
    backend: str
    backend_version: str
    model_sha256: str
    quantization: str
    tokenizer_revision: str
    template_revision: str
    context_tokens: int
    gpu_layers: int
    select_mode: str
    settings_sha256: str  # Normalized effective performance settings; no credentials.

    def __post_init__(self):
        for field in (
            "cpu",
            "gpu",
            "backend",
            "backend_version",
            "quantization",
            "tokenizer_revision",
            "template_revision",
        ):
            value = getattr(self, field)
            require(
                isinstance(value, str) and bool(value.strip()) and value.isprintable(),
                f"invalid profile {field}",
            )
            object.__setattr__(self, field, value.strip())
        for field in ("model_sha256", "settings_sha256"):
            object.__setattr__(self, field, _sha256(getattr(self, field)))
        for field, minimum in (("context_tokens", 1), ("gpu_layers", 0), ("vram_bytes", 0)):
            value = getattr(self, field)
            require(type(value) is int and value >= minimum, f"invalid profile {field}")
        require(self.select_mode in ("SYSTEM_ONE", "GENERATED"), "invalid SELECT mode")

    @property
    def id(self):
        return sha256(_encode(asdict(self))).hexdigest()


@dataclass(frozen=True)
class Sample:
    kind: str
    input_chars: int
    input_tokens: int
    response_ms: float

    def __post_init__(self):
        require(self.kind in ("SELECT", "THINK", "QUESTION", "STRUCTURED_QUESTION"), "invalid sample kind")
        for count in (self.input_chars, self.input_tokens):
            require(type(count) is int and count > 0, "invalid sample input count")
        require(
            type(self.response_ms) in (int, float)
            and self.response_ms > 0
            and math.isfinite(self.response_ms),
            "invalid sample time",
        )


@dataclass(frozen=True)
class Measurements:
    stable_context_tokens: int
    select_identifiers: tuple[str, ...]
    samples: tuple[Sample, ...]
    question_context_tokens: int | None = None

    def __post_init__(self):
        require(
            type(self.stable_context_tokens) is int and self.stable_context_tokens > 0,
            "invalid stable context",
        )
        ids = self.select_identifiers
        require(
            isinstance(ids, tuple)
            and bool(ids)
            and all(
                isinstance(v, str) and len(v) == 1 and v.isprintable() and not v.isspace()
                for v in ids
            )
            and len(set(ids)) == len(ids),
            "invalid SELECT identifiers",
        )
        require(
            isinstance(self.samples, tuple)
            and all(isinstance(s, Sample) for s in self.samples)
            and {s.kind for s in self.samples} in (
                {"SELECT", "THINK"}, {"SELECT", "THINK", "QUESTION"},
                {"SELECT", "THINK", "QUESTION", "STRUCTURED_QUESTION"},
            )
            and all(s.input_tokens <= self.stable_context_tokens for s in self.samples
                    if s.kind in ("SELECT", "THINK")),
            "invalid calibration samples",
        )
        questions = [s for s in self.samples if s.kind in ("QUESTION", "STRUCTURED_QUESTION")]
        require(
            (not questions and self.question_context_tokens is None) or
            (bool(questions) and type(self.question_context_tokens) is int and self.question_context_tokens > 0
             and all(s.input_tokens <= self.question_context_tokens for s in questions)),
            "invalid QUESTION calibration span",
        )


@dataclass(frozen=True)
class ProfileStore:
    directory: Path

    def path(self, configuration: ProfileConfiguration):
        return self.directory / f"{configuration.id}.json"

    def load(self, configuration: ProfileConfiguration) -> Measurements | None:
        try:
            with self.path(configuration).open("rb") as f:
                raw = f.read(MAX_PROFILE_BYTES + 1)
            require(len(raw) <= MAX_PROFILE_BYTES, "oversized profile")
            doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
            require(
                isinstance(doc, dict)
                and set(doc) == {"version", "configuration", "measurements"}
                and type(doc["version"]) is int
                and doc["version"] == FORMAT_VERSION,
                "invalid profile version",
            )
            require(ProfileConfiguration(**doc["configuration"]) == configuration, "mismatch")
            data = doc["measurements"]
            require(
                isinstance(data, dict)
                and isinstance(data["select_identifiers"], list)
                and isinstance(data["samples"], list),
                "invalid profile measurements",
            )
            measurements = Measurements(
                **{
                    **data,
                    "select_identifiers": tuple(data["select_identifiers"]),
                    "samples": tuple(Sample(**sample) for sample in data["samples"]),
                }
            )
            self._validate(configuration, measurements)
            return measurements
        except (FileNotFoundError, KeyError, ValueError, TypeError, OverflowError, RecursionError):
            return None

    @staticmethod
    def _validate(configuration, measurements):
        require(isinstance(measurements, Measurements), "missing calibration measurements")
        require(
            measurements.stable_context_tokens <= configuration.context_tokens
            and (measurements.question_context_tokens is None or
                 measurements.question_context_tokens <= configuration.context_tokens),
            "stable context exceeds configured capacity",
        )

    def save(self, configuration: ProfileConfiguration, measurements: Measurements):
        self._validate(configuration, measurements)
        raw = _encode(
            dict(
                version=FORMAT_VERSION,
                configuration=asdict(configuration),
                measurements=asdict(measurements),
            )
        )
        require(len(raw) <= MAX_PROFILE_BYTES, "oversized profile")
        self.directory.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=self.directory, delete_on_close=False) as tmp:
            try:
                tmp.write(raw)
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp.close()
                os.replace(tmp.name, self.path(configuration))
                sync_dir(self.directory)
            finally:
                Path(tmp.name).unlink(missing_ok=True)


@dataclass(frozen=True)
class ProfilePreparation:
    store: ProfileStore
    identify: Callable[[Backend], Awaitable[ProfileConfiguration]]
    measure: Callable[[Backend, ProfileConfiguration], Awaitable[Measurements]]
    force: bool = False
    require_question: bool = False
    require_structured_question: bool = False

    async def prepare(self, backend: Backend) -> Measurements:
        configuration = await self.identify(backend)
        def complete(measurements):
            return (
                (not self.require_question or measurements.question_context_tokens is not None)
                and (not self.require_structured_question
                     or any(s.kind == "STRUCTURED_QUESTION" for s in measurements.samples))
            )
        if not self.force:
            cached = await joined_io(self.store.load, configuration)
            if cached is not None and complete(cached):
                return cached
        measurements = await self.measure(backend, configuration)
        require(complete(measurements),
                "missing QUESTION calibration measurements")
        await joined_io(self.store.save, configuration, measurements)
        return measurements
