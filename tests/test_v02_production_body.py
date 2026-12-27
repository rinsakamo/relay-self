"""Production facts are current World knowledge and never a recipe offer."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerInventoryItem, MineflayerObservation
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from adapters.mineflayer.v02_production import (
    production_states,
    registry_table_catalog,
    supported_productions,
)
from relay_v02.creation import RECIPES
from relay_v02.perception import Frame, Perception, State
from relay_v02.storage import create
from test_v02_b2_live_move import CONFIG, ScriptedChild


def test_catalog_matches_enabled_contract_and_loaded_layout():
    direct = supported_productions({"CRAFT"})
    table = registry_table_catalog().for_products({"bread","wooden_pickaxe","wooden_hoe","chest"})
    assert supported_productions({"TABLE_CRAFT"}, True) == ()
    assert len(direct) == len(RECIPES) == 27
    assert supported_productions({"PLACE", "ACQUIRE", "EAT"}) == ()
    assert supported_productions({"TABLE_CRAFT"}, False) == ()
    assert all(registry_table_catalog().contains(rule) for rule in table)
    wheat, = (r for r in table if r.product == "bread")
    assert wheat.ingredients == (("wheat", 3),) and wheat.produced == 1
    assert any(r.product == "wooden_pickaxe" and r.ingredients == (
        ("birch_planks", 3), ("stick", 2)) for r in table)
    assert any(r.product == "wooden_hoe" and r.ingredients == (
        ("spruce_planks", 2), ("stick", 2)) for r in table)
    assert any(r.product == "chest" and r.ingredients == (("birch_planks", 8),) for r in table)
    assert any(r.product == "crafting_table" and r.ingredients == (
        ("oak_planks", 4),) for r in direct)


@pytest.mark.parametrize("hand,dup,expected", [(True, False, 2), (False, False, None), (True, True, None)])
def test_ingredient_projection_preserves_unknown_and_existing_keys(hand, dup, expected):
    wheat = MineflayerInventoryItem("wheat", 2, 9)
    inventory = (wheat, MineflayerInventoryItem("stick", 1, 9)) if dup else (wheat,)
    snapshot = SimpleNamespace(actor=object(), hand_ready=hand, inventory=inventory)
    rules = registry_table_catalog().for_products({"bread","wooden_pickaxe"})
    states = tuple(production_states(snapshot, rules, (State("Inventory", None, "bread"),)))
    assert len({s.subject for s in states}) == len(states)
    assert "bread" not in {s.subject for s in states}
    assert next(s.value for s in states if s.subject == "wheat") == expected
    assert next(s.value for s in states if s.subject == "oak_planks") == (0 if expected is not None else None)


def test_perception_rejects_invalid_rule_duplicate_or_nonbody_observation():
    rule = supported_productions({"CRAFT"})[0]
    p = Perception("self", "session")
    body = Frame("self", "session", 1, 0, (State("BodyHealth", 20),), production_rules=(rule,))
    assert p.receive(body)
    for bad in (replace(body, sequence=2, production_rules=(rule, rule)),
                replace(body, sequence=2, production_rules=({"rule_id":"invented"},)),
                replace(body, sequence=2, percepts=())):
        with pytest.raises(ValueError, match="invalid production knowledge"):
            p.receive(bad)


@pytest.mark.parametrize("operations, config, count", [
    (frozenset({"EAT"}), CONFIG, 0),
    (frozenset({"CRAFT"}), replace(CONFIG, creation="craft"), 27),
    (frozenset({"TABLE_CRAFT"}), replace(CONFIG, menu=True), 0),
    (frozenset({"TABLE_CRAFT"}), replace(CONFIG, menu=True, menu_extended=True), 0),
])
def test_live_body_exposes_supported_knowledge_without_recipe_offer(tmp_path, monkeypatch, operations, config, count):
    root = tmp_path / "self"
    identity = create(root, "fixture", [])
    journal = EffectJournal.create(root / "world.sqlite3", identity)

    class Child(ScriptedChild):
        async def receive(self):
            row = await super().receive()
            if isinstance(row, MineflayerObservation):
                row = replace(row, snapshot=replace(row.snapshot, inventory=(
                    MineflayerInventoryItem("wheat", 2, 9),
                    MineflayerInventoryItem("oak_log", 1, 10),
                )))
            return row

    child = Child(journal)
    child.started.config = config

    async def launch(*args, **kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)

    async def scenario():
        body = LiveBody(config, journal=journal, operations=operations)
        try:
            assert await body.connect(identity, "session") == operations
            frame = await body.observe()
            assert len(frame.production_rules) == count
            assert len({(s.type, s.subject) for s in frame.percepts}) == len(frame.percepts)
            assert not any(s.type in ("CraftReady", "MenuOffer") and s.value == 1
                           for s in frame.percepts)
            if config.menu_extended:
                assert frame.carried_stock.count("wheat") == 2
                assert frame.production_catalog.for_products({"bread"})
            if "CRAFT" in operations:
                assert State("Inventory", 1, "oak_log") in frame.percepts
            assert not child.sent
        finally:
            await body.close()

    asyncio.run(scenario())
