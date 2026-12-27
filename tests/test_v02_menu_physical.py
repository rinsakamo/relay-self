"""CPU LiveBody/native queue/WAL; synthetic receipts, no Paper or model."""

import asyncio
from dataclasses import replace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerObservation
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from adapters.mineflayer.v02_menu import decode_menu
from relay_v02.plugins import Ref
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b2_live_effects import records
from test_v02_b2_live_move import CONFIG, ScriptedChild

TARGET = "open:chest:minecraft:overworld@1:1:64:2"
WITHDRAW = "withdraw:1:2:7:5:0:13:3:cobblestone"
CLOSE = "close:1:2:7"


def receipt(ticket, state, removed=False):
    slots = [dict(id=-1, count=0, plain=True) for _ in range(63)]
    slots[27 if removed else 0] = dict(id=13, count=3, plain=True)
    return dict(
        ticket=ticket,
        actor=10,
        identity="a" * 32,
        window=7,
        generation=2,
        state=state,
        shape=dict(kind="chest", type="minecraft:generic_9x3", top=27, size=63),
        target=dict(kind="chest", level="minecraft:overworld", cell=[1, 64, 2]),
        cursor_empty=True,
        slots=slots,
        total_quotes=0,
        quotes=[],
        local_generation=1,
        scope="10:1:minecraft:overworld:1",
    )


class MenuChild(ScriptedChild):
    def __init__(self, journal, mode):
        self.mode = mode
        self.lease = None
        self.proof = None
        super().__init__(journal)
        self.mode = mode
        self.started.config = replace(CONFIG, menu=True, menu_extended=True)

    async def receive(self):
        row = await super().receive()
        if not isinstance(row, MineflayerObservation):
            return row
        offers = (
            [TARGET]
            if self.lease is None
            else [CLOSE] + ([WITHDRAW] if self.lease["state"] == 5 else [])
        )
        selected = (
            self.proof
            if row.request_id and ":after:" in row.request_id and self.mode != "ack-only"
            else None
        )
        menu = decode_menu(
            dict(
                offers=offers, lease=self.lease, proof=selected, window_open=self.lease is not None,
                stock_ids={"cobblestone": 13} if self.lease is not None else None,
                recipe_offers=[], owned_container=self.lease is not None,
            ), extended=True
        )
        return replace(row, snapshot=replace(row.snapshot, menu=menu))

    async def send_observe(self, key):
        # Menu fixtures stand still; do not import MOVE coast from base Child.
        self.probes.append(key)
        self.emit("probe", key)

    async def send_menu(self, key, *, effect_name, witness, target):
        assert records(self.journal)[-1][2] == "PREPARED_UNRESOLVED"
        self.sent.append(effect_name)
        self.ack(key, effect_name)
        if effect_name == "menu_open":
            self.lease = receipt(1, 5)
            self.proof = dict(
                witness=witness,
                effect=effect_name,
                target=target,
                before=None,
                after=self.lease,
                closed=None,
            )
        elif effect_name == "menu_withdraw":
            before = receipt(2, 5)
            self.lease = receipt(3, 6, True)
            self.proof = dict(
                witness=witness,
                effect=effect_name,
                target=target,
                before=before,
                after=self.lease,
                closed=None,
            )
        else:
            before = receipt(4, 6, True)
            closed = {
                k: before[k]
                for k in ("actor", "identity", "window", "generation", "local_generation", "scope")
            }
            closed["ticket"] = 5
            self.lease = None
            self.proof = dict(
                witness=witness,
                effect=effect_name,
                target=target,
                before=before,
                after=None,
                closed=closed,
            )


@pytest.mark.parametrize("mode", ["ok", "ack-only"])
def test_menu_actual_body_and_durable_owner(tmp_path, monkeypatch, mode):
    async def run():
        root = tmp_path / "self"
        owner = create(root, "test", [])
        journal = EffectJournal.create(root / "world.sqlite3", owner)
        child = MenuChild(journal, mode)

        async def launch(*a, **k):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(
            child.started.config,
            journal=journal,
            operations=frozenset({"OPEN", "WITHDRAW", "CLOSE"}),
        )
        await body.connect(owner, "session")

        async def reader():
            while True:
                await body.observe()

        task = asyncio.create_task(reader())
        try:
            await until(lambda: body.channel is not None and body.channel.latest is not None)
            for i, (op, target) in enumerate(
                [("OPEN", TARGET), ("WITHDRAW", WITHDRAW), ("CLOSE", CLOSE)]
            ):
                result = await body.operate(op, target, Ref(owner, "session", f"run{i}", f"req{i}"))
                if mode == "ack-only":
                    assert result.reason == "HOLD" and not journal.ready()
                    break
                assert result.outcome == "SUCCESS", result
                assert journal.ready()
            assert child.sent == (
                ["menu_open"]
                if mode == "ack-only"
                else ["menu_open", "menu_withdraw", "menu_close"]
            )
            assert all(
                row[2] == ("PREPARED_UNRESOLVED" if mode == "ack-only" else "OBSERVED")
                for row in records(journal)
            )
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await body.close()

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["ok", "ack-only"])
def test_menu_runtime_select_native_wal_and_proof_boundary(tmp_path, monkeypatch, mode):
    from test_v02_b1_stop import events, started
    from test_v02_menu_core import SelectMenu

    class SelectTransfer(SelectMenu):
        async def select(self, prompt, identifiers):
            import json
            menu = json.loads(prompt)["options"]
            for operation in ("WITHDRAW", "OPEN", "CLOSE"):
                for key, row in menu.items():
                    if isinstance(row, dict) and row["skill"]["operation"] == operation:
                        self.prompts.append(menu)
                        return key
            return identifiers[-1]

    async def run():
        root = tmp_path / "self"
        owner = create(root, "確認できた容器の中の品を扱いたい。", [], world="minecraft")
        # Explicit synthetic prior Material understanding, not inferred from a name.
        import sqlite3
        from uuid import uuid4
        with sqlite3.connect(root / "memory.sqlite3") as db:
            db.executemany("INSERT INTO records VALUES (?,'CLASSIFICATION',?,'LEARNED',?)",
                           [(str(uuid4()), item, '{"category":"Material"}') for item in ("dirt", "cobblestone")])
        journal = EffectJournal.create(root / "world.sqlite3", owner)
        child = MenuChild(journal, mode)

        async def launch(*a, **k):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(child.started.config, journal=journal,
                        operations=frozenset({"OPEN", "WITHDRAW", "CLOSE", "REST"}))
        model = SelectTransfer()
        stop, task, session = await started(root, model, body)
        try:
            expect = 1 if mode == "ack-only" else 3
            await until(lambda: len(events(session, "RUN_ENDED")) >= expect)
            ended = events(session, "RUN_ENDED")
            assert len(ended) == expect
            assert child.sent == (["menu_open"] if mode == "ack-only" else
                                  ["menu_open", "menu_withdraw", "menu_close"])
            if mode == "ok":
                assert all(row["outcome"] == "SUCCESS" for row in ended)
                assert journal.ready()
            else:
                assert ended[0]["reason"] == "HOLD" and ended[0]["outcome"] == "UNKNOWN"
                assert not journal.ready()
            assert len(records(journal)) == expect
        finally:
            stop.set()
            await asyncio.wait_for(task, 3)
    asyncio.run(run())


def test_complete_receipt_stock_excludes_chest_and_unqualified_old_menu():
    from types import SimpleNamespace

    from adapters.mineflayer.v02_menu import menu_states

    r = receipt(1, 5)
    r["slots"][0] = dict(id=99, count=40, plain=True)
    r["slots"][27] = dict(id=99, count=64, plain=True)
    r["slots"][28] = dict(id=99, count=10, plain=True)
    view = decode_menu(dict(offers=[CLOSE], lease=r, proof=None, window_open=True, dirt_id=99))
    snapshot = SimpleNamespace(menu=view, actor=SimpleNamespace(entity_id=10))
    row = SimpleNamespace(snapshot=snapshot, request_id=None)
    assert [(x.type, x.subject, x.value) for x in menu_states(row) if x.type == "MenuStock"] == [
        ("MenuStock", "dirt", 74)
    ]
    snapshot.menu = replace(view, dirt_id=None)
    assert not any(x.type == "MenuStock" for x in menu_states(row))
