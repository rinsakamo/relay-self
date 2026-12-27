"""Separate CPU review: LOOK no physical writer yet failed observation.

Expected after scoped LOOK terminal-authority implementation. Old source
rejects the marker; no proof remains a legitimate conservative HOLD.
"""
import asyncio
import sqlite3

import pytest

from adapters.mineflayer.python_protocol import MineflayerEffectResult
from adapters.mineflayer.v02_effects import EffectJournal, perform_effect
from adapters.mineflayer.v02_look import look_binding
from adapters.mineflayer.v02_move import MoveHold
from adapters.mineflayer.v02_native import NativeChannel
from relay_v02.plugins import Ref
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b2_live_effects import records
from test_v02_c_look import LookChild


class CertifiedReadOnlyLook(LookChild):
    def __init__(self, journal, mode, released):
        self.released = released
        super().__init__(journal, mode)

    def ack(self, key, kind):
        self.seq += 1
        self.inbox.put_nowait(MineflayerEffectResult(
            "native", self.seq, key, kind, "applied", None,
            authority_released=True if self.released else None,
        ))


@pytest.mark.parametrize("mode", ["ack-only", "after-ack", "after-ack-same-position"])
@pytest.mark.parametrize("released", [True, False])
def test_terminal_read_without_matching_sight_is_never_success(tmp_path, mode, released):
    async def scenario():
        root = tmp_path / "self"
        ident = create(root, "fixture", [])
        journal = EffectJournal.create(root / "world.sqlite3", ident)
        child = CertifiedReadOnlyLook(journal, mode, released)
        channel = NativeChannel(child)

        async def read():
            while True:
                channel.accept(await channel.read())

        reader = asyncio.create_task(read())
        try:
            await until(lambda: channel.live)
            ref = Ref(ident, "runtime", "run", "request")
            target = channel.latest.snapshot.look_focus.target
            def valid(row):
                return look_binding(row, target) is not None

            if released:
                receipt = await perform_effect(channel, journal, ref, "LOOK", target, valid)
                assert receipt.reason == "EFFECT_AUTHORITY_RELEASED" and receipt.sequence is None
                assert journal.ready() and not records(journal)
                with sqlite3.connect(journal.path) as db:
                    assert db.execute("SELECT request_id,outcome,reason FROM retired_operations").fetchall() == [
                        ("request", "UNKNOWN", "EFFECT_AUTHORITY_RELEASED")
                    ]
                assert child.probes[-1] == "request:authority_release"
            else:
                with pytest.raises(MoveHold):
                    await perform_effect(channel, journal, ref, "LOOK", target, valid)
                assert not journal.ready()
                assert records(journal)[0][2:] == ("PREPARED_UNRESOLVED", None)
            assert channel.live and channel.epoch == 1
            assert child.sent == ["look_at_observed"]
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)

    asyncio.run(scenario())
