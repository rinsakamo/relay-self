"""Only pre-reservation read timeout can release a live native operation."""
import asyncio
import sqlite3
from itertools import count

import pytest

from adapters.mineflayer import v02_move, v02_sleep
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from adapters.mineflayer.v02_native import NativeChannel
from relay_v02.decision import Skill
from relay_v02.storage import create
from test_v02_adjacent_wall_route_plan import WallChild
from test_v02_b1_stop import started
from test_v02_frontier_move_wire import TARGET, WaitBackend


@pytest.mark.parametrize("operation", ["MOVE", "DIG"])
@pytest.mark.parametrize("fault", ["late", "ledger", "epoch", "pending_mutation"])
def test_preflight_read_has_no_write_and_reopens_only_with_current_evidence(
    tmp_path, monkeypatch, operation, fault,
):
    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "慎重に移動する。", []))
        child = WallChild(journal, "tight")
        receive = child.receive
        delayed = []
        release = asyncio.Event()
        armed = False

        async def receive_with_gate():
            row = await receive()
            key = getattr(row, "request_id", None)
            if armed and key and key.endswith(":before") and not delayed:
                delayed.append(row.seq)
                await release.wait()
            return row

        child.receive = receive_with_gate

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
        normal_rpc = v02_move._RPC_S
        # Ordinary checked effects have the Action deadline rather than MOVE's
        # shorter probe deadline. Inject the same read-only deadline here.
        probe = NativeChannel.probe

        async def bounded(self, epoch, key, **fields):
            async with asyncio.timeout(.10 if armed and key.endswith(":before") else 1.5):
                return await probe(self, epoch, key, **fields)

        if operation != "MOVE" or fault in ("epoch", "pending_mutation"):
            # Direct MOVE uses the actual production _bounded deadline, not
            # the synthetic effect-level wrapper.
            monkeypatch.setattr(NativeChannel, "probe", bounded)
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"MOVE", "LOOK", "DIG"}))
        stop, worker, session = await started(root, WaitBackend(), body)
        action = session.execution.action
        try:
            skill = Skill("MOVE", "MOVE", "StepOpen", TARGET)
            if operation == "DIG":
                initial = await action.run(skill, session.execution._ref())
                assert initial.reason == "DESTINATION_BLOCKED"
                choice = next(item for item in session.perception.body_frame.terrain_choices
                              if item.operation == "DIG")
                skill = Skill("DIG", "DIG", "Object", choice.target)
            baseline = list(child.sent)
            ready = journal.ready
            if fault == "ledger":
                monkeypatch.setattr(journal, "ready", lambda: False)
            if fault in ("epoch", "pending_mutation"):
                # An attachment transition or unresolved earlier effect while
                # the deadline was pending cannot give positive owner proof.
                async def changed(self, epoch, key, **fields):
                    try:
                        return await bounded(self, epoch, key, **fields)
                    except TimeoutError:
                        if fault == "epoch":
                            self.epoch += 1
                        else:
                            self._late_effect = ("foreign:effect", "dig_block")
                        raise
                monkeypatch.setattr(NativeChannel, "probe", changed)
            # Only the deliberate fault uses the artificial short deadline.
            # The normal MOVE used to prepare a DIG and the subsequent fresh
            # request must use the actual product timeout, especially under
            # a concurrent CPU suite. The delayed-read gate stays intact.
            if operation == "MOVE":
                monkeypatch.setattr(v02_move, "_RPC_S", .15)
            armed = True
            first = await action.run(skill, session.execution._ref())
            armed = False
            monkeypatch.setattr(v02_move, "_RPC_S", normal_rpc)
            assert child.sent == baseline and delayed
            with sqlite3.connect(journal.path) as db:
                assert all(not db.execute(f"SELECT 1 FROM {table} WHERE state='PREPARED_UNRESOLVED'").fetchone()
                           for table in ("moves", "effects"))
            if fault != "late":
                assert first.reason == "HOLD" and body.physical_authority_held
                assert not body.confirmed_available(operation, session.perception.self_id, session.perception.session_id)
                return
            assert (first.outcome, first.reason) == (None, "BUSY") and ready()
            assert not body.physical_authority_held
            assert not body.confirmed_available(operation, session.perception.self_id, session.perception.session_id)
            blocked = await body.operate(operation, skill.target, session.execution._ref())
            assert blocked.reason == "BUSY" and child.sent == baseline
            release.set()
            await session.perception.wait_through(delayed[0])
            assert body.channel.live and not body.channel._late_probes
            assert body.confirmed_available(operation, session.perception.self_id, session.perception.session_id)
            second = await action.run(skill, session.execution._ref())
            assert (second.reason == "DESTINATION_BLOCKED" if operation == "MOVE" else
                    second.reason == "OBSERVED_BLOCK_REMOVAL")
            assert not body.physical_authority_held and journal.ready()
            assert child.sent[len(baseline):] == (["start", "stop"] if operation == "MOVE" else ["dig_block"])
        finally:
            release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


def test_preflight_sleep_busy_reopens_normal_select_on_accepted_read(tmp_path, monkeypatch):
    from test_v02_a2 import until
    from test_v02_b1_stop import events
    from test_v02_c_sleep import SETTINGS, SelectSleep, SleepChild

    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "fixture", []))
        child = SleepChild(journal, "natural")
        receive = child.receive
        delayed = []
        release = asyncio.Event()

        async def receive_with_gate():
            row = await receive()
            key = getattr(row, "request_id", None)
            if key and key.endswith(":before") and not delayed:
                delayed.append(row.seq)
                await release.wait()
            return row

        child.receive = receive_with_gate

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        monkeypatch.setattr(v02_sleep, "_REST_TIMEOUT", .14)
        monkeypatch.setattr(v02_sleep, "_SAMPLE_DELAY", .025)
        probe = NativeChannel.probe

        async def bounded(self, epoch, key, **fields):
            async with asyncio.timeout(.10 if key.endswith(":before") else 1.5):
                return await probe(self, epoch, key, **fields)

        monkeypatch.setattr(NativeChannel, "probe", bounded)
        body = LiveBody(SETTINGS, journal=journal, operations=frozenset({"SLEEP"}))
        backend = SelectSleep()
        stop, worker, session = await started(root, backend, body)
        try:
            await until(lambda: bool(events(session, "RUN_ENDED")))
            (first,) = events(session, "RUN_ENDED")
            assert first["reason"] == "BUSY" and first["outcome"] is None
            assert "SLEEP" in session.execution.busy
            assert not child.sent and journal.ready() and not body.physical_authority_held
            assert len(backend.offered) == 1 and not body.confirmed_available(
                "SLEEP", session.perception.self_id, session.perception.session_id,
            )
            release.set()
            await until(lambda: any(e["reason"] == "OBSERVED_SLEEP" for e in events(session, "RUN_ENDED")))
            assert "SLEEP" not in session.execution.busy and len(backend.offered) >= 2
            assert child.sent == ["sleep"] and journal.ready() and not body.physical_authority_held
        finally:
            release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


def test_independent_same_body_read_requalifies_without_waiting_for_old_probe(tmp_path, monkeypatch):
    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "fixture", []))
        child = WallChild(journal, "tight")
        send = child.send_observe
        withheld = []

        async def send_observe(key, **fields):
            if key.endswith(":before") and not withheld:
                withheld.append(key)
                return  # Native simply hasn't returned the read-only probe.
            await send(key, **fields)

        child.send_observe = send_observe

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
        normal_rpc = v02_move._RPC_S
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"MOVE", "LOOK", "DIG"}))
        stop, worker, session = await started(root, WaitBackend(), body)
        try:
            skill = Skill("MOVE", "MOVE", "StepOpen", TARGET)
            monkeypatch.setattr(v02_move, "_RPC_S", .10)  # Intentional withheld read only.
            first = await session.execution.action.run(skill, session.execution._ref())
            monkeypatch.setattr(v02_move, "_RPC_S", normal_rpc)
            assert first.reason == "BUSY" and body.channel._late_probes == {withheld[0]: None}
            assert journal.ready() and not child.sent and not body.physical_authority_held
            child.emit("move")  # Independently accepted current same-body frame.
            await session.perception.wait_through(child.seq)
            assert body.confirmed_available("MOVE", session.perception.self_id, session.perception.session_id)
            assert body.channel._late_probes == {withheld[0]: None}
            second = await session.execution.action.run(skill, session.execution._ref())
            assert second.reason == "DESTINATION_BLOCKED"
            assert child.sent == ["start", "stop"] and journal.ready()
            # The first read still cannot settle a different request.
            child.emit("probe", withheld[0])
            await session.perception.wait_through(child.seq)
            assert body.channel.live and not body.channel._late_probes and not body.physical_authority_held
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())
