"""Unified ordinary runtime reaction and shutdown, never a DEV health-floor policy."""
import asyncio

import pytest

from relay_v02.cli import config
from relay_v02.plugins import MockBackend
from relay_v02.storage import restore
from test_v02_a2 import until
from test_v02_b1_stop import ControlledBackend, started
from test_v02_b2_counter_fixture import PATTERN, Choices, history, incoming, setup_counter, train
from test_v02_b2_live_effects import records, setup
from test_v02_b2_self_damage import enqueue


def test_legacy_counter_option_is_not_a_launcher_setting(tmp_path):
    path = tmp_path / "relay.toml"
    path.write_text('directory="self"\ndev_counter_min_health=12\n')
    with pytest.raises(ValueError, match="unknown config key"):
        config(path, creating=False)


def listening(session):
    return session.reflex.observe_damage_response in session.perception._frame_receivers.values()


def test_unsupported_body_does_not_subscribe_counter(tmp_path, monkeypatch):
    body, child = setup(tmp_path / "self", monkeypatch, "hit", ["REST"])

    async def run():
        stop, worker, session = await started(tmp_path / "self", Choices(), body)
        try:
            assert not listening(session) and session.supported_operations == {"REST"}
            await session.perception.wait_through(enqueue(child).seq)
            assert not child.sent and not child.probes and not records(body.journal)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())


def test_new_occurrence_and_recoverable_timeline(tmp_path, monkeypatch):
    root = tmp_path / "self"
    body, child = setup_counter(root, monkeypatch)

    async def run():
        backend = Choices()
        stop, worker, session = await started(root, backend, body, explore_regions=False)
        try:
            await train(session, child, backend)
            assert listening(session)
            hit = enqueue(child)
            stream = session.individual.continuity
            await until(lambda: history(stream, "RUN_ENDED"))
            (begin,), (end,) = history(stream, "RUN_STARTED"), history(stream, "RUN_ENDED")
            assert end["pattern_id"] == PATTERN and end["reason"] == "OBSERVED_HIT"
            assert begin["request_id"] == end["request_id"]
            assert end["stimulus_sequence"] == hit.seq
            assert end["native_evidence"]["before"] > hit.seq
            assert child.sent == ["attack"] * 3 and body.journal.ready() and len(child.readers) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
        assert not listening(session)
        assert history(restore(root).continuity, "RUN_ENDED") == [end]
    asyncio.run(run())


@pytest.mark.parametrize("order", ["already-stopping", "scheduled", "start-notification"])
def test_stop_edges_do_not_create_late_dispatch(tmp_path, monkeypatch, order):
    root = tmp_path / "self"
    body, child = setup_counter(root, monkeypatch)

    async def run():
        backend = Choices()
        stop, worker, session = await started(root, backend, body, explore_regions=False)
        stream, p = session.individual.continuity, session.perception

        def stop_on_start(row):
            if row["source"] == "Reflex" and row["event_type"] == "RUN_STARTED":
                stop.set()

        try:
            await train(session, child, backend)
            prior_probes = list(child.probes)
            if order == "start-notification":
                stream.subscribe(stop_on_start)
            if order == "already-stopping":
                stop.set()
            assert incoming(p, p.sequence + 1)
            assert (session.reflex.running is None) == (order == "already-stopping")
            if order == "scheduled":
                stop.set()
            await asyncio.wait_for(stop.wait(), 2)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
        assert not listening(session) and not session.reflex.running
        assert child.probes == prior_probes and child.sent == ["attack"] * 2
        assert [r[2] for r in records(body.journal)] == ["OBSERVED"] * 2
        if order == "start-notification":
            (accepted,), (ended,) = history(stream, "RUN_STARTED"), history(stream, "RUN_ENDED")
            assert accepted["request_id"] == ended["request_id"]
            assert ended["outcome"] is None and ended["reason"] == "CANCELLED"
        else:
            assert not history(stream, "RUN_STARTED") and not history(stream, "RUN_ENDED")
    asyncio.run(run())


class LaterControlled(Choices, ControlledBackend):
    """Establish genuine ordinary history, then gate an unrelated cognition request."""
    def __init__(self):
        Choices.__init__(self)
        ControlledBackend.__init__(self)
        self.controlled = False

    def begin_select(self, prompt, identifiers):
        if self.controlled:
            return ControlledBackend.begin_select(self, prompt, identifiers)
        return MockBackend.begin_select(self, prompt, identifiers)


async def pending_inference(session, child, backend):
    backend.controlled = True
    child.distance = 2.75
    child.emit("entities")
    await session.perception.wait_through(child.seq)
    await until(lambda: backend.requests)
    return backend.requests[0]


@pytest.mark.parametrize("gate", [":before", ":after:0"])
def test_shutdown_detaches_and_cancels_before_waiting_for_inference_stop(tmp_path, monkeypatch, gate):
    root = tmp_path / "self"
    body, child = setup_counter(root, monkeypatch)

    async def run():
        backend = LaterControlled()
        stop, worker, session = await started(root, backend, body, confirmation=3, explore_regions=False)
        blocked, original = asyncio.Event(), child.send_observe
        try:
            await train(session, child, backend)
            inference = await pending_inference(session, child, backend)

            async def hold_probe(key):
                if key.endswith(gate):
                    blocked.set()
                    await asyncio.Event().wait()
                await original(key)

            child.send_observe = hold_probe
            enqueue(child)
            await asyncio.wait_for(blocked.wait(), 2)
            stop.set()
            await asyncio.wait_for(inference.stop_requested.wait(), 2)
            await until(lambda: session.reflex.running is None)
            assert not listening(session) and not worker.done()
            await session.perception.wait_through(enqueue(child).seq)
            (ended,) = history(session.individual.continuity, "RUN_ENDED")
            assert (ended["outcome"], ended["reason"]) == (
                (None, "STOPPING_BEFORE_START") if gate == ":before" else
                ("UNKNOWN", "CANCELLED_AFTER_DISPATCH")
            )
        finally:
            stop.set()
            for request in backend.requests:
                if not request.proof.done():
                    request.proof.set_result(True)
            await asyncio.wait_for(worker, 4)
        issued = gate == ":after:0"
        assert body.restart_safe == (not issued) and child.process_returncode == 0
        assert child.sent == ["attack"] * (2 + issued)
        assert [r[2] for r in records(body.journal)] == ["OBSERVED"] * 2 + (
            ["PREPARED_UNRESOLVED"] if issued else []
        )
    asyncio.run(run())


def test_stopping_during_death_join_cannot_recancel_reflex_cleanup(tmp_path, monkeypatch):
    root = tmp_path / "self"
    body, child = setup_counter(root, monkeypatch)

    async def run():
        backend = Choices()
        stop, worker, session = await started(root, backend, body, explore_regions=False)
        probing, cleanup, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        shutdown_join = asyncio.Event()
        join = session.reflex.close

        async def probe(key):
            probing.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cleanup.set()
                await release.wait()
                raise

        async def trace_join():
            if stop.is_set():
                shutdown_join.set()
            await join()

        try:
            await train(session, child, backend)
            child.send_observe = probe
            session.reflex.close = trace_join
            enqueue(child)
            await asyncio.wait_for(probing.wait(), 2)
            running = session.reflex.running
            child.health = 0
            child.emit("death")
            await asyncio.wait_for(cleanup.wait(), 2)
            assert not session.perception.body_available and running.cancelling() == 1
            stop.set()
            await asyncio.wait_for(shutdown_join.wait(), 2)
            assert running.cancelling() == 1 and not running.done()
        finally:
            stop.set()
            release.set()
            await asyncio.wait_for(worker, 3)
        assert child.sent == ["attack"] * 2
        assert [r[2] for r in records(body.journal)] == ["OBSERVED"] * 2
        (ended,) = history(session.individual.continuity, "RUN_ENDED")
        assert (ended["outcome"], ended["reason"]) == (None, "STOPPING_BEFORE_START")
    asyncio.run(run())
