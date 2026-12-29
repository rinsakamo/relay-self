"""One SELECT and fixed destination through Runtime, NativeChannel and real SQLite."""

import asyncio
import json
import math
import sqlite3
from dataclasses import replace
from itertools import count

import pytest

from adapters.mineflayer import v02_live, v02_move
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.storage import create, restore
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_adjacent import incoming
from test_v02_b2_live_move import ScriptedChild
from test_v02_b2_move import rows
from test_v02_c_walk_native import WalkOnce
from test_v02_observed_steps import CONFIGURED

CONFIG_WITH_LOOK = replace(CONFIGURED, look=True)


class DestinationChild(ScriptedChild):
    def __init__(self, journal, case, *, approach=False, height_delta=0, route_only=False):
        self.case = case
        self.track_mode = "same"
        self.z = 0.40625
        self.y, self.height_delta, self.route_only = 64, height_delta, route_only
        self.site = None
        self.terminal_status = None
        self.drive_end = None
        self.pulses = []
        self.source = None
        self.next_reads = []
        self.watch = []
        self.watch_rows = []
        self.paused = asyncio.Event()
        self.park = asyncio.Event()
        self.stops = set()
        self.anchor = dict(
            seq=2, x=0, y=64 + height_delta, z=4 if case == "arrival" else 26, source="look", kind="horse",
        )
        if approach:
            self.anchor.update(kind="sheep", subject={"entity_id": 37, "born_seq": 2})
        self.revoke_before = False
        self.target = f"place:2:0:{self.anchor['y']}:{self.anchor['z']}"
        super().__init__(journal)
        self.started.config = CONFIG_WITH_LOOK
        self.site = self.offer(2)
        self.emit("move")

    def offer(self, seq, *, destination=None):
        return dict(
            source_seq=seq, dx=0, dz=1, issued=False,
            walk=dict(
                control="forward",
                observed=dict(source="look", kind=self.anchor["kind"]),
                destination=self.anchor if destination is None else destination,
                **({"route_only": True} if self.route_only else {}),
            ),
        )

    def emit(self, kind, request_id=None):
        self.seq += 1
        row = incoming(self.seq, site=self.site, kind=kind, z=self.z)
        row["snapshot"]["time"]["time_of_day"] = self.day_start + self.tick
        row["snapshot"]["time"]["is_day"] = row["snapshot"]["time"]["time_of_day"] < 13000
        row["snapshot"]["position"]["y"] = self.y
        # No near horse, nor a later LOOK sample, is needed to keep this fixed place.
        assert not row["snapshot"]["nearby_entities"]
        if self.terminal_status is not None:
            terminal = self.terminal_status
            if request_id and request_id.endswith(":next") and self.anchor.get("subject") and terminal["status"] == "ARRIVED":
                if self.track_mode != "missing":
                    here = (0, self.anchor["y"], math.floor(self.z) + 1)
                    subject = dict(self.anchor["subject"])
                    if self.track_mode == "replaced":
                        subject["born_seq"] -= 1
                    subject.update(dict(zip("xyz", here, strict=True)))
                    terminal["subject"] = subject
                    row["snapshot"]["nearby_entities"] = [dict(
                        id=subject["entity_id"], name=self.anchor["kind"], type="mob", distance=1,
                        position=dict(zip("xyz", here, strict=True)),
                    )]
                    row["snapshot"]["nearby_entities_coverage"]["candidate_count"] = 1
            row["snapshot"]["destination_status"] = terminal
            self.terminal_status = None
        if request_id:
            row["request_id"] = request_id
        self.inbox.put_nowait(parse_mineflayer_line(json.dumps(row), move=CONFIG_WITH_LOOK.move, look=True))

    async def send_observe(self, key, *, settled_step=None, destination=None):
        self.probes.append(key)
        if settled_step is not None:
            assert key.endswith(":next")
            assert (settled_step, destination) == (self.source, self.target)
            assert self.journal.ready() and len(rows(self.journal.path)) == len(self.pulses)
            self.next_reads.append((key, settled_step, destination))
            self.site = None
            self.terminal_status = dict(
                target=self.target, status="UNKNOWN" if self.case == "false-arrival" else self.drive_end,
            )
        elif ":watch:" in key:
            if self.case == "timeout":
                return
            assert settled_step is None and destination is None
            prefix, suffix = key.rsplit(":watch:", 1)
            assert suffix.isdecimal() and prefix in self.pulses and prefix not in self.stops
            self.watch.append(key)
            self.tick += 20
            self.site = None
            if self.case == "shutdown":
                self.paused.set()
                await self.park.wait()
            elif self.case == "arrival" and int(suffix) < 2:
                self.z += 6 if self.track_mode == "far" else 0.8
            else:
                if self.case != "no_progress":
                    self.z += 6 if self.track_mode == "far" else 0.8
                self.site = None
                status = {
                    "arrival": "ARRIVED", "blocked": "BLOCKED", "unknown": "UNKNOWN",
                    "interrupt": "INTERRUPTED", "no_progress": "NO_PROGRESS", "limit": "LIMIT",
                    "retarget": "BLOCKED", "false-arrival": "ARRIVED",
                }[self.case]
                if self.track_mode == "lost":
                    status = "TARGET_LOST"
                if status == "ARRIVED":
                    # A synthetic Native witness of arrival on the raised level.
                    # Actual movement physics is checked in the SUT's Node tests.
                    self.y = self.anchor["y"]
                self.drive_end = status
                terminal_target = self.target if self.case != "retarget" else "place:2:0:64:27"
                self.terminal_status = dict(target=terminal_target, status=status)
            self.watch_rows.append(self.z)
        elif ":after:" in key:
            prefix = key.rsplit(":after:", 1)[0]
            assert prefix in self.stops
            self.tick += 20
        else:
            assert destination is None and key.endswith(":before")
            if self.revoke_before:
                self.site = None
        self.emit("probe", key)

    async def send_set_control(self, key, **fields):
        prefix, sep, ending = key.rpartition(":")
        assert sep and ending == "start" and prefix not in self.pulses
        committed = rows(self.journal.path)
        assert len(committed) == len(self.pulses) + 1
        request, state, stored = next(row for row in committed if row[0] == prefix)
        assert request == prefix and state == "PREPARED_UNRESOLVED"
        assert json.loads(stored)["footing"] == self.site
        assert fields == dict(
            control="forward", state=True, pulse_ms=200, witness=self.probes[-1],
            step_seq=self.site["source_seq"], remaining=pytest.approx(1),
            destination=self.target,
        )
        self.source = self.site["source_seq"]
        self.site = None  # A drive never projects its owned moving strip as a fresh grant.
        self.pulses.append(prefix)
        self.sent.append("start")
        self.ack(key, "set_control")

    async def send_clear_controls(self, key, *, witness):
        prefix, sep, ending = key.rpartition(":")
        assert sep and ending == "stop" and prefix in self.pulses and prefix not in self.stops
        assert witness == prefix + ":before" and witness in self.probes
        self.stops.add(prefix)
        self.sent.append("stop")
        self.ack(key, "clear_controls")


def journal_runs(path, child):
    with sqlite3.connect(path) as db:
        by_request = {
            request: (run, state)
            for request, run, state in db.execute("SELECT request_id,run_id,state FROM moves")
        }
    assert set(by_request) == set(child.pulses)
    assert {state for _, state in by_request.values()} == {"NATIVE_MOVE_SETTLED"}
    return {run for run, _ in by_request.values()}


def configured(tmp_path, monkeypatch, case, *, approach=False, height_delta=0, route_only=False):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "Reach the observed place.", []))
    child = DestinationChild(journal, case, approach=approach, height_delta=height_delta, route_only=route_only)
    world = LiveBody(CONFIG_WITH_LOOK, journal=journal, operations=frozenset({"LOOK", "MOVE"}))

    async def launch(*_args, **_kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
    if case == "timeout":  # Missing drive-watch reply.
        monkeypatch.setattr(v02_live, "_NEXT_PROBE_SECONDS", 0.15)
    return root, journal, child, world


@pytest.mark.parametrize(("case", "outcome", "reason"), [
    ("arrival", "SUCCESS", "DESTINATION_ARRIVED"),
    ("blocked", "FAILED", "DESTINATION_BLOCKED"),
    ("unknown", "UNKNOWN", "DESTINATION_UNCONFIRMED"),
    ("interrupt", "FAILED", "DESTINATION_INTERRUPTED"),
    ("no_progress", "FAILED", "DESTINATION_NO_PROGRESS"),
    ("limit", "UNKNOWN", "DESTINATION_LIMIT"),
    ("false-arrival", "UNKNOWN", "DESTINATION_UNCONFIRMED"),
])
def test_observed_destination_is_one_run_with_an_exact_terminal_result(
    tmp_path, monkeypatch, case, outcome, reason,
):
    root, journal, child, world = configured(tmp_path, monkeypatch, case)

    async def scenario():
        backend = WalkOnce()
        stop, worker, session = await started(root, backend, world)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) >= 1)
            selected, = events(session, "SELECTED")
            started_move, = events(session, "RUN_STARTED")
            ended, = events(session, "RUN_ENDED")
            assert selected["target"] == started_move["target"] == ended["target"] == child.target
            assert (ended["outcome"], ended["reason"]) == (outcome, reason)
            assert journal_runs(journal.path, child) == {started_move["run_id"]}
            assert child.sent == ["start", "stop"]
            assert len(rows(journal.path)) == 1 and child.watch
            if case == "arrival":
                assert len(child.watch) == 3 and child.watch_rows == sorted(set(child.watch_rows))
            assert len(child.next_reads) == 1 and {row[2] for row in child.next_reads} == {child.target}
            assert len(child.readers) == 1 and journal.ready()
            assert len(backend.decisions) == 1
            assert list(backend.decisions[0]["options"].values())[-1] == "DEFER"
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


def test_retargeted_continuation_is_a_transport_fault_without_second_start(tmp_path, monkeypatch):
    root, journal, child, world = configured(tmp_path, monkeypatch, "retarget")

    async def scenario():
        backend = WalkOnce()
        _stop, worker, session = await started(root, backend, world)
        with pytest.raises(ExceptionGroup) as fault:
            await asyncio.wait_for(worker, 3)
        matched = fault.value.subgroup(v02_move.MoveHold)
        assert matched is not None, fault.value
        assert any(
            str(error) == "unexpected native MOVE destination evidence"
            for error in matched.exceptions
        )
        selected, = events(session, "SELECTED")
        assert selected["target"] == child.target
        assert all(event["outcome"] != "SUCCESS" for event in events(session, "RUN_ENDED"))
        assert child.sent == ["start"]  # The wrong-target response invalidated the stream.
        assert not journal.ready()
        assert len(backend.decisions) == 1 and not child.next_reads

    asyncio.run(scenario())


def test_native_arrival_cannot_claim_a_distant_or_other_height_cell():
    for z, y in ((1.21875, 64), (26.0, 63)):
        row = incoming(9, site=None, kind="probe", z=z)
        row["request_id"] = "route:watch:0"
        row["snapshot"]["position"]["y"] = y
        row["snapshot"]["destination_status"] = dict(target="place:2:0:64:26", status="ARRIVED")
        reading = parse_mineflayer_line(json.dumps(row), move=CONFIG_WITH_LOOK.move, look=True)
        assert reading.snapshot.destination_status.status == "ARRIVED"
        row["request_id"] = "route:part:0:next"
        with pytest.raises(MineflayerAdapterProtocolError):
            parse_mineflayer_line(json.dumps(row), move=CONFIG_WITH_LOOK.move, look=True)


def test_stopping_while_drive_active_stops_and_never_issues_a_second_start(tmp_path, monkeypatch):
    root, journal, child, world = configured(tmp_path, monkeypatch, "shutdown")

    async def scenario():
        backend = WalkOnce()
        stop, worker, session = await started(root, backend, world)
        try:
            await asyncio.wait_for(child.paused.wait(), 2)
            assert not journal.ready() and child.sent == ["start"]
            assert len(child.next_reads) == 0 and not events(session, "RUN_ENDED")
        finally:
            stop.set()
            child.park.set()
            await asyncio.wait_for(worker, 3)
        result, = events(session, "RUN_ENDED")
        assert (result["outcome"], result["reason"]) == ("FAILED", "DESTINATION_INTERRUPTED")
        assert result["target"] == child.target
        assert child.sent == ["start", "stop"]
        assert journal.ready() and world.restart_safe
        assert journal_runs(journal.path, child) == {result["run_id"]}
        assert any(":after:" in key for key in child.probes)
        assert not child.next_reads  # Shutdown cannot grant a fresh destination.
        assert len(backend.decisions) == 1
        saved = restore(root)
        assert any(e["payload"].get("reason") == "DESTINATION_INTERRUPTED"
                   for e in saved.continuity.history if e["event_type"] == "RUN_ENDED")

    asyncio.run(scenario())


def test_shutdown_during_reservation_never_dispatches_or_claims_motion(tmp_path, monkeypatch):
    import threading

    root, journal, child, world = configured(tmp_path, monkeypatch, "arrival")
    entered, release = threading.Event(), threading.Event()
    reserve = journal.reserve

    def gated(*args, **kwargs):
        reserve(*args, **kwargs)
        entered.set()
        assert release.wait(2)

    monkeypatch.setattr(journal, "reserve", gated)

    async def scenario():
        backend = WalkOnce()
        stop, worker, session = await started(root, backend, world)
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            assert not journal.ready() and not child.sent
            stop.set()
        finally:
            release.set()
            await asyncio.wait_for(worker, 3)
        result, = events(session, "RUN_ENDED")
        assert (result["outcome"], result["reason"]) == (None, "STOPPING_BEFORE_START")
        assert not child.sent and journal.ready() and not rows(journal.path)
        assert world.restart_safe and len(backend.decisions) == 1

    asyncio.run(scenario())


def test_normal_shutdown_missing_stop_ack_is_not_settled(tmp_path, monkeypatch):
    root, journal, child, world = configured(tmp_path, monkeypatch, "shutdown")

    async def drop_ack(key, **_):
        child.sent.append("stop")

    monkeypatch.setattr(child, "send_clear_controls", drop_ack)
    monkeypatch.setattr(v02_move, "_RPC_S", 0.15)

    async def scenario():
        backend = WalkOnce()
        stop, worker, session = await started(root, backend, world)
        try:
            await asyncio.wait_for(child.paused.wait(), 2)
            assert child.sent == ["start"]
            stop.set()
        finally:
            child.park.set()
            await asyncio.wait_for(worker, 3)
        result, = events(session, "RUN_ENDED")
        assert (result["outcome"], result["reason"]) == ("UNKNOWN", "HOLD")
        assert child.sent == ["start", "stop"]
        assert not journal.ready() and not world.restart_safe
        assert len(backend.decisions) == 1

    asyncio.run(scenario())


def test_missing_drive_watch_stops_and_remains_hold(tmp_path, monkeypatch):
    root, journal, child, world = configured(tmp_path, monkeypatch, "timeout")

    async def scenario():
        backend = WalkOnce()
        stop, worker, session = await started(root, backend, world)
        try:
            await until(lambda: bool(events(session, "RUN_ENDED")))
            ended, = events(session, "RUN_ENDED")
            assert ended["reason"] == "HOLD"
            assert child.sent == ["start", "stop"]
            assert any(key.endswith(":watch:0") for key in child.probes)
            assert not child.next_reads and not journal.ready() and world._hold
            assert len(backend.decisions) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


@pytest.mark.parametrize(("case", "reason"), [
    ("same", "DESTINATION_ARRIVED"),
    ("far", "DESTINATION_ARRIVED"),
    ("lost", "DESTINATION_TARGET_LOST"),
    ("missing", "DESTINATION_UNCONFIRMED"),
    ("replaced", "DESTINATION_UNCONFIRMED"),
])
def test_tracking_uses_current_linked_incarnation_not_old_point(tmp_path, monkeypatch, case, reason):
    root, journal, child, world = configured(tmp_path, monkeypatch, "arrival", approach=True)
    child.track_mode = case
    # The fixture starts from the original z=4 cue, then the actual tracked
    # animal moves before final readback.
    async def scenario():
        stop, worker, session = await started(root, WalkOnce(), world, explore_regions=True)
        try:
            await until(lambda: bool(events(session, "RUN_ENDED")))
            ended, = events(session, "RUN_ENDED")
            assert ended["reason"] == reason
            if case == "far":
                assert child.z > 16 and ended["outcome"] == "SUCCESS"
                assert ended["target"] == "place:2:0:64:4"
            if case == "lost":
                assert ended["outcome"] == "UNKNOWN"
            assert child.sent == ["start", "stop"] and len(rows(journal.path)) == 1
            assert journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())
