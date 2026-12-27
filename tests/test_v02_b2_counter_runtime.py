"""Runtime-owned opt-in and shutdown. The only native transport is a scripted child."""

import asyncio

import pytest

from relay_v02.cli import config
from relay_v02.control import inspect
from relay_v02.runtime import start
from relay_v02.storage import restore
from test_v02_a2 import until
from test_v02_b1_stop import ControlledBackend, started
from test_v02_b2_counter_fixture import NORMAL_FIXTURE_HP, Choices, history, incoming
from test_v02_b2_live_effects import records, setup
from test_v02_b2_self_damage import enqueue


def test_runtime_fixture_option_is_not_a_launcher_setting(tmp_path):
    path = tmp_path / "relay.toml"
    path.write_text('directory="self"\ndev_counter_min_health=12\n')
    with pytest.raises(ValueError, match="unknown config key"):
        config(path, creating=False)


@pytest.mark.parametrize("floor", [True, 0, 21, 1.5, "12"])
def test_bad_floor_fails_before_world_start(tmp_path, monkeypatch, floor):
    root = tmp_path / "self"
    body, child = setup(root, monkeypatch, "hit", ["ATTACK"])
    with pytest.raises(ValueError, match="normal-health floor"):
        asyncio.run(
            start(root, Choices(), body, asyncio.Event(), pytest.fail, dev_counter_min_health=floor)
        )
    assert not child.spawned and not child.sent and not records(body.journal)


def listening(session):
    return session.reflex.observe_damage in session.perception._frame_receivers.values()


def test_floor_does_not_authorize_or_subscribe_an_unsupported_body(tmp_path, monkeypatch):
    root = tmp_path / "self"
    body, child = setup(root, monkeypatch, "hit", ["REST"])

    async def run():
        stop, worker, session = await started(
            root, Choices(), body, dev_counter_min_health=NORMAL_FIXTURE_HP
        )
        try:
            assert not listening(session) and session.supported_operations == {"REST"}
            await session.perception.wait_through(enqueue(child).seq)
            assert not child.sent and not child.probes and not records(body.journal)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(run())


def test_new_occurrence_required_at_explicit_floor_and_recoverable_timeline(tmp_path, monkeypatch):
    root = tmp_path / "self"
    body, child = setup(root, monkeypatch, "hit", ["ATTACK"])

    async def run():
        stop, worker, session = await started(
            root, Choices(), body, dev_counter_min_health=19
        )
        p = session.perception
        try:
            assert listening(session)
            child.health = 18
            child.emit("health")
            low = enqueue(child)
            child.health = 19
            child.emit("health")
            at_floor = child.seq
            await p.wait_through(at_floor)
            assert low.seq < at_floor and not child.probes and session.reflex.running is None
            assert not history(session.individual.continuity, "RUN_STARTED")
            hit = enqueue(child)
            await until(lambda: history(session.individual.continuity, "RUN_ENDED"))
            rows = inspect(session, "timeline", {})["events"]
            begin, end = [e for e in rows if e["source"] == "Reflex"]
            assert begin["event_type"] == "RUN_STARTED" and end["event_type"] == "RUN_ENDED"
            result = end["payload"]
            assert result["pattern_id"] == "COUNTER_ATTACK" and result["reason"] == "OBSERVED_HIT"
            assert result["health_sequence"] == at_floor < hit.seq == result["stimulus_sequence"]
            assert result["observed_health"] == result["counter_min_health"] == 19
            assert result["native_evidence"]["before"] > hit.seq
            assert child.sent == ["attack"] and body.journal.ready() and len(child.readers) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
        assert not listening(session)
        assert history(restore(root).continuity, "RUN_ENDED") == [result]

    asyncio.run(run())


@pytest.mark.parametrize("order", ["already-stopping", "scheduled", "start-notification"])
def test_stop_edges_do_not_create_late_dispatch(tmp_path, monkeypatch, order):
    root = tmp_path / "self"
    body, child = setup(root, monkeypatch, "hit", ["ATTACK"])

    async def run():
        stop, worker, session = await started(
            root, Choices(), body, dev_counter_min_health=NORMAL_FIXTURE_HP
        )
        stream, p = session.individual.continuity, session.perception

        def stop_on_start(row):
            if row["source"] == "Reflex" and row["event_type"] == "RUN_STARTED":
                stop.set()

        try:
            await p.wait_through(child.seq)
            if order == "start-notification":
                stream.subscribe(stop_on_start)
            if order == "already-stopping":
                stop.set()
            # No yield between receiving a valid trigger and requesting shutdown.
            assert incoming(p, p.sequence + 1)
            assert (session.reflex.running is None) == (order == "already-stopping")
            if order == "scheduled":
                stop.set()
            await asyncio.wait_for(stop.wait(), 1)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
        assert not listening(session) and not session.reflex.running
        assert not child.probes and not child.sent and not records(body.journal)
        if order == "start-notification":
            (accepted,), (ended,) = history(stream, "RUN_STARTED"), history(stream, "RUN_ENDED")
            assert accepted["request_id"] == ended["request_id"]
            assert ended["outcome"] is None and ended["reason"] == "CANCELLED"
        else:
            assert not history(stream, "RUN_STARTED") and not history(stream, "RUN_ENDED")

    asyncio.run(run())


@pytest.mark.parametrize("gate", [":before", ":after:0"])
def test_shutdown_detaches_and_cancels_before_waiting_for_inference_stop(
    tmp_path, monkeypatch, gate
):
    root = tmp_path / "self"
    body, child = setup(root, monkeypatch, "hit", ["ATTACK"])

    async def run():
        backend = ControlledBackend()
        blocked, original = asyncio.Event(), child.send_observe

        async def hold_probe(key):
            if key.endswith(gate):
                blocked.set()
                await asyncio.Event().wait()
            await original(key)

        child.send_observe = hold_probe
        stop, worker, session = await started(
            root, backend, body, confirmation=3, dev_counter_min_health=NORMAL_FIXTURE_HP
        )
        try:
            await until(lambda: backend.requests)
            inference, = backend.requests
            enqueue(child)
            await asyncio.wait_for(blocked.wait(), 1)
            assert inspect(session, "cognition", {})["reflex_active"]
            stop.set()
            await asyncio.wait_for(inference.stop_requested.wait(), 1)
            await until(lambda: session.reflex.running is None)
            assert not listening(session) and not worker.done()
            # The reader must remain available for ordinary cancellation evidence.
            await asyncio.wait_for(session.perception.wait_through(enqueue(child).seq), 1)
            (ended,) = history(session.individual.continuity, "RUN_ENDED")
            assert (ended["outcome"], ended["reason"]) == (
                (None, "STOPPING_BEFORE_START") if gate == ":before" else
                ("UNKNOWN", "CANCELLED_AFTER_DISPATCH")
            )
            assert not inspect(session, "cognition", {})["reflex_active"]
            assert not history(session.individual.continuity, "SELECTED")
        finally:
            stop.set()
            for request in backend.requests:
                if not request.proof.done():
                    request.proof.set_result(True)
            await asyncio.wait_for(worker, 2)
        issued = gate == ":after:0"
        assert body.restart_safe == (not issued) and child.process_returncode == 0
        assert child.sent == (["attack"] if issued else [])
        assert [row[2] for row in records(body.journal)] == (
            ["PREPARED_UNRESOLVED"] if issued else []
        )

    asyncio.run(run())


def test_stopping_during_death_join_cannot_recancel_reflex_cleanup(tmp_path, monkeypatch):
    root = tmp_path / "self"
    body, child = setup(root, monkeypatch, "hit", ["ATTACK"])

    async def run():
        probing, cleanup, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        shutdown_join = asyncio.Event()

        async def probe(key):
            probing.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cleanup.set()
                await release.wait()
                raise

        child.send_observe = probe
        stop, worker, session = await started(
            root, Choices(), body, dev_counter_min_health=NORMAL_FIXTURE_HP
        )
        join = session.reflex.close

        async def trace_join():
            if stop.is_set():
                shutdown_join.set()
            await join()

        session.reflex.close = trace_join
        try:
            enqueue(child)
            await asyncio.wait_for(probing.wait(), 1)
            running = session.reflex.running
            child.health = 0
            child.emit("death")
            await asyncio.wait_for(cleanup.wait(), 1)
            assert not session.perception.body_available and running.cancelling() == 1
            stop.set()
            await asyncio.wait_for(shutdown_join.wait(), 1)
            assert running.cancelling() == 1 and not running.done()
        finally:
            stop.set()
            release.set()
            await asyncio.wait_for(worker, 2)
        assert not child.sent and not records(body.journal)
        (ended,) = history(session.individual.continuity, "RUN_ENDED")
        assert (ended["outcome"], ended["reason"]) == (None, "STOPPING_BEFORE_START")

    asyncio.run(run())
