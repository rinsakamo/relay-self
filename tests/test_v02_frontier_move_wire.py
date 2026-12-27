"""Opt-in frontier MOVE through Action, one Native reader and a real SQLite WAL."""
import asyncio
import json
import math
from dataclasses import replace
from itertools import count

import pytest

from adapters.mineflayer import v02_live, v02_move
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    OBSERVED_STEPS,
    MineflayerAdapterProtocolError,
    bind_witness,
    encode_observe,
    encode_set_control,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.decision import Skill
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from relay_v02.walk import frontier_target, valid_destination_target, valid_frontier_target
from test_v02_b1_stop import started
from test_v02_b2_adjacent import incoming
from test_v02_b2_move import rows
from test_v02_c_move_destination_runtime import CONFIG_WITH_LOOK, DestinationChild, journal_runs

TARGET = "frontier:2:16"


class WaitBackend(MockBackend):
    async def select(self, _prompt, identifiers):
        return identifiers[-1]


class FrontierChild(DestinationChild):
    def __init__(self, journal, travelled, terminal, *, lost_stop=False):
        super().__init__(journal, "arrival")
        self.target = TARGET
        self.travelled, self.status, self.lost_stop = travelled, terminal, lost_stop

    def offer(self, seq, *, destination=None):
        row = super().offer(seq)
        del row["walk"]["destination"]
        return row

    async def send_observe(self, key, *, settled_step=None, destination=None):
        if ":watch:" not in key:
            return await super().send_observe(key, settled_step=settled_step, destination=destination)
        self.watch.append(key)
        self.tick += 20
        self.z += self.travelled
        self.drive_end = self.status
        self.terminal_status = dict(target=TARGET, status=self.status)
        self.emit("probe", key)

    def ack(self, key, kind):
        if kind != "clear_controls" or not self.lost_stop:
            super().ack(key, kind)


@pytest.mark.parametrize(("travelled", "terminal", "expected"), [
    (15.5, "ARRIVED", ("SUCCESS", "DESTINATION_ARRIVED")),
    (16.1, "ARRIVED", ("UNKNOWN", "DESTINATION_UNCONFIRMED")),
    (9.0, "ARRIVED", ("UNKNOWN", "DESTINATION_UNCONFIRMED")),
    (4.5, "BLOCKED", ("FAILED", "DESTINATION_BLOCKED")),
    (3.25, "UNKNOWN", ("UNKNOWN", "DESTINATION_UNCONFIRMED")),
    (15.5, "LOST_STOP", ("UNKNOWN", "HOLD")),
])
def test_frontier_uses_one_wal_and_only_observed_terminal_progress(tmp_path, monkeypatch, travelled, terminal, expected):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "Explore.", []))
    child = FrontierChild(
        journal, travelled, "ARRIVED" if terminal == "LOST_STOP" else terminal,
        lost_stop=terminal == "LOST_STOP",
    )

    async def launch(*_args, **_kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
    monkeypatch.setattr(v02_move, "_RPC_S", 0.15)
    monkeypatch.setattr(v02_live, "_NEXT_PROBE_SECONDS", 0.15)

    async def scenario():
        world = LiveBody(CONFIG_WITH_LOOK, journal=journal, operations=frozenset({"LOOK", "MOVE"}))
        stop, worker, session = await started(root, WaitBackend(), world)
        try:
            execution = session.execution
            action, ref = execution.action, execution._ref()
            assert world.supports_frontier_move
            stale = await action.run(Skill("MOVE", "MOVE", "StepOpen", "frontier:1:16"), ref)
            assert stale.reason == "STALE_BINDING" and not child.sent
            result = await action.run(Skill("MOVE", "MOVE", "StepOpen", TARGET), ref)
            assert (result.outcome, result.reason) == expected
            if terminal == "LOST_STOP":
                assert result.evidence is None
                assert child.sent == ["start", "stop"] and not child.next_reads
                assert len(rows(journal.path)) == 1 and rows(journal.path)[0][1] == "PREPARED_UNRESOLVED"
                assert not journal.ready()
                return
            assert result.evidence["frontier"] == TARGET
            assert result.evidence["progress_blocks"] == pytest.approx(travelled)
            assert result.evidence["horizontal_blocks"] == pytest.approx(travelled)
            assert child.sent == ["start", "stop"] and len(child.next_reads) == 1
            assert journal_runs(journal.path, child) == {ref.run_id}
            assert len(rows(journal.path)) == 1 and len(child.readers) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


def test_frontier_tokens_are_current_separate_canonical_and_geometry_free():
    assert frontier_target(2) == TARGET and valid_frontier_target(TARGET)
    assert not valid_destination_target(TARGET)
    command = encode_set_control("run:start", control="forward", state=True, pulse_ms=200)
    options = dict(witness="run:before", remaining=1, step_seq=2, move=OBSERVED_STEPS, destination=TARGET)
    assert json.loads(bind_witness(command, **options))["destination"] == TARGET
    assert json.loads(encode_observe("run:next", settled_step=2, move=OBSERVED_STEPS,
                                     destination=TARGET))["destination"] == TARGET
    for invalid in ("frontier:1:16", "frontier:3:16", "frontier:02:16", "frontier:2:15", "frontier:2:16:0"):
        with pytest.raises(MineflayerAdapterProtocolError):
            bind_witness(command, **(options | dict(destination=invalid)))
        with pytest.raises(MineflayerAdapterProtocolError):
            encode_observe("run:next", settled_step=2, move=OBSERVED_STEPS, destination=invalid)


class RoutedFrontierChild(FrontierChild):
    """Only wire observations vary: actual host START/STOP/WAL/Action stay on."""

    def __init__(self, journal, forward, lateral, height, *, terminal="ARRIVED",
                 next_shift=0, next_missing=False, next_walk=None):
        self.lateral = 0.
        self.height = 64
        self.displacement = (forward, lateral, height)
        self.next_shift, self.next_missing, self.next_walk = next_shift, next_missing, next_walk
        super().__init__(journal, forward, terminal)

    def emit(self, kind, request_id=None):
        self.seq += 1
        row = incoming(self.seq, site=self.site, kind=kind, z=self.z)
        snap = row["snapshot"]
        snap["position"].update(x=.5 + self.lateral, y=self.height)
        snap["time"]["time_of_day"] = 100 + self.tick
        if self.terminal_status is not None:
            terminal = dict(self.terminal_status)
            if terminal["status"] == "BLOCKED":
                terminal["cause"] = ("NO_ROUTE" if request_id.endswith(":next") else "SUPPORT")
            if request_id.endswith(":next") and self.next_walk is not None:
                terminal["next_walk"] = self.next_walk
            snap["destination_status"] = terminal
            self.terminal_status = None
        if request_id is not None:
            row["request_id"] = request_id
        self.inbox.put_nowait(parse_mineflayer_line(json.dumps(row), move=CONFIG_WITH_LOOK.move, look=True))

    async def send_observe(self, key, *, settled_step=None, destination=None):
        if ":watch:" in key:
            self.watch.append(key)
            self.tick += 20
            forward, lateral, height = self.displacement
            self.z += forward
            self.lateral += lateral
            self.height += height
            self.drive_end = self.status
            self.terminal_status = dict(target=TARGET, status=self.status)
            self.emit("probe", key)
            return
        if settled_step is not None:
            if self.next_missing:
                self.next_reads.append((key, settled_step, destination))
                return
            self.lateral += self.next_shift
        return await super().send_observe(key, settled_step=settled_step, destination=destination)


@pytest.mark.parametrize(("forward", "lateral", "height", "next_shift", "success"), [
    (15.5, 2.0, 0, 0, True),        # A real detour: not the legacy straight strip.
    (15.5, 1.5, 1, 0, True),        # A grounded step up followed by the matched stop.
    (15.5, 1.5, -3, 0, True),       # A grounded descent after the same linked stop.
    (15.5, 1.5, -2.5, 0, False),    # No success for an unsettled nonintegral Y.
    (16.0, 0, 0, 0, True),
    (15.35, 0, 1, 0, True),
    (15.349999, 0, 0, 0, False),    # Never round into arrival.
    (15.5, 4.5, 0, 0, False),       # Forward inside 16 but actual radial overshoot.
    (16.000001, 0, 0, 0, False),
    (-15.5, 0, 0, 0, False),        # Opposite direction is not arrival.
    (15.5, 1.5, 1, .01, False),     # Fresh linked pose disagrees with settled pose.
])
def test_frontier_common_route_requires_actual_direction_and_radial_settled_pose(
    tmp_path, monkeypatch, forward, lateral, height, next_shift, success,
):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "Explore.", []))
    child = RoutedFrontierChild(journal, forward, lateral, height, next_shift=next_shift)

    async def launch(*_args, **_kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
    monkeypatch.setattr(v02_move, "_RPC_S", 0.15)
    monkeypatch.setattr(v02_live, "_NEXT_PROBE_SECONDS", 0.15)

    async def scenario():
        world = LiveBody(CONFIG_WITH_LOOK, journal=journal, operations=frozenset({"MOVE", "LOOK"}))
        stop, worker, session = await started(root, WaitBackend(), world)
        try:
            action, ref = session.execution.action, session.execution._ref()
            result = await action.run(Skill("MOVE", "MOVE", "StepOpen", TARGET), ref)
            assert (result.outcome, result.reason) == (
                ("SUCCESS", "DESTINATION_ARRIVED") if success else ("UNKNOWN", "DESTINATION_UNCONFIRMED")
            )
            assert result.evidence["progress_blocks"] == pytest.approx(forward)
            assert result.evidence["horizontal_blocks"] == pytest.approx(math.hypot(forward, lateral + next_shift))
            assert child.sent == ["start", "stop"] and journal.ready()
            assert len(child.next_reads) == len(rows(journal.path)) == 1
            if success:
                assert session.perception.body_frame.frontier_arrival == (
                    TARGET, (.5 + lateral, 64 + height, .40625 + forward),
                )
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


@pytest.mark.parametrize(("preview", "next_missing"), [
    ("CANDIDATE", False), ("NO_LANE", False), ("UNKNOWN", True),
])
def test_frontier_stop_diagnostic_once_then_only_a_fresh_real_lane_can_reopen(
    tmp_path, monkeypatch, preview, next_missing,
):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "Explore.", []))
    child = RoutedFrontierChild(
        journal, 2, .2, 1, terminal="BLOCKED", next_missing=next_missing, next_walk=preview,
    )
    logged = []

    async def launch(*_args, **_kwargs):
        return child

    def emit(event, **data):
        if event == "world.move_settled":
            logged.append(data)

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
    monkeypatch.setattr(v02_move, "_RPC_S", 0.15)
    monkeypatch.setattr(v02_live, "_NEXT_PROBE_SECONDS", 0.15)
    monkeypatch.setattr(v02_live.trace, "emit", emit)

    async def scenario():
        world = LiveBody(CONFIG_WITH_LOOK, journal=journal, operations=frozenset({"MOVE", "LOOK"}))
        stop, worker, session = await started(root, WaitBackend(), world)
        try:
            action, ref = session.execution.action, session.execution._ref()
            result = await action.run(Skill("MOVE", "MOVE", "StepOpen", TARGET), ref)
            assert journal.ready() and child.sent == ["start", "stop"]
            assert not world._hold
            assert session.perception.body_frame.walk is None
            assert (result.outcome, result.reason) == (
                ("UNKNOWN", "DESTINATION_UNCONFIRMED") if next_missing else ("FAILED", "DESTINATION_BLOCKED")
            )
            event, = logged
            assert event["cause"] == "SUPPORT"  # Not the later terminal's NO_ROUTE.
            assert event["next_walk"] == (None if next_missing else preview)
            assert event["target"] == TARGET
            # Neither a preview nor a replay of the original permission opens the lane.
            child.site = child.offer(2)
            child.emit("move")
            await session.perception.wait_through(child.seq)
            assert session.perception.body_frame.walk is None
            # Only a *new* actual wire grant, at the now-grounded new height, qualifies.
            child.site = child.offer(child.seq + 1)
            child.site.update(dx=-1, dz=0)
            child.site["walk"]["control"] = "left"
            child.emit("move")
            await session.perception.wait_through(child.seq)
            view = session.perception.body_frame.walk
            assert view is not None and view.control == "left"
            assert session.perception.get("StepOpen").state.value == 1
            assert child.sent == ["start", "stop"] and len(rows(journal.path)) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())



@pytest.mark.parametrize("tamper", ["receipt", "pose_missing", "other_target"])
def test_frontier_action_rejects_success_without_matching_precise_pose(tmp_path, monkeypatch, tamper):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "Explore.", []))
    child = RoutedFrontierChild(journal, 15.5, 2, 1)

    async def launch(*_args, **_kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
    monkeypatch.setattr(v02_move, "_RPC_S", 0.15)
    monkeypatch.setattr(v02_live, "_NEXT_PROBE_SECONDS", 0.15)

    async def scenario():
        world = LiveBody(CONFIG_WITH_LOOK, journal=journal, operations=frozenset({"MOVE", "LOOK"}))
        observe, operate = world.observe, world.operate

        async def modified_observation():
            frame = await observe()
            if frame is not None and frame.frontier_arrival is not None:
                if tamper == "pose_missing":
                    return replace(frame, frontier_arrival=None)
                if tamper == "other_target":
                    return replace(frame, frontier_arrival=("frontier:1:16", frame.frontier_arrival[1]))
            return frame

        async def modified_result(*args, **kwargs):
            receipt = await operate(*args, **kwargs)
            if tamper == "receipt":
                assert receipt.outcome == "SUCCESS"
                return replace(receipt, forward=15.4, horizontal_distance=15.5)
            return receipt

        world.observe = modified_observation
        world.operate = modified_result
        stop, worker, session = await started(root, WaitBackend(), world)
        try:
            action, ref = session.execution.action, session.execution._ref()
            result = await action.run(Skill("MOVE", "MOVE", "StepOpen", TARGET), ref)
            assert (result.outcome, result.reason) == ("UNKNOWN", "UNMATCHED_DESTINATION")
            assert result.evidence is None
            assert journal.ready() and child.sent == ["start", "stop"]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())
