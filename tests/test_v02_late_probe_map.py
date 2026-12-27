"""A bounded set of known, late read replies survives successive local timeouts."""
import asyncio
from dataclasses import replace

import pytest

from adapters.mineflayer.v02_move import MoveHold
from adapters.mineflayer.v02_native import NativeChannel
from test_v02_b2_live_move import ScriptedChild


async def fixture():
    child = ScriptedChild(None)
    channel = NativeChannel(child)
    channel.accept(await channel.read())
    sent = []

    async def delay(key, **fields):
        sent.append(key)

    child.send_observe = delay
    return child, channel, sent


async def timeout_probe(channel, key, *, destination=None):
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(.01):
            await channel.probe(channel.epoch, key, destination=destination)


def test_multiple_timed_out_probes_correlate_fifo_without_settlement():
    async def run():
        child, channel, sent = await fixture()
        epoch = channel.epoch
        for key in ("r1:next", "r2:before"):
            await timeout_probe(channel, key)
        assert sent == ["r1:next", "r2:before"]
        assert channel._late_probes == {"r1:next": None, "r2:before": None}
        for key in sent:
            child.emit("probe", key)
            row = await channel.read()
            # A read-only validation is not acceptance, nor a result.
            assert key in channel._late_probes and channel._waiting is None
            channel.accept(row)
            assert key not in channel._late_probes
        assert channel.live and channel.epoch == epoch and channel._late_probes == {}
        # A duplicate late response is not reusable authority.
        child.emit("probe", "r1:next")
        with pytest.raises(MoveHold, match="unexpected native response"):
            await channel.read()
        assert not channel.live

    asyncio.run(run())


def test_duplicate_pending_probe_and_backlog_limit_refuse_before_write():
    async def run():
        child, channel, sent = await fixture()
        await timeout_probe(channel, "p0")
        with pytest.raises(MoveHold, match="still awaiting late"):
            await channel.probe(channel.epoch, "p0")
        assert sent == ["p0"]
        for i in range(1, 8):
            await timeout_probe(channel, f"p{i}")
        assert len(channel._late_probes) == len(sent) == 8
        with pytest.raises(MoveHold, match="backlog full"):
            await channel.probe(channel.epoch, "p8")
        assert len(sent) == 8
        # Neither an entry eviction nor an invented result.
        assert set(channel._late_probes) == set(sent)
        child.emit("probe", "p0")
        channel.accept(await channel.read())
        await timeout_probe(channel, "p8")
        assert len(channel._late_probes) == 8 and "p0" not in channel._late_probes
        assert sent[-1] == "p8"

    asyncio.run(run())


@pytest.mark.parametrize("replacement", ["body", "session"])
def test_stale_late_probe_cannot_cross_attachment(replacement):
    async def run():
        child, channel, _ = await fixture()
        epoch = channel.epoch
        await timeout_probe(channel, "old:next")
        if replacement == "body":
            child.emit("spawn")
            channel.accept(await channel.read())
            assert channel.epoch > epoch and not channel._late_probes
            child.emit("probe", "old:next")
        else:
            child.emit("probe", "old:next")
            row = child.inbox.get_nowait()
            child.inbox.put_nowait(replace(row, session_id="foreign"))
        with pytest.raises(MoveHold):
            await channel.read()
        assert not channel.live and not channel._late_probes

    asyncio.run(run())
