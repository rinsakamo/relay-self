"""Current acquisition inventory evidence, not a new physical binding."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerInventoryItem, MineflayerObservation
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_gather import gather_inventory_states
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.perception import State
from relay_v02.storage import create
from test_v02_b2_live_move import CONFIG, ScriptedChild


def inventory(*rows):
    return tuple(MineflayerInventoryItem(name, count, slot)
                 for name, count, slot in rows)


def project(items, *, hand=True, actor=object(), health=20, existing=()):
    snapshot = SimpleNamespace(actor=actor, health=health, hand_ready=hand, inventory=items)
    states = tuple(gather_inventory_states(snapshot, existing))
    assert len({s.subject for s in states}) == len(states)
    return {s.subject: s.value for s in states}


@pytest.mark.parametrize(("hand", "actor", "health", "items"), [
    (False, object(), 20, inventory(("wheat_seeds", 1, 10))),
    (True, None, 20, inventory(("wheat_seeds", 1, 10))),
    (True, object(), 0, inventory(("wheat_seeds", 1, 10))),
    (True, object(), 20, inventory(("wheat_seeds", 1, 10), ("bread", 1, 10))),
    (True, object(), 20, inventory(("wheat_seeds", 65, 9))),
])
def test_acquisition_counts_preserve_unknown(hand, actor, health, items):
    values = project(items, hand=hand, actor=actor, health=health)
    assert values["wheat_seeds"] is None


def test_no_duplicate_food_or_explicit_unknown_and_carrying_bounds():
    values = project(inventory(("wheat_seeds", 2, 10), ("bread", 1, 11)),
                     existing=(State("Inventory", None, "bread"),
                               State("Inventory", 0, "oak_log")))
    assert values["wheat_seeds"] == 2
    assert project(inventory(("wheat_seeds", 40, 9), ("wheat_seeds", 30, 10)))["wheat_seeds"] == 70
    assert values["wheat"] == 0
    assert "bread" not in values and "oak_log" not in values
    assert project(inventory(("wheat_seeds", 2, 5)))["wheat_seeds"] == 0
    # A real carried non-preferred item is a fact, not acquisition authority.
    assert project(inventory(("feather", 1, 9)))["feather"] == 1
    assert "feather" not in project(inventory())
    assert project(inventory(("feather", 1, 9)), hand=False)["feather"] is None


@pytest.mark.parametrize("acquire", [True, False])
def test_actual_live_body_projection_survives_absent_drop(tmp_path, monkeypatch, acquire):
    root = tmp_path / "self"
    identity = create(root, "fixture", [])
    journal = EffectJournal.create(root / "world.sqlite3", identity)
    config = replace(CONFIG, gather="acquire" if acquire else "off")
    operations = frozenset({"ACQUIRE"} if acquire else {"EAT"})

    class Child(ScriptedChild):
        quantity = 1
        hand = True

        async def receive(self):
            row = await super().receive()
            if isinstance(row, MineflayerObservation):
                row = replace(row, snapshot=replace(
                    row.snapshot, hand_ready=self.hand,
                    inventory=inventory(("wheat_seeds", self.quantity, 10), ("bread", 1, 11)),
                ))
            return row

    child = Child(journal)
    child.started.config = config

    async def launch(*args, **kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)

    async def scenario():
        body = LiveBody(config, journal=journal, operations=operations)
        try:
            await body.connect(identity, "session")
            for quantity, hand in ((1, True), (2, True), (2, False)):
                child.quantity, child.hand = quantity, hand
                child.emit("inventory")
                frame = await body.observe()
                # Input spawn frame can be buffered. Wait through actual event.
                while frame.sequence < child.seq:
                    frame = await body.observe()
                assert not frame.gather_offers and not frame.food_drop_offers
                facts = {(s.type, s.subject): s.value for s in frame.percepts}
                assert len(facts) == len(frame.percepts)
                assert facts["Inventory", "bread"] == 1
                if acquire:
                    assert ("Inventory", "wheat_seeds") in facts
                    assert facts["Inventory", "wheat_seeds"] == (quantity if hand else None)
                else:
                    assert ("Inventory", "wheat_seeds") not in facts
            assert not child.sent
        finally:
            await body.close()

    asyncio.run(scenario())
