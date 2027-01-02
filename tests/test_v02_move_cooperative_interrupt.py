"""A same-owner MOVE may yield to a new intention only after the real drain."""
import asyncio
import json
from dataclasses import replace
from itertools import count

import pytest

from adapters.mineflayer import v02_move
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerControlRelease, MineflayerObservation
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.decision import Skill
from relay_v02.storage import create
from test_v02_b1_stop import started
from test_v02_b2_move import rows
from test_v02_c_move_destination_runtime import CONFIG_WITH_LOOK, DestinationChild
from test_v02_frontier_move_wire import WaitBackend


class InterruptChild(DestinationChild):
    def __init__(self, journal, mode):
        super().__init__(journal, "shutdown")
        self.mode = mode
        self.stop_action = None

    async def receive(self):
        item = await super().receive()
        if isinstance(item, MineflayerObservation) and ":after:" in (item.request_id or ""):
            if self.mode != "missing_release":
                item = replace(item, snapshot=replace(item.snapshot,
                    control_release=MineflayerControlRelease(self.stop_action, item.snapshot.actor)))
        return item

    async def send_observe(self, key, *, settled_step=None, destination=None):
        if ":watch:" in key:
            self.watch.append(key)
            self.paused.set()
            await self.park.wait()
            self.site = None
            self.tick += 20
            self.z += .25
            self.emit("probe", key)
        else:
            await super().send_observe(key, settled_step=settled_step, destination=destination)

    async def send_clear_controls(self, key, *, witness):
        self.drive_end = "INTERRUPTED"
        self.stop_action = key
        if self.mode == "missing_stop":
            self.sent.append("stop")
        else:
            await super().send_clear_controls(key, witness=witness)


@pytest.mark.parametrize("mode", ["cooperative", "cooperative", "cooperative", "cancel", "missing_stop", "missing_release", "changed_owner"])
def test_interrupt_active_move(tmp_path, monkeypatch, mode):
    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "Escape.", []))
        child = InterruptChild(journal, mode)

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
        if mode == "missing_stop":
            monkeypatch.setattr(v02_move, "_RPC_S", .2)
        world = LiveBody(CONFIG_WITH_LOOK, journal=journal, operations=frozenset({"LOOK", "MOVE"}))
        stop, worker, session = await started(root, WaitBackend(), world)
        task = None
        try:
            ref = session.execution._ref()
            task = asyncio.create_task(session.execution.action.run(Skill("MOVE", "MOVE", "StepOpen", child.target), ref))
            await asyncio.wait_for(child.paused.wait(), 2)
            assert child.sent == ["start"] and not journal.ready()
            assert not world.interrupt_move(replace(ref, request_id="foreign"))
            assert not world.interrupt_move(replace(ref, request_id=ref.request_id + ":part:0"))
            if mode == "changed_owner":
                world.channel.epoch += 1
                assert not world.interrupt_move(ref)
            elif mode == "cancel":
                task.cancel()
                await asyncio.sleep(0)
            else:
                assert world.interrupt_move(ref)
                assert world.interrupt_move(ref)  # idempotent same owner
                assert child.sent == ["start"] and not task.done()
            child.park.set()
            result = await asyncio.wait_for(task, 3)
            if mode in {"missing_stop", "missing_release", "changed_owner"}:
                assert result.reason == "HOLD" and world.physical_authority_held
                assert not journal.ready() and not child.next_reads
                assert rows(journal.path)[0][1] == "PREPARED_UNRESOLVED"
            else:
                assert (result.outcome, result.reason) == ("FAILED", "DESTINATION_INTERRUPTED")
                assert journal.ready() and not world.physical_authority_held
                assert child.sent == ["start", "stop"] and len(child.next_reads) == 1
                assert rows(journal.path)[0][1] == "NATIVE_MOVE_SETTLED"
            assert not world.interrupt_move(ref)
        finally:
            child.park.set()
            stop.set()
            await asyncio.wait_for(worker, 3)
            if task is not None and not task.done():
                await task

    asyncio.run(scenario())


def test_interruption_before_start_discards_exact_reservation(tmp_path, monkeypatch):
    import threading

    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "Escape.", []))
        child = InterruptChild(journal, "cooperative")
        entered, proceed = threading.Event(), threading.Event()
        reserve = journal.reserve

        def gated(*args, **kwargs):
            reserve(*args, **kwargs)
            entered.set()
            assert proceed.wait(3)

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(journal, "reserve", gated)
        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        world = LiveBody(CONFIG_WITH_LOOK, journal=journal, operations=frozenset({"LOOK", "MOVE"}))
        stop, worker, session = await started(root, WaitBackend(), world)
        task = None
        try:
            ref = session.execution._ref()
            task = asyncio.create_task(session.execution.action.run(Skill("MOVE", "MOVE", "StepOpen", child.target), ref))
            assert await asyncio.to_thread(entered.wait, 2)
            assert not child.sent and not journal.ready()
            assert world.interrupt_move(ref)
            proceed.set()
            result = await asyncio.wait_for(task, 3)
            assert result.reason == "STOPPING_BEFORE_START"
            assert not child.sent and journal.ready() and not rows(journal.path)
            assert not world.interrupt_move(ref)
        finally:
            proceed.set()
            stop.set()
            await asyncio.wait_for(worker, 3)
            if task is not None and not task.done():
                await task

    asyncio.run(scenario())


def test_interruption_wakes_one_direct_pulse(tmp_path, monkeypatch):
    from test_v02_c_walk_native import CONFIGURED
    from test_v02_reflex_directional_native import DirectedReadChild
    from test_v02_reflex_evasion import PendingChoice

    class DirectChild(DirectedReadChild):
        def __init__(self, journal):
            super().__init__(journal, "alternate")
            self.stop_action = None
            self.start_seen = asyncio.Event()

        async def send_set_control(self, key, **fields):
            await super().send_set_control(key, **fields)
            self.start_seen.set()

        async def send_clear_controls(self, key, **fields):
            self.stop_action = key
            await super().send_clear_controls(key, **fields)

        async def receive(self):
            item = await super().receive()
            if isinstance(item, MineflayerObservation) and ":after:" in (item.request_id or ""):
                item = replace(item, snapshot=replace(item.snapshot,
                    control_release=MineflayerControlRelease(self.stop_action, item.snapshot.actor)))
            return item

    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "Escape.", []))
        child = DirectChild(journal)
        async def launch(*args, **kwargs):
            return child
        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
        world = LiveBody(CONFIGURED, journal=journal, operations=frozenset({"MOVE"}))
        backend = PendingChoice(choose_move=False)
        stop, worker, session = await started(root, backend, world)
        try:
            await asyncio.wait_for(backend.selecting.wait(), 2)
            ref = session.execution._ref()
            task = asyncio.create_task(world.operate_reflex_retreat((1., 0.), ref, lambda *_: True))
            await asyncio.wait_for(child.start_seen.wait(), 2)
            assert world.interrupt_move(ref)
            result = await asyncio.wait_for(task, 3)
            # Input applied and independently released; interruption need
            # not establish an ordinary settled MOVE or arrival.
            assert result.reason == "REFLEX_INPUT_RELEASED"
            assert child.sent == ["start", "stop"] and journal.ready()
            [(_, state, raw)] = rows(journal.path)
            proof = json.loads(raw)
            assert state == "NATIVE_MOVE_SETTLED" and proof["reflex_input_released"] is True
            assert len(proof["after"]) == 1 and proof["control_release"]["action_id"] == ref.request_id + ":stop"
            assert not world.interrupt_move(ref)
        finally:
            backend.answer.set()
            child.finish.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())
