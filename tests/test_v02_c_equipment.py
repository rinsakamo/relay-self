"""One real-structure current player-window proof through the ordinary owner."""

import asyncio
import json
from dataclasses import replace

import pytest

from adapters.mineflayer import v02_effects
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    MineflayerInventoryItem,
    MineflayerObservation,
    MineflayerStreamDecoder,
    encode_cancel_equipment,
    encode_equipment,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.equipment import EquipmentView, offer
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_mineflayer_process_session import observation_line, started_line
from test_v02_a2 import Trace, until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records
from test_v02_b2_live_move import CONFIG, ScriptedChild


def test_equipment_capabilities_and_gear_readback_are_opt_in_and_exact():
    start_row = json.loads(started_line())
    start_row["config"].update(port=25579, version="1.21.8", equipment=True)
    decoder = MineflayerStreamDecoder()
    config = decoder.decode(json.dumps(start_row)).config
    assert config.equipment and config.argv("bridge.mjs")[-2:] == ("--equipment", "armor")
    line = json.loads(observation_line())
    line["snapshot"]["equipment"] = dict(slots=[1, 2] + [0] * 35, proof=None)
    assert decoder.decode(json.dumps(line)).snapshot.equipment == EquipmentView((1, 2) + (0,) * 35)
    with pytest.raises(MineflayerAdapterProtocolError):
        parse_mineflayer_line(json.dumps(line))
    ack = dict(type="effect_result", session_id="session-1", seq=2,
               effect="equip_head", action_id="r:equip_head", result="applied", error=None)
    assert decoder.decode(json.dumps(ack)).effect == "equip_head"
    with pytest.raises(MineflayerAdapterProtocolError):
        parse_mineflayer_line(json.dumps(ack))
    assert json.loads(encode_equipment("r:equip_head", "equip_head", "r:before")) == {
        "type": "effect", "effect": "equip_head", "action_id": "r:equip_head", "witness": "r:before"
    }
    for effect in ("equip_head", "unequip_head"):
        assert json.loads(encode_cancel_equipment(f"r:{effect}", witness="r:before")) == {
            "type": "cancel_equipment", "action_id": f"r:{effect}", "witness": "r:before"
        }
    for key, before in (("other:equip_head", "r:before"), ("r:dig_block", "r:before"),
                        ("r:equip_head", "r:after:0")):
        with pytest.raises(MineflayerAdapterProtocolError):
            encode_cancel_equipment(key, witness=before)
    for damaged in ({"slots": [0] * 36}, {"slots": [True] + [0] * 36}, {"proof": "r:unrelated"}):
        line["snapshot"]["equipment"] = {**line["snapshot"]["equipment"], **damaged}
        with pytest.raises(MineflayerAdapterProtocolError):
            parse_mineflayer_line(json.dumps(line), equipment=True)
        line["snapshot"]["equipment"] = dict(slots=[1, 2] + [0] * 35, proof=None)


def test_hotbar_only_observation_does_not_admit_either_inventory_write():
    slots = [0] * 37
    slots[36 - 8] = 2
    assert offer("USE", EquipmentView(tuple(slots))) is None
    slots[0] = 1
    assert offer("UNUSE", EquipmentView(tuple(slots))) is None


class EquipmentChild(ScriptedChild):
    def __init__(self, journal, fault):
        super().__init__(journal)
        self.started.config = replace(CONFIG, equipment=True)
        self.gear = [1, 2] + [0] * 35
        self.proof = None
        self.fault = fault
        self.cancelled = []

    async def receive(self):
        row = await super().receive()
        if not isinstance(row, MineflayerObservation):
            return row
        inventory = tuple(
            MineflayerInventoryItem("leather_helmet" if code == 1 else "iron_helmet", 1, slot)
            for slot, code in enumerate(self.gear[1:], 9) if code
        )
        if self.fault == "inconsistent":
            inventory = ()
        return replace(row, snapshot=replace(
            row.snapshot, inventory=inventory, equipment=EquipmentView(tuple(self.gear), self.proof)
        ))

    async def send_equipment(self, key, *, witness, effect_name):
        assert records(self.journal)[-1][2:] == ("PREPARED_UNRESOLVED", None)
        assert witness == self.probes[-1] == key.removesuffix(":" + effect_name) + ":before"
        self.sent.append(effect_name)
        if self.fault == "stop":
            await asyncio.Future()
        self.ack(key, effect_name)
        if effect_name == "unequip_head":
            self.gear[0], self.gear[2] = 0, 1
        else:
            self.gear[0], self.gear[1] = 2, 0
        if self.fault != "ack-only":
            self.proof = key if self.fault != "foreign" else "foreign:" + effect_name


    async def cancel_equipment(self, key, *, witness):
        assert self.process_returncode is None and witness == self.probes[-1]
        self.cancelled.append((key, witness))
        self.ack(key, key.rsplit(":", 1)[1])  # Even a matching late ACK must be ignored.


@pytest.mark.parametrize("fault", [None, "ack-only", "foreign", "defer", "inconsistent", "stop", "stale-reservation"])
def test_equipment_normal_select_exact_owner_and_hold(tmp_path, monkeypatch, fault):
    async def run():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "test", []))
        child = EquipmentChild(journal, fault)

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"USE", "UNUSE"}))
        if fault == "stale-reservation":
            joined = v02_effects.joined_io

            async def lose_upgrade_after_prepare(function, *args):
                result = await joined(function, *args)
                if function.__name__ == "prepare_effect":
                    child.gear[1] = 0
                    child.emit("inventory")
                    await until(lambda: body.channel.latest.snapshot.equipment.slots[1] == 0)
                return result

            monkeypatch.setattr(v02_effects, "joined_io", lose_upgrade_after_prepare)
        backend = Trace("B") if fault == "defer" else MockBackend()
        stop, worker, session = await started(root, backend, body)
        try:
            if fault == "inconsistent":
                assert session.perception.body_frame.equipment is None
                assert not tuple(session.execution.capability.candidates())
                assert child.sent == [] and journal.ready()
                return
            if fault == "defer":
                await until(lambda: session.execution.defers == 1)
                (prompt,) = backend.prompts
                assert prompt["options"]["A"]["skill"]["skill_id"] == "UNEQUIP"
                assert prompt["options"]["B"] == "DEFER" and not child.sent
                return
            if fault == "stop":
                await until(lambda: child.sent == ["unequip_head"])
                stop.set()
                await asyncio.wait_for(worker, 2)
                assert [r["reason"] for r in events(session, "RUN_ENDED")] == ["CANCELLED_AFTER_DISPATCH"]
                before, release = child.probes
                assert release == before.removesuffix(":before") + ":effect_release:unequip_head"
                assert child.cancelled == [(before.removesuffix(":before") + ":unequip_head", before)]
                assert records(journal)[-1][2:] == ("PREPARED_UNRESOLVED", None)
                assert not journal.ready() and not body.restart_safe
                return
            if fault == "stale-reservation":
                await until(lambda: bool(events(session, "RUN_ENDED")))
                assert events(session, "RUN_ENDED")[-1]["reason"] == "STALE_TARGET"
                assert len(child.probes) == 1 and child.sent == []
                assert not records(journal) and journal.ready() and not body._hold
                return
            count = 2 if fault is None else 1
            await until(lambda: len(events(session, "RUN_ENDED")) >= count)
            rows = records(journal)
            assert len(rows) == count and len(child.readers) == 1
            assert child.sent == ["unequip_head", "equip_head"][:count]
            if fault is None:
                assert [r["reason"] for r in events(session, "RUN_ENDED")] == [
                    "OBSERVED_UNEQUIPPED", "OBSERVED_EQUIPPED",
                ]
                assert journal.ready() and all(row[2] == "OBSERVED" for row in rows)
                assert child.gear[:3] == [2, 0, 1] and not tuple(session.execution.capability.candidates())
            else:
                assert events(session, "RUN_ENDED")[-1]["reason"] == "HOLD"
                assert rows[-1][2:] == ("PREPARED_UNRESOLVED", None) and not journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(run())


@pytest.mark.parametrize("shield", [False, True])
def test_generic_armor_runtime_exposes_alternatives_and_respects_selected_slot(tmp_path, monkeypatch, shield):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "test", []))
    selected = "armor:offhand:shield:10" if shield else "armor:head:leather_helmet:10"
    dest = 40 if shield else 0
    selected_code = 26 if shield else 1

    class Child(EquipmentChild):
        def __init__(self):
            super().__init__(journal, None)
            self.gear = [0] * (41 if shield else 40)
            self.gear[4:6] = [4, selected_code]  # exact wire IDs

        async def receive(self):
            row = await ScriptedChild.receive(self)
            if not isinstance(row, MineflayerObservation):
                return row
            inventory = tuple(MineflayerInventoryItem({1: "leather_helmet", 4: "iron_helmet", 26: "shield"}[code], 1, slot)
                              for slot, code in enumerate(self.gear[4:40], 9) if code)
            return replace(row, snapshot=replace(row.snapshot, inventory=inventory,
                                                   equipment=EquipmentView(tuple(self.gear), self.proof)))

        async def send_equipment(self, key, *, witness, effect_name, target=None):
            assert target == selected and effect_name == "equip_armor"
            assert records(self.journal)[-1][2:] == ("PREPARED_UNRESOLVED", None)
            self.gear[dest], self.gear[5] = self.gear[5], 0
            self.proof = key
            self.sent.append(effect_name)
            self.ack(key, effect_name)

    class Choose(MockBackend):
        async def select(self, prompt, identifiers):
            rows = {k: v["skill"]["target"] for k,v in json.loads(prompt)["options"].items()
                    if isinstance(v, dict) and v["skill"]["operation"] == "USE"}
            if selected not in rows.values():
                return next(k for k in identifiers if json.loads(prompt)["options"][k] == "DEFER")
            assert set(rows.values()) == {selected, "armor:head:iron_helmet:9"}
            return next(k for k, target in rows.items() if target == selected)

    child = Child()
    async def launch(*args, **kwargs):
        return child
    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    body = LiveBody(child.started.config, journal=journal, operations=frozenset({"USE", "UNUSE"}))

    async def run():
        stop, worker, session = await started(root, Choose(), body)
        try:
            await until(lambda: bool(events(session, "RUN_ENDED")))
            assert events(session, "RUN_ENDED")[0]["target"] == selected
            assert events(session, "RUN_ENDED")[0]["reason"] == "OBSERVED_EQUIPPED"
            assert child.sent == ["equip_armor"] and child.gear[dest] == selected_code and journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(run())


def test_generic_offhand_view_uses_only_observed_plain_shield_and_exact_slot_receipt():
    from relay_v02.equipment import equipment_confirmed, equipment_intent, offer_target, offers
    before = [0] * 41
    before[4] = 26
    before[5] = 25
    view = EquipmentView(tuple(before))
    target = 'armor:offhand:shield:9'
    assert [offer_target(p) for p in offers('USE', view)] == [target]
    assert equipment_intent('USE', view)
    expected = before.copy()
    expected[4], expected[40] = 0, 26
    after = EquipmentView(tuple(expected), 'a:equip_armor')
    assert equipment_confirmed('USE', target, view, after, 'a:equip_armor')
    assert not equipment_confirmed('USE', target, view, after, 'foreign:equip_armor')
    assert not equipment_intent('USE', after)
    assert [offer_target(p) for p in offers('UNUSE', after)] == [target]
    assert equipment_confirmed('UNUSE', target, after, EquipmentView(tuple(before), 'a:unequip_armor'), 'a:unequip_armor')
    occupied = before.copy()
    occupied[40] = 25
    assert not offers('USE', EquipmentView(tuple(occupied)))
    hotbar = [0] * 41
    hotbar[36 - 5] = 26
    assert not offers('USE', EquipmentView(tuple(hotbar)))
    with pytest.raises(ValueError):
        EquipmentView(tuple(before[:40]))  # Code 26 illegal in historical 40-slot view.
    with pytest.raises(ValueError):
        EquipmentView(tuple([26] + [0] * 40))
    with pytest.raises(ValueError):
        EquipmentView(tuple([0] * 40 + [1]))
