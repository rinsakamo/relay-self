"""Static, bounded knowledge from the same supported Body recipe contracts.

No inventory count or rule authorizes an operation; actual Native offers,
witnesses, and Menu/creation admission remain authoritative.
"""
import json
from collections import Counter
from functools import lru_cache
from importlib.resources import files

from relay_v02.creation import RECIPES, inventory_recipe
from relay_v02.observations import LIMITS
from relay_v02.perception import State
from relay_v02.prerequisites import (
    MAX_RULES,
    CarriedStock,
    ProductionCatalog,
    ProductionRule,
    item_name,
)


def supported_productions(operations, menu_extended=False):
    rules = []
    if "CRAFT" in operations:
        rules.extend(inventory_recipe(recipe) for recipe in sorted(RECIPES))
    # Table recipes are available through the indexed pinned registry catalog
    # and currently observed menu offers; no fixed product subset.
    return tuple(rules)


def production_states(snapshot, rules, existing):
    # Existing food/creation observers may already project the same subject.
    # Do not duplicate State keys or reinterpret an explicitly UNKNOWN count.
    names = {rule.product for rule in rules}
    names.update(name for rule in rules for name, _ in rule.ingredients)
    names.difference_update(state.subject for state in existing if state.type == "Inventory")
    stock = carried_totals(snapshot.inventory) if snapshot.actor is not None and snapshot.hand_ready else None
    for name in sorted(names):
        amount = stock[name] if stock is not None else None
        yield State("Inventory", amount if amount is not None and
                    0 <= amount <= LIMITS["Inventory"] else None, name)


def current_productions(snapshot, static):
    """Registry-qualified recipes from current menu, never physical authority."""
    creation = getattr(snapshot, "creation", None)
    offered = tuple(inventory_recipe(key) for key in creation.offered_recipes
                    if key not in RECIPES) if creation is not None else ()
    static = tuple((*offered, *static))[:MAX_RULES]
    menu = snapshot.menu
    if menu is None or menu.recipe_offers is None or menu.stock_ids is None:
        return static
    names = {value:key for key,value in menu.stock_ids.items()}
    dynamic = []
    for recipe in menu.recipe_offers:
        ingredients = Counter(names[part["id"]] for part in recipe["inputs"])
        try:
            dynamic.append(ProductionRule("table:" + recipe["name"] + ("#" + recipe["variant"] if "variant" in recipe else ""), "TABLE_CRAFT",
                                          recipe["name"], tuple(sorted(ingredients.items())),
                                          recipe["produced"]))
        except ValueError:
            continue
    # Registry-backed current menu data supersedes the legacy table subset.
    return tuple((*dynamic, *(r for r in static if r.operation != "TABLE_CRAFT")))[:MAX_RULES]

@lru_cache(maxsize=1)
def registry_table_catalog():
    data = json.loads(files("relay_v02").joinpath("world_profiles", "minecraft_table_recipes.json").read_text())
    if data["minecraft"] != "1.21.8":
        raise ValueError("unexpected registry generation")
    return ProductionCatalog(tuple(
        ProductionRule(**(row | {"ingredients": tuple(map(tuple, row["ingredients"]))}))
        for row in data["rules"]
    ))


def carried_totals(items):
    """Complete ordinary 36 carried slots. A stack bound is not a total bound."""
    slots = [i.slot for i in items]
    if len(set(slots)) != len(slots):
        return None
    rows = Counter()
    for i in items:
        if not 9 <= i.slot <= 44:
            continue
        if not item_name(i.name) or i.name == "unknown" or not 0 < i.count <= 64:
            return None
        rows[i.name] += i.count
    return rows if all(n <= LIMITS["Inventory"] for n in rows.values()) else None


def observed_carried_stock(snapshot):
    if snapshot.actor is None or not snapshot.hand_ready:
        return None
    rows = carried_totals(snapshot.inventory)
    return CarriedStock(tuple(sorted(rows.items()))) if rows is not None else None
