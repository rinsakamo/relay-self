"""Ordinary Runtime and SQLite accept only a correlated generic armor transfer."""
import asyncio
import json
from dataclasses import replace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerInventoryItem, MineflayerObservation
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.equipment import (
    ArmorPlan,
    EquipmentView,
    equipment_confirmed,
    offer,
    offer_target,
    selected_offer,
)
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records
from test_v02_b2_live_move import CONFIG, ScriptedChild


class ArmorChild(ScriptedChild):
    def __init__(self, journal, fault):
        super().__init__(journal)
        self.started.config = replace(CONFIG, equipment=True)
        # Head empty, iron chestplate, legs/feet empty. Main-storage: netherite
        # chestplate, diamond boots, chainmail leggings. Codes from the shared
        # role-major vanilla catalog; no individual Skill per item.
        self.gear = [0, 10, 0, 0, 12, 23, 15] + [0] * 33
        self.proof = None
        self.fault = fault

    async def receive(self):
        row = await super().receive()
        if not isinstance(row, MineflayerObservation):
            return row
        view = EquipmentView(tuple(self.gear), self.proof)
        inventory = tuple(
            MineflayerInventoryItem(view.item_name(code), 1, slot)
            for slot, code in enumerate(view.carry, 9) if code
        )
        return replace(row, snapshot=replace(row.snapshot, equipment=view, inventory=inventory))

    async def send_equipment(self, key, *, witness, effect_name, target):
        assert records(self.journal)[-1][2:] == ("PREPARED_UNRESOLVED", None)
        assert witness == self.probes[-1] == key.removesuffix(":" + effect_name) + ":before"
        assert effect_name in ("equip_armor", "unequip_armor")
        self.sent.append(effect_name)
        assert target is not None
        if effect_name == "unequip_armor":
            assert target.startswith("armor:chest:")
        op = "USE" if effect_name == "equip_armor" else "UNUSE"
        view = EquipmentView(tuple(self.gear))
        plan = selected_offer(op, view, target)
        assert isinstance(plan, ArmorPlan)
        g, c = plan.gear_slot - 5, plan.carry_slot - 5
        self.gear[g], self.gear[c] = (plan.code, 0) if op == "USE" else (0, plan.code)
        self.ack(key, effect_name)
        if self.fault != "ack-only":
            self.proof = key


@pytest.mark.parametrize("fault", [None, "ack-only"])
def test_generic_armor_normal_skill_runtime(tmp_path, monkeypatch, fault):
    async def run():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "normal armor", []))
        child = ArmorChild(journal, fault)

        async def launch(*_args, **_kw):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"USE", "UNUSE"}))
        class Choose(MockBackend):
            async def select(self, prompt, identifiers):
                options = json.loads(prompt)["options"]
                real = [(k, v["skill"]) for k, v in options.items() if isinstance(v, dict)]
                for key, skill in real:
                    if "netherite_chestplate" in skill["target"]:
                        return key
                return real[0][0] if real else identifiers[-1]

        stop, worker, session = await started(root, Choose(), body)
        try:
            count = 4 if fault is None else 1
            await until(lambda: len(events(session, "RUN_ENDED")) >= count)
            ended = events(session, "RUN_ENDED")
            if fault:
                assert ended[0]["reason"] == "HOLD" and not journal.ready()
                assert records(journal)[0][2] == "PREPARED_UNRESOLVED"
                assert len(child.sent) == 1
            else:
                assert [r["outcome"] for r in ended] == ["SUCCESS"] * 4
                assert child.gear[:4] == [0, 12, 15, 23]
                assert all(r["target"].startswith("armor:") for r in ended)
                assert child.sent.count("unequip_armor") == 1 and child.sent.count("equip_armor") == 3
                assert journal.ready() and all(row[2] == "OBSERVED" for row in records(journal))
                assert not tuple(session.execution.capability.candidates())
                for _ in range(3):
                    child.emit("inventory")
                    await session.perception.wait_through(child.seq)
                    await asyncio.sleep(.01)
                assert len(child.sent) == 4 and not tuple(session.execution.capability.candidates())
                child.gear[8] = 11  # new physically attested diamond chestplate; reopen same role
                child.emit("inventory")
                await until(lambda: len(events(session, "RUN_ENDED")) >= 6)
                assert child.sent.count("unequip_armor") == 2
                assert child.sent.count("equip_armor") == 4 and journal.ready()
                assert not tuple(session.execution.capability.candidates())
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(run())


def test_generic_armor_wrong_role_and_foreign_proof_rejected():
    gear = [0] * 40
    gear[4] = 23  # boots
    before = EquipmentView(tuple(gear))
    plan = offer("USE", before)
    assert offer_target(plan) == "armor:feet:diamond_boots:9"
    after = gear.copy()
    after[3], after[4] = 23, 0
    assert equipment_confirmed("USE", offer_target(plan), before,
                               EquipmentView(tuple(after), "r:equip_armor"), "r:equip_armor")
    assert not equipment_confirmed("USE", offer_target(plan), before,
                                   EquipmentView(tuple(after), "other:equip_armor"), "r:equip_armor")
    after[0], after[3] = 23, 0
    with pytest.raises(ValueError):
        EquipmentView(tuple(after), "r:equip_armor")
