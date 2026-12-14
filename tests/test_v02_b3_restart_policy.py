"""No server, socket or model required for RT10/12 and IMP15."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from relay_v02 import cli
from relay_v02.decision import BackendStopUnknown
from relay_v02.persistence import Persistence
from relay_v02.plugins import BodyTransportLost, MockBackend, MockWorldBody, PaperUnavailable
from relay_v02.runtime import start
from relay_v02.storage import create, restore


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "individual"
    create(path, "fixture", [])
    return path


def test_restart_decisions_need_all_errors_and_both_release_proofs():
    ok = SimpleNamespace(restart_safe=True)
    policy = cli.RestartPolicy()
    lost = BodyTransportLost("old transport")
    external = PaperUnavailable("stopped")

    def decision(error, n=2, *, body=ok, backend=ok):
        return cli.restart_delay(error, policy, n, body=body, backend=backend)

    assert decision(lost) == (10, 3)
    assert decision(lost, 3) is None
    assert decision(external, 3) == (60, 3)
    assert decision(ExceptionGroup("nested", [external, ExceptionGroup("child", [lost])])) == (
        10,
        3,
    )
    for error in (OSError(), ConnectionError(), BackendStopUnknown(), ValueError(), TimeoutError()):
        assert decision(ExceptionGroup("mixed", [lost, error])) is None
    assert decision(lost, body=object()) is None
    assert decision(lost, backend=SimpleNamespace(restart_safe=False)) is None
    assert decision(lost, body=SimpleNamespace(restart_safe=1)) is None


def test_restart_policy_configuration(tmp_path):
    path = tmp_path / "relay.toml"
    text = 'directory="individual"\n[restart]\ndelay_seconds=4\nmax_restarts=2\n'
    path.write_text(text)
    config = {}
    cli.config(path, False, launch_options=config)
    assert config["restart_policy"] == cli.RestartPolicy(4, 2)
    for invalid in ("reset_seconds=0", "paper_seconds=true", "unknown=42"):
        path.write_text(text + invalid)
        with pytest.raises(ValueError):
            cli.config(path, False)


def test_actual_launcher_starts_fresh_after_fault_and_limits_internal_failures(root, monkeypatch):
    @asynccontextmanager
    async def endpoint(*args):
        yield

    calls = []
    sessions = []

    class CrashedBody(MockWorldBody):
        async def observe(self):
            if self.frames.empty():
                raise BodyTransportLost("reader failed")
            return await super().observe()

    def make_body(_):
        assert all(b.restart_safe for b in calls)
        calls.append(CrashedBody())
        return calls[-1]

    monkeypatch.setattr(cli, "endpoint", endpoint)
    monkeypatch.setattr(cli, "runtime_window", endpoint)
    monkeypatch.setattr(cli, "_new_world", make_body)
    monkeypatch.setattr(cli, "active", lambda s: sessions.append(s.session_id))
    original = asyncio.wait_for

    async def no_wait(awaitable, timeout):
        if timeout == 10:
            awaitable.close()
            raise TimeoutError
        return await original(awaitable, timeout)

    monkeypatch.setattr(asyncio, "wait_for", no_wait)
    with pytest.RaisesGroup(BodyTransportLost, flatten_subgroups=True):
        asyncio.run(cli.launch(root, 60, "mock"))
    assert len(calls) == len(set(sessions)) == 4
    assert all(b.restart_safe for b in calls)
    assert restore(root).generation == 1  # failure does not publish unsaved changes


def test_external_wait_can_be_stopped_without_an_extra_attempt(root, monkeypatch):
    handlers = []

    @asynccontextmanager
    async def endpoint(_, handler):
        handlers.append(handler)
        yield

    attempts = []

    async def unavailable(*args, **kwargs):
        attempts.append(1)
        raise PaperUnavailable("offline")

    monkeypatch.setattr(cli, "endpoint", endpoint)
    monkeypatch.setattr(cli, "start", unavailable)

    async def case():
        work = asyncio.create_task(cli.launch(root, 60, "mock"))
        await asyncio.sleep(0)
        assert (await handlers[0]({"op": "shutdown"}))["status"] == "ACCEPTED"
        await asyncio.wait_for(work, 1)
        assert attempts == [1]

    asyncio.run(case())


@pytest.mark.parametrize("failures", [1, 2])
def test_final_save_retries_once_only_after_release(root, monkeypatch, failures):
    backend, body = MockBackend(), MockWorldBody()
    attempts = []
    original = Persistence.checkpoint

    async def checkpoint(self):
        assert backend.restart_safe and body.restart_safe
        attempts.append(1)
        if len(attempts) <= failures:
            raise OSError("disk unavailable")
        await original(self)

    monkeypatch.setattr(Persistence, "checkpoint", checkpoint)

    async def case():
        stop = asyncio.Event()
        await start(root, backend, body, stop, lambda _: stop.set())

    if failures == 2:
        with pytest.raises(OSError, match="disk unavailable"):
            asyncio.run(case())
    else:
        asyncio.run(case())
    assert len(attempts) == 2 and restore(root).generation == (2 if failures == 1 else 1)


def test_malformed_native_output_is_not_a_retryable_transport_error(tmp_path, monkeypatch):
    from adapters.mineflayer.process_session import MineflayerProcessIOError
    from test_v02_b2_observe import line, setup

    body, _ = setup(monkeypatch, tmp_path, line(1, "spawn"), b"\xff\n")

    async def case():
        assert body.restart_safe
        await body.connect("self", "runtime")
        assert not body.restart_safe
        await body.observe()
        with pytest.raises(MineflayerProcessIOError):
            await body.observe()
        await body.close()

    asyncio.run(case())


def test_loopback_connection_loss_is_recoverable_before_generation_only(monkeypatch):
    from relay_v02.llama_backend import LlamaBackend
    from relay_v02.plugins import PreparationOutage

    backend = LlamaBackend("http://127.0.0.1:1", "fixture")

    def fail():
        raise ConnectionRefusedError("server unavailable")

    monkeypatch.setattr(backend, "_check_server", fail)
    with pytest.raises(PreparationOutage):
        asyncio.run(backend.connect())
    assert backend.restart_safe
    backend._active = SimpleNamespace(confirmed=False)
    with pytest.raises(ConnectionError, match="unconfirmed"):
        asyncio.run(backend.connect())
    assert not backend.restart_safe
