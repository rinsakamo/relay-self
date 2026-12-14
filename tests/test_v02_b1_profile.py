"""CPU-only Profile store and Runtime startup boundary checks."""

import asyncio
import json
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from relay_v02 import profile
from relay_v02.plugins import MockBackend, MockWorldBody
from relay_v02.profile import (
    Measurements,
    ProfileConfiguration,
    ProfilePreparation,
    ProfileStore,
    Sample,
)
from relay_v02.runtime import start
from relay_v02.storage import create, restore


@pytest.fixture
def config():
    return ProfileConfiguration(
        cpu="fixture CPU",
        gpu="fixture GPU",
        vram_bytes=1024,
        backend="fixture",
        backend_version="build-1",
        model_sha256="a" * 64,
        quantization="fixture Q4",
        tokenizer_revision="tok-1",
        template_revision="chat-1",
        context_tokens=8192,
        gpu_layers=25,
        select_mode="SYSTEM_ONE",
        settings_sha256="b" * 64,
    )


@pytest.fixture
def measured():
    return Measurements(
        4096, ("A", "B"), (Sample("SELECT", 30, 16, 12.5), Sample("THINK", 40, 20, 35))
    )


@pytest.fixture
def store(tmp_path):
    return ProfileStore(tmp_path / "profiles")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("cpu", "other CPU"),
        ("gpu", "other GPU"),
        ("vram_bytes", 2048),
        ("backend", "other fixture"),
        ("backend_version", "build-2"),
        ("model_sha256", "c" * 64),
        ("quantization", "fixture Q8"),
        ("tokenizer_revision", "tok-2"),
        ("template_revision", "chat-2"),
        ("context_tokens", 4096),
        ("gpu_layers", 1),
        ("select_mode", "GENERATED"),
        ("settings_sha256", "c" * 64),
    ],
)
def test_each_configuration_change_misses_and_rolling_back_reuses(
    store, config, measured, field, value
):
    store.save(config, measured)
    new = replace(config, **{field: value})
    assert store.path(new) != store.path(config)
    assert store.load(new) is None
    other = replace(measured, select_identifiers=("X", "Y"))
    store.save(new, other)
    assert store.load(new) == other
    assert store.load(config) == measured


def test_digest_case_and_surrounding_identity_whitespace_normalize(store, config, measured):
    store.save(config, measured)
    equivalent = replace(config, model_sha256="A" * 64, cpu=" fixture CPU ")
    assert store.path(equivalent) == store.path(config) and store.load(equivalent) == measured


@pytest.mark.parametrize(
    "corruption",
    ["truncated", "oversized", "identity", "version", "bad-metrics", "partial", "duplicate"],
)
def test_corrupt_profile_is_not_reused(store, config, measured, corruption):
    store.save(config, measured)
    path = store.path(config)
    raw = path.read_text()
    doc = json.loads(raw)
    if corruption == "truncated":
        raw = raw[:30]
    elif corruption == "oversized":
        raw += " " * profile.MAX_PROFILE_BYTES
    elif corruption == "duplicate":
        raw = '{"version":1,' + raw[1:]
    else:
        if corruption == "identity":
            doc["configuration"]["model_sha256"] = "d" * 64
        elif corruption == "version":
            doc["version"] = True
        elif corruption == "bad-metrics":
            doc["measurements"]["samples"][0]["response_ms"] = float("nan")
        else:
            doc["measurements"]["samples"].pop()
        raw = json.dumps(doc)
    path.write_text(raw)
    assert store.load(config) is None


def test_failed_publication_preserves_previous_file(store, config, measured, monkeypatch):
    store.save(config, measured)
    path = store.path(config)
    previous = path.read_bytes()

    def broken_replace(*_):
        raise OSError("publication blocked")

    monkeypatch.setattr(profile.os, "replace", broken_replace)
    with pytest.raises(OSError, match="publication blocked"):
        store.save(config, replace(measured, select_identifiers=("X",)))
    assert path.read_bytes() == previous and list(store.directory.iterdir()) == [path]
    assert store.load(config) == measured


class TraceWorld(MockWorldBody):
    def __init__(self, trace):
        super().__init__()
        self.trace = trace

    async def connect(self, *identity):
        self.trace.append("world")
        return await super().connect(*identity)


def test_runtime_calibrates_before_world_and_reuses_across_individuals(
    tmp_path, store, config, measured
):
    roots = [tmp_path / "one", tmp_path / "two"]
    for root, soul in zip(roots, ("好奇心", "慎重さ"), strict=True):
        create(root, soul, [])

    async def scenario():
        trace = []

        async def identify(backend):
            assert backend.connected
            trace.append("identify")
            return config

        async def measure(backend, target):
            assert backend.connected and target == config
            trace.append("measure")
            return measured

        prep = ProfilePreparation(store, identify, measure)
        for root in [*roots, roots[0], roots[1]]:
            stop = asyncio.Event()

            def active(session):
                assert session.profile == measured
                stop.set()

            # The third start explicitly requests recalibration, even on a cache hit.
            policy = replace(prep, force=len(trace) == 5)
            await start(
                root, MockBackend(), TraceWorld(trace), stop, active, profile_preparation=policy
            )
            assert "profile" not in restore(root).snapshot()
            assert not list(root.glob("*profile*"))
        assert trace == [
            "identify",
            "measure",
            "world",
            "identify",
            "world",
            "identify",
            "measure",
            "world",
            "identify",
            "world",
        ]
        assert list(store.directory.iterdir()) == [store.path(config)]

    asyncio.run(scenario())


@pytest.mark.parametrize("starting_cache", ["missing", "corrupt", "force"])
def test_measurement_failure_prevents_world_and_does_not_discard_prior_profile(
    tmp_path, store, config, measured, starting_cache
):
    root = tmp_path / "self"
    create(root, "慎重さ", [])
    if starting_cache != "missing":
        store.save(config, measured)
    if starting_cache == "corrupt":
        store.path(config).write_text("{")
    before = store.path(config).read_bytes() if starting_cache != "missing" else None

    async def scenario():
        backend, trace = MockBackend(), []
        measure = AsyncMock(side_effect=ValueError("calibration did not succeed"))
        prep = ProfilePreparation(
            store, AsyncMock(return_value=config), measure, force=starting_cache == "force"
        )
        with pytest.raises(ValueError, match="calibration did not succeed"):
            await start(
                root,
                backend,
                TraceWorld(trace),
                asyncio.Event(),
                pytest.fail,
                profile_preparation=prep,
            )
        measure.assert_awaited_once_with(backend, config)
        assert not backend.connected and trace == []
        assert restore(root).continuity.history == []

    asyncio.run(scenario())
    assert (store.path(config).read_bytes() if store.path(config).exists() else None) == before


@pytest.mark.parametrize("exit_kind", ["requested-stop", "startup-deadline"])
def test_startup_exit_during_calibration_never_connects_world(tmp_path, store, config, exit_kind):
    root = tmp_path / "self"
    create(root, "慎重さ", [])

    async def scenario():
        backend, trace, stop = MockBackend(), [], asyncio.Event()

        async def measure(*_):
            if exit_kind == "requested-stop":
                stop.set()
            await asyncio.Future()

        prep = ProfilePreparation(store, AsyncMock(return_value=config), measure)
        task = start(
            root,
            backend,
            TraceWorld(trace),
            stop,
            pytest.fail,
            timeout=0.1,
            profile_preparation=prep,
        )
        if exit_kind == "startup-deadline":
            with pytest.raises(TimeoutError):
                await task
        else:
            await task
        assert not backend.connected and trace == []

    asyncio.run(scenario())
    assert not store.path(config).exists()
