"""MOVE watch failure cannot establish pose or block a positively retired writer."""
import asyncio
import sqlite3
from dataclasses import replace
from itertools import count

import pytest

from adapters.mineflayer import v02_move
from adapters.mineflayer.python_protocol import MineflayerActor, MineflayerControlRelease
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_move import MoveHold, issue_move_dev
from test_v02_b2_move import rows
from test_v02_retirement_ledger import ACTOR, REF, ack, archive, observation


class WatchTransport:
    def __init__(self, journal, mode):
        self.journal, self.mode = journal, mode
        self.events = []
        self.next_seq = 6

    async def probe(self, request):
        self.events.append(request)
        suffix = request.removeprefix(REF.request_id + ":")
        if suffix == "before":
            return observation(3, suffix)
        release = None if self.mode == "missing-proof" else MineflayerControlRelease("move:stop", ACTOR)
        row = observation(self.next_seq, suffix, release=release)
        self.next_seq += 1
        if self.mode == "wrong-proof":
            row = replace(row, request_id="other:" + suffix, snapshot=replace(
                row.snapshot, control_release=MineflayerControlRelease("other:stop", ACTOR)))
        if self.mode == "new-body":
            other = MineflayerActor(11, 1)
            row = replace(row, snapshot=replace(row.snapshot, actor=other,
                control_release=MineflayerControlRelease("move:stop", other)))
        return row

    async def pulse(self, action_id, control, milliseconds):
        assert (action_id, control, milliseconds) == ("move:start", "forward", 200)
        assert not self.journal.ready()
        self.events.append(action_id)
        return ack("start", "set_control", 4)

    async def stop(self, action_id):
        assert action_id == "move:stop"
        self.events.append(action_id)
        receipt = ack("stop", "clear_controls", 5)
        return replace(receipt, action_id="other:stop") if self.mode == "bad-stop" else receipt

    async def watch(self):
        self.events.append("watch")
        if self.mode == "watch-hold":
            raise MoveHold("synthetic continuous MOVE local watchdog elapsed")
        raise TimeoutError("synthetic read-only destination watch elapsed")


@pytest.mark.parametrize("mode,released", [
    ("watch-timeout", True), ("watch-hold", True), ("missing-proof", False),
    ("wrong-proof", False), ("new-body", False), ("bad-stop", False),
])
def test_watch_failure_only_retires_after_exact_start_stop_release(tmp_path, mode, released):
    async def scenario():
        journal = EffectJournal.create(tmp_path / "ledger.sqlite3", "self")
        body = WatchTransport(journal, mode)
        operation = issue_move_dev(body, journal, REF, runtime_session="runtime",
                                   native_session="native", control="forward", wait_for_release=body.watch)
        if released:
            result = await operation
            assert result.released_without_pose and len(result.after) == 1
            assert result.after[0].request_id == "move:after:0"
            assert journal.ready() and not rows(journal.path)
            table, original, outcome, reason, proof = archive(journal)
            assert (table, outcome, reason) == ("moves", "UNKNOWN", "CONTROL_RELEASED")
            assert original[0] == REF.request_id
            assert (proof["before"], proof["start"], proof["stop"], proof["probe"]) == (3, 4, 5, 6)
            assert proof["probe_id"] == "move:after:0"
            assert not journal.confirmed_move(REF, "native", "forward")
            with pytest.raises(MoveHold):
                journal.reserve(REF, "native", "forward", step=observation(3, "before"))
            assert journal.ready()
        else:
            with pytest.raises((MoveHold, TimeoutError)):
                await operation
            assert not journal.ready() and rows(journal.path)[0][1] == "PREPARED_UNRESOLVED"
            with sqlite3.connect(journal.path) as db:
                exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='retired_operations'").fetchone()
                assert exists is None or db.execute("SELECT count(*) FROM retired_operations").fetchone() == (0,)
        expected = ["move:before", "move:start", "watch", "move:stop"]
        if mode != "bad-stop":
            expected.append("move:after:0")
        assert body.events == expected  # Never repeat START or STOP.

    asyncio.run(scenario())


@pytest.mark.parametrize("release", [True, False])
def test_exhausted_pose_window_never_promotes_release_to_arrival(tmp_path, monkeypatch, release):
    async def scenario():
        journal = EffectJournal.create(tmp_path / "ledger.sqlite3", "self")
        body = WatchTransport(journal, "watch-timeout" if release else "missing-proof")
        # The actual world tick stays constant while the host monotonic clock
        # advances; no physical settling window can complete from these facts.
        monkeypatch.setattr(v02_move, "_MAX_PROBES", 3)
        monkeypatch.setattr(v02_move, "monotonic_ns", count(100_000_000, 100_000_000).__next__)
        operation = issue_move_dev(body, journal, REF, runtime_session="runtime",
                                   native_session="native", control="forward", wait_for_release=lambda: asyncio.sleep(0))
        if release:
            result = await operation
            assert result.released_without_pose and journal.ready()
            assert archive(journal)[2:4] == ("UNKNOWN", "CONTROL_RELEASED")
            assert not journal.confirmed_move(REF, "native", "forward")
        else:
            with pytest.raises(MoveHold):
                await operation
            assert not journal.ready() and rows(journal.path)[0][1] == "PREPARED_UNRESOLVED"
        assert body.events[:3] == ["move:before", "move:start", "move:stop"]
        assert body.events.count("move:stop") == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("mode,released", [
    ("valid", True), ("missing-proof", False), ("wrong-proof", False),
    ("new-body", False), ("bad-stop", False), ("bad-start", False),
    ("stale-owner", False),
])
def test_uncertain_start_rejection_retires_only_matching_independent_release(tmp_path, mode, released):
    class RejectedTransport(WatchTransport):
        async def pulse(self, action_id, control, milliseconds):
            row = await super().pulse(action_id, control, milliseconds)
            return replace(row, result="rejected", error="move_start_SITE_SOURCE_CHANGED",
                           action_id="other:start" if mode == "bad-start" else action_id)

        def release_current(self, probe):
            return mode != "stale-owner"

    async def scenario():
        journal = EffectJournal.create(tmp_path / "ledger.sqlite3", "self")
        body = RejectedTransport(journal, mode)
        operation = issue_move_dev(body, journal, REF, runtime_session="runtime",
                                   native_session="native", control="forward", wait_for_release=body.watch)
        if released:
            result = await operation
            assert result.start.result == "rejected"
            assert result.released_without_pose and len(result.after) == 1
            assert journal.ready() and not rows(journal.path)
            table, original, outcome, reason, proof = archive(journal)
            assert (table, outcome, reason) == ("moves", "UNKNOWN", "CONTROL_RELEASED")
            assert original[0] == REF.request_id and proof["start_result"] == "rejected"
            assert proof["probe_id"] == "move:after:0"
            assert not journal.confirmed_move(REF, "native", "forward")
            with pytest.raises(MoveHold):
                journal.reserve(REF, "native", "forward", step=observation(3, "before"))
        else:
            with pytest.raises(MoveHold):
                await operation
            assert not journal.ready() and rows(journal.path)[0][1] == "PREPARED_UNRESOLVED"
        expected = ["move:before", "move:start", "move:stop"]
        if mode not in ("bad-stop", "bad-start"):
            expected.append("move:after:0")
        assert body.events == expected
    asyncio.run(scenario())


@pytest.mark.parametrize("case,allowed", [
    ("fresh-direct", True), ("legacy", False), ("future", False),
    ("issued", False), ("route-only", False), ("different-direction", False),
])
def test_before_probe_can_reserve_only_current_short_direct_grant(tmp_path, case, allowed):
    from test_v02_c_walk_native import offer, wire

    direct = replace(wire(3, offer(3), kind="probe"), request_id="move:before")
    # The protocol normally filters future and ill-typed grants before they
    # reach the journal. Exercise its independent last boundary as well.
    foot = direct.snapshot.footing
    control = "left"
    if case == "legacy":
        direct = observation(3, "before")
        foot = replace(direct.snapshot.footing, source_seq=3)
        control = "forward"
    elif case == "future":
        foot = replace(foot, source_seq=4)
    elif case == "issued":
        foot = replace(foot, issued=True)
    elif case == "route-only":
        foot = replace(foot, walk=replace(foot.walk, route_only=True))
    elif case == "different-direction":
        control = "right"
    journal = EffectJournal.create(tmp_path / "ledger.sqlite3", "self")
    if case == "future":
        from adapters.mineflayer.python_protocol import MineflayerAdapterProtocolError
        with pytest.raises(MineflayerAdapterProtocolError):
            replace(direct, snapshot=replace(direct.snapshot, footing=foot))
        assert journal.ready() and not rows(journal.path)
        return
    direct = replace(direct, snapshot=replace(direct.snapshot, footing=foot))
    if allowed:
        journal.reserve(REF, "native", control, step=direct)
        assert not journal.ready()
        journal.discard_unissued(REF, "native", control, step=direct)
        assert journal.ready()
    else:
        with pytest.raises(MoveHold):
            journal.reserve(REF, "native", control, step=direct)
        assert journal.ready() and not rows(journal.path)
