"""A bounded shield command may release after L1 has finished stopping."""
import asyncio

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerEffectResult
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records
from test_v02_brace_native_runtime import ShieldHazardChild
from test_v02_c_walk_native import CONFIGURED
from test_v02_reflex_evasion import AlwaysDefer


class DeferredReleaseChild(ShieldHazardChild):
    """Queue command normally, then independently deliver its terminal evidence.

    Simulates the actual Native serial command queue: BRACE action is bounded,
    subsequent observe waits behind it. No new command or second physical input.
    """
    def __init__(self, journal, mode):
        super().__init__(journal, mode)
        self.proof_requested = asyncio.Event()
        self.reader_cancelled = asyncio.Event()
        self.proof_key = None

    async def receive(self):
        try:
            return await super().receive()
        except asyncio.CancelledError:
            self.reader_cancelled.set()
            raise

    async def send_brace(self, key, *, witness):
        assert records(self.journal)[0][:3] == ("BRACE", "self", "PREPARED_UNRESOLVED")
        assert key == witness[:-7] + ":brace_item"
        self.command = key
        self.sent.append(key)
        self.issued.set()

    async def send_observe(self, key, **kwargs):
        if key.endswith(":effect_release:brace_item"):
            assert self.proof_key is None
            self.proof_key = key
            self.probes.append(key)
            self.proof_requested.set()
            return
        await super().send_observe(key, **kwargs)

    def deliver_terminal(self):
        assert self.proof_key is not None and self.command is not None
        self.seq += 1
        self.inbox.put_nowait(MineflayerEffectResult(
            "native", self.seq, self.command, "brace_item", "applied", None))
        self.emit("probe", self.proof_key)
        return self.seq


@pytest.mark.parametrize("mode", ["released-unknown", "missing-release"])
def test_brace_stop_keeps_reader_for_late_independent_release(tmp_path, monkeypatch, mode):
    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "慎重。", []))
        child = DeferredReleaseChild(journal, mode)
        body = LiveBody(CONFIGURED, journal=journal, operations=frozenset({"MOVE"}))

        async def launch(*_args, **_kw):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        stop, worker, session = await started(root, AlwaysDefer(), body)
        execution = next(task for task in asyncio.all_tasks() if task.get_name() == "execution")
        try:
            await until(lambda: session.perception.body_frame.defense_available is True)
            swing = child.swing()
            await session.perception.wait_through(swing)
            await asyncio.wait_for(child.issued.wait(), 2)
            assert len(child.sent) == 1 and not journal.ready()
            # User stops while the bounded physical command is still running:
            # its late ACK is not evidence of success. Only the matching
            # operationally independent release, delivered after ordinary
            # cognition/Execution has stopped, may retire the writer.
            stop.set()
            await asyncio.wait_for(child.proof_requested.wait(), 2)
            await asyncio.wait_for(asyncio.shield(execution), 2)
            await asyncio.sleep(0)
            reader_was_cancelled = child.reader_cancelled.is_set()
            terminal = child.deliver_terminal()
            await asyncio.wait_for(worker, 4)
            ended = [r for r in events(session, "RUN_ENDED") if r.get("pattern_id") == "BRACE"]
            assert len(ended) == 1 and ended[0]["outcome"] == "UNKNOWN"
            if mode == "released-unknown":
                assert not reader_was_cancelled and session.perception.sequence >= terminal, (
                    "reader stopped before pending release", child.reader_cancelled.is_set(),
                    session.perception.sequence, terminal, ended[0]["reason"], records(journal),
                )
                assert ended[0]["reason"] == "EFFECT_AUTHORITY_RELEASED"
                assert journal.ready() and not records(journal) and body.restart_safe
            else:
                assert not journal.ready() and records(journal)[0][2] == "PREPARED_UNRESOLVED"
                assert not body.restart_safe
            assert len(child.sent) == 1
        finally:
            stop.set()
            child.finish.set()
            child.finish_brace.set()
            if not worker.done():
                await asyncio.wait_for(worker, 4)
    asyncio.run(scenario())
