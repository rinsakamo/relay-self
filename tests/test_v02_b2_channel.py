"""Single-reader native response routing; no subprocess or live world."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from adapters.mineflayer.python_protocol import MineflayerEffectResult, parse_mineflayer_line
from adapters.mineflayer.v02_move import MoveHold
from adapters.mineflayer.v02_native import BoundMove, NativeChannel
from test_mineflayer_process_session import observation_line


def snapshot(seq, kind="health", key=None):
    data = json.loads(observation_line())
    data.update(seq=seq, kind=kind, session_id="native")
    if key is not None:
        data["request_id"] = key
    return parse_mineflayer_line(json.dumps(data))


class Child:
    def __init__(self):
        self.started = SimpleNamespace(session_id="native", seq=0)
        self.inbox = asyncio.Queue()
        self.readers = set()
        self.sent = []

    async def receive(self):
        self.readers.add(asyncio.current_task())
        return await self.inbox.get()

    async def send_observe(self, key):
        self.sent.append(key)

    async def send_set_control(self, key, **options):
        self.sent.append(key)

    async def send_clear_controls(self, key, *, witness):
        self.sent.append(key)


async def live_channel():
    channel = NativeChannel(Child())
    channel.child.inbox.put_nowait(snapshot(1, "spawn"))
    channel.accept(await channel.read())
    return channel


def test_probe_and_ack_do_not_steal_continuous_snapshots():
    async def case():
        channel = await live_channel()
        transport = BoundMove(channel, lambda _: None)
        enqueue = channel.child.inbox.put_nowait
        job = asyncio.create_task(transport.probe("request:before"))
        await asyncio.sleep(0)
        enqueue(snapshot(2))
        enqueue(snapshot(3, "probe", "request:before"))
        for seq in (2, 3):
            item = await channel.read()
            channel.accept(item)
            assert item.seq == seq
        assert await job is item
        pulse = asyncio.create_task(transport.pulse("request:start", "forward", 200))
        await asyncio.sleep(0)
        enqueue(
            MineflayerEffectResult("native", 4, "request:start", "set_control", "applied", None)
        )
        enqueue(snapshot(5))
        channel.accept(await channel.read())
        assert (await pulse).seq == 4 and channel.latest.seq == 5
        assert channel.child.readers == {asyncio.current_task()}

    asyncio.run(case())


def test_transition_interrupts_pending_operation_and_blocks_old_stop_on_new_body():
    async def case():
        channel = await live_channel()
        transport = BoundMove(channel, lambda _: None)
        pending = asyncio.create_task(transport.probe("request:before"))
        await asyncio.sleep(0)
        channel.child.inbox.put_nowait(snapshot(2, "death"))
        assert (await channel.read()).kind == "death"
        with pytest.raises(MoveHold):
            await pending
        channel.child.inbox.put_nowait(snapshot(3, "spawn"))
        channel.accept(await channel.read())
        with pytest.raises(MoveHold):
            await transport.stop("request:stop")
        assert channel.child.sent == ["request:before"]

    asyncio.run(case())


def test_concurrent_read_and_mismatched_probes_fail_closed():
    async def case():
        channel = await live_channel()
        job = asyncio.create_task(channel.read())
        pending = asyncio.create_task(channel.probe(channel.epoch, "request"))
        await asyncio.sleep(0)
        with pytest.raises(RuntimeError, match="one observation reader"):
            await channel.read()
        with pytest.raises(MoveHold, match="concurrent"):
            await channel.probe(channel.epoch, "other")
        channel.child.inbox.put_nowait(snapshot(2, "probe", "other"))
        with pytest.raises(MoveHold, match="unexpected"):
            await job
        with pytest.raises(MoveHold):
            await pending
        assert channel.child.sent == ["request"] and not channel.live

    asyncio.run(case())


def test_late_start_ack_cannot_be_used_as_a_stop_receipt():
    async def case():
        channel = await live_channel()
        transport = BoundMove(channel, lambda _: None)
        transport.before = snapshot(1, "probe", "a:before")
        pulse = asyncio.create_task(transport.pulse("a:start", "forward", 200))
        await asyncio.sleep(0)
        pulse.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pulse
        stop = asyncio.create_task(transport.stop("a:stop"))
        await asyncio.sleep(0)
        enqueue = channel.child.inbox.put_nowait
        enqueue(MineflayerEffectResult("native", 2, "a:start", "set_control", "applied", None))
        enqueue(snapshot(3))
        channel.accept(await channel.read())
        assert not stop.done()
        enqueue(MineflayerEffectResult("native", 4, "a:stop", "clear_controls", "applied", None))
        enqueue(snapshot(5))
        channel.accept(await channel.read())
        assert (await stop).seq == 4 and channel.child.sent == ["a:start", "a:stop"]

    asyncio.run(case())


@pytest.mark.parametrize("stop_proof", [True, False])
def test_same_turn_cancel_and_start_ack_still_send_stop_and_leave_hold(
    tmp_path, monkeypatch, stop_proof
):
    from adapters.mineflayer import v02_move
    from adapters.mineflayer.v02_move import MoveJournal, issue_move_dev
    from relay_v02.plugins import Ref
    from test_v02_a2 import until
    from test_v02_b2_move import rows

    async def case():
        monkeypatch.setattr(v02_move, "_RPC_S", 0.25)
        channel = await live_channel()
        journal = MoveJournal.create(tmp_path / "world.sqlite3", "self")
        ref = Ref("self", "runtime", "run", "request")
        move = asyncio.create_task(
            issue_move_dev(
                BoundMove(channel, lambda _: None),
                journal,
                ref,
                runtime_session="runtime",
                native_session="native",
                control="forward",
            )
        )
        enqueue = channel.child.inbox.put_nowait
        await until(lambda: channel.child.sent == ["request:before"])
        enqueue(snapshot(2, "probe", "request:before"))
        channel.accept(await channel.read())
        await until(lambda: channel.child.sent[-1] == "request:start")
        assert rows(journal.path) == [("request", "PREPARED_UNRESOLVED", None)]
        move.cancel()
        # No yield before the reader sees this valid response. The exchange has
        # not yet received CancelledError and cannot have installed a late key.
        enqueue(
            MineflayerEffectResult("native", 3, "request:start", "set_control", "applied", None)
        )
        enqueue(snapshot(4))
        channel.accept(await channel.read())
        assert not move.done()
        await until(lambda: channel.child.sent[-1] == "request:stop")
        if stop_proof:
            enqueue(
                MineflayerEffectResult(
                    "native", 5, "request:stop", "clear_controls", "applied", None
                )
            )
            enqueue(snapshot(6))
            channel.accept(await channel.read())
        with pytest.raises(asyncio.CancelledError if stop_proof else TimeoutError):
            await move
        assert channel.child.sent == ["request:before", "request:start", "request:stop"]
        assert not journal.ready()
        with pytest.raises(MoveHold):
            journal.reserve(Ref("self", "runtime", "other", "another"), "native", "forward")
        assert rows(journal.path) == [("request", "PREPARED_UNRESOLVED", None)]

    asyncio.run(case())
