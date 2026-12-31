"""Read-only pose timeout is distinct from a possible unreleased physical writer."""
import asyncio
import sqlite3
from dataclasses import replace
from itertools import count

import pytest

from adapters.mineflayer import v02_live, v02_move
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerControlRelease,
    MineflayerEffectResult,
    MineflayerObservation,
)
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from adapters.mineflayer.v02_move import MoveHold
from relay_v02.decision import Skill
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import started
from test_v02_b2_move import rows
from test_v02_c_move_destination_runtime import CONFIG_WITH_LOOK
from test_v02_frontier_move_wire import TARGET, RoutedFrontierChild, WaitBackend
from test_v02_retirement_ledger import archive


class RecordingBackend(WaitBackend):
    def __init__(self):
        self.prompts = []

    async def select(self, prompt, identifiers):
        self.prompts.append(prompt)
        return await super().select(prompt, identifiers)


class ReleaseChild(RoutedFrontierChild):
    def __init__(self, journal, mode, *, delayed):
        super().__init__(journal, 15.5, 0, 0)
        self.mode = mode
        self.delayed = delayed
        self.delay = .3
        self.stop_action = None
        self.delayed_seq = None

    async def receive(self):
        item = await super().receive()
        if isinstance(item, MineflayerEffectResult) and item.effect == "clear_controls":
            self.stop_action = item.action_id
        if not isinstance(item, MineflayerObservation):
            return item
        key = item.request_id or ""
        world_epoch = 2 if key.endswith(":after:1") else 1
        # The synthetic adapter's observed scope is independent of the
        # actor/id. A dimension epoch transition vetoes retained release.
        if self.mode == "world_changed" and (key.endswith(":before") or key.endswith(":after:1")):
            item = replace(item, snapshot=replace(item.snapshot,
                observed_objects=ObservedObjects("minecraft:overworld", world_epoch,
                    (ObservedBlock(0, 63, 0, "grass_block"),), ())))
        if ":after:" in key:
            if self.mode not in {"missing", "revoked"} or (
                self.mode == "revoked" and key.endswith(":after:0")
            ):
                release = MineflayerControlRelease(self.stop_action, item.snapshot.actor)
                item = replace(item, snapshot=replace(item.snapshot, control_release=release))
            if key.endswith(self.delayed):
                self.delayed_seq = item.seq
                await asyncio.sleep(self.delay)
        return item

    async def send_observe(self, key, *, settled_step=None, destination=None):
        if settled_step is not None:
            with sqlite3.connect(self.journal.path) as db:
                exists = db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='retired_operations'"
                ).fetchone()
                if exists and db.execute("SELECT count(*) FROM retired_operations").fetchone()[0]:
                    # A released UNKNOWN may close the drive exactly once,
                    # but no later observation may promote it to arrival.
                    assert self.journal.ready() and not rows(self.journal.path)
                    assert (settled_step, destination) == (self.source, self.target)
                    self.probes.append(key)
                    self.next_reads.append((key, settled_step, destination))
                    self.site = None
                    self.terminal_status = dict(target=self.target, status="ARRIVED")
                    self.emit("probe", key)
                    return
        await super().send_observe(key, settled_step=settled_step, destination=destination)


@pytest.mark.parametrize(("mode", "phase", "released", "outer"), [
    ("matched", ":after:2", True, False),
    ("missing", ":after:2", False, False),
    ("revoked", ":after:2", False, False),
    ("world_changed", ":after:2", False, False),
    ("matched", ":after:0", False, False),  # ACK only, not an accepted release.
    ("matched", ":after:1", True, True),   # Outer sampling deadline, not inner RPC.
])
def test_move_release_timeout_through_runtime(
    tmp_path, monkeypatch, mode, phase, released, outer,
):
    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "Explore.", []))
        child = ReleaseChild(journal, mode, delayed=phase)

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        if outer:
            monkeypatch.setattr(v02_move, "_RPC_S", .8)
            monkeypatch.setattr(v02_move, "_SETTLING_NS", 200_000_000)
        else:
            monkeypatch.setattr(v02_move, "_RPC_S", .15)
            monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
        # Subsequent independent read is not the intentionally timed out probe.
        monkeypatch.setattr(v02_live, "_NEXT_PROBE_SECONDS", 1.5)
        world = LiveBody(CONFIG_WITH_LOOK, journal=journal, operations=frozenset({"LOOK", "MOVE"}))
        backend = RecordingBackend()
        stop, worker, session = await started(root, backend, world)
        try:
            ref = session.execution._ref()
            result = await session.execution.action.run(Skill("MOVE", "MOVE", "StepOpen", TARGET), ref)
            assert child.sent == ["start", "stop"]
            assert result.outcome == "UNKNOWN"
            assert child.delayed_seq is not None
            if released:
                assert result.reason == "DESTINATION_UNCONFIRMED"
                assert journal.ready() and not rows(journal.path)
                operation, original, outcome, reason, proof = archive(journal)
                assert (operation, outcome, reason) == ("moves", "UNKNOWN", "CONTROL_RELEASED")
                assert proof["probe"] < child.delayed_seq
                assert original[5] == "PREPARED_UNRESOLVED"
                assert world.confirmed_available("MOVE", ref.self_id, ref.session_id)
                assert len(child.next_reads) == 1
                assert session.perception.body_frame.frontier_arrival is None
                with pytest.raises(MoveHold):
                    journal.reserve(replace(ref, request_id=original[0]), child.started.session_id, "forward")
                assert journal.ready()
                # A genuinely new current grant is a normal decision
                # opportunity, not a retry of the timed-out MOVE.
                count_before = len(backend.prompts)
                child.site = child.offer(child.seq + 1)
                child.emit("move")
                await session.perception.wait_through(child.seq)
                await until(lambda: len(backend.prompts) > count_before)
                assert child.sent == ["start", "stop"]
            else:
                assert result.reason == "HOLD" and world.physical_authority_held
                assert not journal.ready() and rows(journal.path)[0][1] == "PREPARED_UNRESOLVED"
                assert not child.next_reads
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
        if released:
            assert EffectJournal(journal.path, ref.self_id).ready()

    asyncio.run(scenario())


@pytest.mark.parametrize("released", [True, False])
def test_rejected_frontier_start_resumes_only_after_control_release(tmp_path, monkeypatch, released):
    """The v19 FRONTIER rejection, distinct from a known successful START."""
    class RejectedFrontier(ReleaseChild):
        async def send_set_control(self, key, **fields):
            self.source = self.site["source_seq"]
            self.site = None
            self.pulses.append(key.rsplit(":", 1)[0])
            self.sent.append("start")
            self.seq += 1
            self.inbox.put_nowait(MineflayerEffectResult(
                self.started.session_id, self.seq, key, "set_control", "rejected",
                "move_start_SITE_SOURCE_CHANGED", None,
            ))

        async def send_observe(self, key, *, settled_step=None, destination=None):
            if settled_step is not None:
                assert self.journal.ready() and not rows(self.journal.path)
                self.probes.append(key)
                self.next_reads.append((key, settled_step, destination))
                self.site = None
                # No drive was admitted, so there need not be any Native
                # arrival or destination result on the linked release read.
                self.emit("probe", key)
                return
            await super().send_observe(key, settled_step=settled_step, destination=destination)

    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "Explore.", []))
        child = RejectedFrontier(journal, "matched" if released else "missing", delayed="never")
        async def launch(*args, **kwargs):
            return child
        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
        world = LiveBody(CONFIG_WITH_LOOK, journal=journal, operations=frozenset({"LOOK", "MOVE"}))
        backend = RecordingBackend()
        stop, worker, session = await started(root, backend, world)
        try:
            action, ref = session.execution.action, session.execution._ref()
            result = await action.run(Skill("MOVE", "MOVE", "StepOpen", TARGET), ref)
            assert child.sent == ["start", "stop"] and not child.watch
            assert result.outcome == "UNKNOWN"
            if released:
                assert result.reason == "DESTINATION_UNCONFIRMED"
                assert result.terminal_observed and result.settled_frame is None
                assert result.evidence["control_released"] is True
                assert result.evidence["pose_confirmed"] is False
                assert journal.ready() and not world.physical_authority_held
                assert archive(journal)[4]["start_result"] == "rejected"
                assert len(child.next_reads) == 1
                assert session.perception.body_frame.frontier_arrival is None
                # Mere replay is not a new decision opportunity.
                child.site = child.offer(2)
                child.emit("move")
                await session.perception.wait_through(child.seq)
                assert session.perception.body_frame.walk is None
                count_before = len(backend.prompts)
                # New, independently observed different direction.
                child.site = child.offer(child.seq + 1)
                child.site.update(dx=-1, dz=0)
                child.site["walk"]["control"] = "left"
                child.emit("move")
                await session.perception.wait_through(child.seq)
                await until(lambda: len(backend.prompts) > count_before)
                assert session.perception.body_frame.walk is not None
                assert child.sent == ["start", "stop"]
            else:
                assert result.reason == "HOLD" and world.physical_authority_held
                assert not journal.ready() and not child.next_reads
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())
