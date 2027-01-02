"""Exact duplicate-only reduction in real ordinary Context compilation."""

import json
from types import SimpleNamespace

from relay_v02 import context as context_module
from relay_v02.perception import Frame, State
from relay_v02.think import NeedTargetType
from test_v02_sc12_selection import fixture


def test_duplicate_food_projection_does_not_drop_conflicting_or_unpaired_values():
    current = {
        "hunger": 8, "carrot": 2, "potato": None, "beetroot": 0, "bread": 1,
        "apple": 0, "beef": 7, "porkchop": True,
        "food_inventory": [["carrot", 2], ["potato", None], ["beetroot", 0],
                           ["beef", 0], ["porkchop", 1]],
    }
    before = json.dumps(current)
    result = context_module.deduplicate_select_current(current)
    assert json.dumps(current) == before
    assert result == {
        key: value for key, value in current.items()
        if key not in {"carrot", "potato", "beetroot"}
    }


def test_actual_decision_context_has_same_bound_choices_and_semantics(tmp_path, monkeypatch):
    cap, context = fixture(tmp_path)
    cap.operations |= {"EAT"}
    inventory = {
        "bread": 1, "apple": 0, "carrot": 2, "potato": None, "beetroot": 0,
        "beef": 0, "porkchop": 0, "salmon": 0, "mutton": 0, "chicken": 0,
    }
    cap.memory = SimpleNamespace(
        classify=lambda _: NeedTargetType.FOOD,
        classified=lambda category: tuple(inventory) if category == "Food" else (),
    )
    p = cap.perception
    assert p.receive(Frame(p.self_id, p.session_id, p.sequence + 1, 2000, (
        State("BodyHealth", 16), State("BodyHunger", 8), State("Stationary", 1),
        State("NearbyReady", 1), State("Threat", 0), State("HandReady", 1),
        *(State("Inventory", quantity, name) for name, quantity in inventory.items()),
    )))
    internal = cap.current()
    with monkeypatch.context() as m:
        m.setattr(context_module, "deduplicate_select_current", lambda current: current)
        old, old_choices, old_extracted = context.compile(8192)
    new, new_choices, new_extracted = context.compile(8192)
    old_body, new_body = json.loads(old), json.loads(new)
    assert old_choices == new_choices and old_extracted == new_extracted
    assert list(new_body) == list(old_body)
    assert list(new_body["options"]) == list(old_body["options"])
    assert any(candidate and candidate.skill.operation == "EAT" for candidate in new_choices.values())
    assert cap.current() == internal
    for name, quantity in new_body["current"]["food_inventory"]:
        assert inventory[name] == quantity
        assert name not in new_body["current"]
        new_body["current"][name] = quantity
    assert new_body == old_body
    assert len(new) < len(old) and len(new.encode()) < len(old.encode())
    print("old/new chars", len(old), len(new), "UTF-8 bytes", len(old.encode()), len(new.encode()))
