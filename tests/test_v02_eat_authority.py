"""Audit the multi-effect EAT prefix through the real LiveBody and WAL."""

import asyncio
import json
import sqlite3

import pytest

from adapters.mineflayer.python_protocol import MineflayerEffectResult
from relay_v02.plugins import Ref
from test_v02_a2 import until
from test_v02_b2_live_effects import records, setup


@pytest.mark.parametrize("mode,retired,expected", [
    ("prefix", True, ["equip"]),
    ("prefix-no-cert", False, ["equip"]),
    ("both", True, ["equip", "consume"]),
    ("last-no-cert", False, ["equip", "consume"]),
    ("first-no-cert", False, ["equip", "consume"]),
    ("second-rejected-unissued", True, ["equip", "consume"]),
    ("second-rejected-unknown", False, ["equip", "consume"]),
    ("observed", False, ["equip", "consume"]),
])
def test_eat_needs_all_issued_steps_terminal_and_never_fakes_consumption(
        tmp_path, monkeypatch, mode, retired, expected):
    async def scenario():
        body, child = setup(tmp_path / "self", monkeypatch, "eat-no-change", ["EAT"])
        ref = Ref(body.journal.self_id, "session", "run", "first")

        def ack(key, effect, *, result="applied", proof=True, dispatch=None):
            child.seq += 1
            child.inbox.put_nowait(MineflayerEffectResult(
                "native", child.seq, key, effect, result,
                "preflight or unknown" if result == "rejected" else None,
                dispatch, True if proof else None,
            ))

        async def equip(key, *, witness, item_name):
            child.sent.append("equip")
            if mode.startswith("prefix"):
                # External food change invalidates consumption before the
                # second command is issued. This is not EAT success.
                child.bread, child.food = 0, 20
                child.emit("inventory")
            ack(key, "equip_item", proof=mode not in {"prefix-no-cert", "first-no-cert"})

        async def consume(key, *, witness):
            child.sent.append("consume")
            if mode == "second-rejected-unissued":
                ack(key, "consume_held", result="rejected", proof=False, dispatch="NOT_APPLIED")
            elif mode == "second-rejected-unknown":
                ack(key, "consume_held", result="rejected", proof=False)
            else:
                ack(key, "consume_held", proof=mode != "last-no-cert")
                if mode == "observed":
                    child.bread, child.food = 0, 15

        child.send_equip_item, child.send_consume_held = equip, consume
        await body.connect(ref.self_id, ref.session_id)

        async def read():
            while True:
                await body.observe()

        reader = asyncio.create_task(read())
        try:
            await until(lambda: body.channel.latest is not None)
            receipt = await body.operate("EAT", "bread", ref)
            assert child.sent == expected
            if mode == "observed":
                assert receipt.outcome == "SUCCESS" and body.journal.ready()
                assert records(body.journal)[0][2] == "OBSERVED"
            elif retired:
                assert receipt.reason == "EFFECT_AUTHORITY_RELEASED"
                assert body.journal.ready() and not body._hold
                with sqlite3.connect(body.journal.path) as db:
                    row = db.execute("SELECT outcome,reason,proof_json FROM retired_operations").fetchone()
                assert row[:2] == ("UNKNOWN", "EFFECT_AUTHORITY_RELEASED")
                assert len(json.loads(row[2])["acks"]) == len(expected)
                assert not records(body.journal)
            else:
                assert receipt.reason == "HOLD" and body._hold and not body.journal.ready()
                assert records(body.journal)[0][2] == "PREPARED_UNRESOLVED"
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
            await body.close()
    asyncio.run(scenario())
