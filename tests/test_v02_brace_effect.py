"""BRACE writer proof is separate from shield activation evidence; CPU Native fixture."""
import asyncio
import json
from dataclasses import replace

import pytest

from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    MineflayerEffectRelease,
    MineflayerEffectResult,
    MineflayerObservation,
    encode_brace_effect,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_effects import EffectJournal, StaleTarget, perform_effect
from adapters.mineflayer.v02_live import LiveBody
from adapters.mineflayer.v02_move import MoveHold
from adapters.mineflayer.v02_native import NativeChannel
from relay_v02.plugins import Ref
from test_mineflayer_process_session import observation_line
from test_v02_b2_live_effects import records
from test_v02_b2_live_move import CONFIG, ScriptedChild


def test_brace_wire_is_single_self_owned_witnessed_command():
    assert json.loads(encode_brace_effect("r:brace_item", "r:before")) == {
        "type": "effect", "action_id": "r:brace_item", "effect": "brace_item", "witness": "r:before",
    }
    with pytest.raises(MineflayerAdapterProtocolError):
        encode_brace_effect("r:brace_item", "else:before")
    raw = json.loads(observation_line())
    raw["snapshot"].update(defense_available=True, defense_active=False)
    row = parse_mineflayer_line(json.dumps(raw))
    assert row.snapshot.defense_supported and row.snapshot.defense_available is True
    for bad in (1, "true", {}, []):
        with pytest.raises(MineflayerAdapterProtocolError):
            parse_mineflayer_line(json.dumps(raw | {"snapshot": dict(raw["snapshot"], defense_available=bad)}))
    with pytest.raises(MineflayerAdapterProtocolError):
        parse_mineflayer_line(json.dumps(raw | {"snapshot": dict(raw["snapshot"], defense_used=True)}))


class ShieldChild(ScriptedChild):
    def __init__(self, journal, mode):
        super().__init__(journal)
        self.mode = mode
        self.command = None

    async def receive(self):
        item = await super().receive()
        if not isinstance(item, MineflayerObservation):
            return item
        fields = dict(defense_supported=True, defense_available=self.mode != "unequipped",
                      defense_active=None if self.mode.startswith("unknown-idle") else self.mode == "already-active")
        if item.request_id and item.request_id.endswith(":effect_release:brace_item"):
            if self.mode not in {"missing-release", "ack-only", "still-active"}:
                fields["effect_release"] = MineflayerEffectRelease(
                    self.command, item.snapshot.actor)
            fields["defense_used"] = True if self.mode in {"observed", "unknown-idle-observed"} else None
            if fields["defense_used"]:
                fields["defense_active"] = False
            if self.mode == "still-active":
                fields["defense_active"] = True
        return replace(item, snapshot=replace(item.snapshot, **fields))

    async def send_brace(self, key, *, witness):
        assert key == witness[:-7] + ":brace_item"
        assert records(self.journal)[0][:3] == ("BRACE", "self", "PREPARED_UNRESOLVED")
        self.command = key
        self.sent.append(key)
        self.seq += 1
        rejected = self.mode == "unissued"
        self.inbox.put_nowait(MineflayerEffectResult(
            "native", self.seq, key, "brace_item", "rejected" if rejected else "applied",
            "not equipped" if rejected else None,
            "NOT_APPLIED" if rejected else None,
            True if self.mode == "ack-only" else None,
        ))


@pytest.mark.parametrize("mode", ["observed", "unknown-effect", "unknown-idle-observed", "unknown-idle", "missing-release", "ack-only",
                                  "still-active", "unequipped", "already-active", "unissued", "stop"])
def test_brace_writer_uses_independent_release_and_effect(tmp_path, mode):
    async def case():
        journal = EffectJournal.create(tmp_path / "world.sqlite3", "individual")
        child = ShieldChild(journal, mode)
        channel = NativeChannel(child)
        channel.accept(await channel.read())
        ref = Ref(journal.self_id, "session", "run", "request")
        body = LiveBody(CONFIG, journal=journal, operations=frozenset({"ATTACK"}))

        async def reader():
            while True:
                item = await channel.read()
                if isinstance(item, MineflayerObservation):
                    channel.accept(item)

        pump = asyncio.create_task(reader())
        try:
            action = perform_effect(
                channel, journal, ref, "BRACE", "self",
                lambda row: body._eligible("BRACE", "self", row),
                stopping=lambda: mode == "stop")
            if mode in {"unequipped", "already-active", "unissued", "stop"}:
                # Stale or proven unissued; never leave an unresolved reservation.
                from adapters.mineflayer.v02_move import StaleBeforeDispatch, StoppedBeforeDispatch
                with pytest.raises((StaleTarget, StaleBeforeDispatch, StoppedBeforeDispatch)):
                    await asyncio.wait_for(action, 2)
                assert journal.ready() and not records(journal)
                assert len(child.sent) == int(mode == "unissued")
            elif mode in {"missing-release", "ack-only", "still-active"}:
                with pytest.raises(MoveHold, match="BRACE release"):
                    await asyncio.wait_for(action, 2)
                assert not journal.ready()
                assert records(journal)[0][2] == "PREPARED_UNRESOLVED"
                assert len(child.sent) == 1
            else:
                receipt = await asyncio.wait_for(action, 2)
                assert journal.ready() and len(child.sent) == 1
                if mode in {"observed", "unknown-idle-observed"}:
                    assert receipt.outcome == "SUCCESS" and receipt.reason == "OBSERVED_DEFENSE"
                    assert json.loads(records(journal)[0][3])["facts"]["shield_activated"] is True
                else:
                    assert receipt.reason == "EFFECT_AUTHORITY_RELEASED" and receipt.sequence is None
                    assert not records(journal)
        finally:
            pump.cancel()
            await asyncio.gather(pump, return_exceptions=True)

    asyncio.run(case())
