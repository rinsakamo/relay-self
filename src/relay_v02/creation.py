"""The first registered CREATE-family skills, using only current body observations."""

import json
import re
from importlib.resources import files

from .classification_profiles import minecraft_building_profile, minecraft_materials_profile
from .menu import menu_operation
from .prerequisites import ProductionRule, production_delta_matches, sufficient_ingredients

RECIPES = minecraft_materials_profile()["recipes"]
MIXED_RECIPES = json.loads(files("relay_v02").joinpath("world_profiles", "minecraft_inventory_recipes.json").read_text())
INVENTORY_RECIPES = frozenset(RECIPES) | frozenset(MIXED_RECIPES)
LEGACY_PLACE_PRODUCTS = frozenset(minecraft_materials_profile()["placements"])
PLACE_PRODUCTS = LEGACY_PLACE_PRODUCTS | frozenset(minecraft_building_profile()["building"])
FIXTURE_PRODUCTS = minecraft_materials_profile().get("fixture_products", {})

def recipe_product(target):
    return (RECIPES.get(target) or MIXED_RECIPES[target]).get("product", target)


def inventory_recipe(target):
    """Decode the pinned, physically supported inventory recipe vocabulary."""
    data = RECIPES.get(target)
    if data is not None:
        ingredients = ((data["material"], data["consumed"]),)
    elif (data := MIXED_RECIPES.get(target)) is not None:
        ingredients = tuple(map(tuple, data["ingredients"]))
    else:
        return None
    return ProductionRule("craft:" + target, "CRAFT", recipe_product(target), ingredients, data["produced"])


_INVENTORY_RULES = tuple((target, inventory_recipe(target)) for target in sorted(INVENTORY_RECIPES))


MATERIAL = "oak_log"
PRODUCT = "oak_planks"
CREATE_GOALS = {
    "CRAFT": ("creation:CREATE:self", "手元の材料を必要な品に加工したい", "CraftReady"),
    "PLACE": ("creation:CREATE:placement", "近くの空いた足場に手元の物を設置したい", "PlaceCell"),
}
CREATE_OPERATIONS = frozenset(CREATE_GOALS)
CREATE_REASONS = {"CRAFT": "OBSERVED_CRAFT", "PLACE": "OBSERVED_PLACEMENT"}


def placement_product(target):
    """Legacy oak cell target or a concrete alternate material on that same cell."""
    base, sep, explicit = target.partition("#")
    if not re.fullmatch(r"[a-z0-9_.:/-]{1,128}@[1-9][0-9]{0,15}:-?[0-9]{1,9}:-?[0-9]{1,5}:-?[0-9]{1,9}", base):
        return None
    item = explicit if sep else PRODUCT  # historical bare-site wire encoding only
    return item if item in PLACE_PRODUCTS else None


def creation_targets(perception, operation):
    """Exact available body offers. Motive and quantity are not body readiness."""
    if not perception.operation_ready(operation) or perception.body_frame is None:
        return ()
    state = perception.body_frame.percepts
    quantities = {s.subject: s.value for s in state if s.type == "Inventory"}
    if operation == "CRAFT":
        if any(s.type == "CraftReady" and s.subject == "self" and s.value == 1 for s in state):
            offered = [s.subject for s in state if s.type == "CraftReady" and s.subject in INVENTORY_RECIPES and s.value == 1]
            result = []
            for target in offered:
                rule = inventory_recipe(target)
                outputs = quantities.get(rule.product)
                if (sufficient_ingredients(rule, quantities.get) and type(outputs) is int
                        and outputs + rule.produced <= 36 * 64):
                    result.append(target)
            return tuple(sorted(set(result)))
    elif operation == "PLACE":
        return tuple(sorted({s.subject for s in state if s.type == "PlaceCell" and s.value == 0
                             and quantities.get(placement_product(s.subject))}))
    return ()


def observed_fixture(frame, product):
    """Positive existing utility, from this Body frame; not a physical recipe veto."""
    hint = FIXTURE_PRODUCTS.get(product)
    if hint is None or frame is None:
        return False
    if frame.observed_objects is not None and any(b.block == product for b in frame.observed_objects.blocks):
        return True
    for state in frame.percepts:
        if state.type == "PlaceCell" and state.value == 1 and placement_product(state.subject) == product:
            return True
        if state.type != "MenuOffer" or state.value != 1:
            continue
        operation = menu_operation(state.subject)
        if (operation == "OPEN" and state.subject.startswith(f"open:{hint['menu_kind']}:")
                or operation in hint["menu_operations"]):
            return True
    return False


def creation_wanted(frame, target, *, minimum=1, discovery=True):
    """Ordinary creation's initial novelty motive, or an explicit quantity goal.

    This is desire, never physical availability. An already existing fixture
    satisfies discovery but not a separately requested carried quantity.
    """
    product = recipe_product(target)
    return (any(s.type == "Inventory" and s.subject == product and type(s.value) is int
                and s.value < minimum for s in frame.percepts)
            and (not discovery or not observed_fixture(frame, product)))


def creation_intent(frame, stock, previous):
    """Use the same recipe vocabulary independently of the current Body offer.

    A known shortage excludes that recipe from this ordinary creation motive;
    uncertainty may preserve a previous motive, never create a new one.
    Capability still requires a current physical offer and exact counts.
    """
    continuing = previous and not frame.body_change
    for target, rule in _INVENTORY_RULES:
        # Absent ingredient facts are not evidence about a recipe's stock.
        if any(name not in stock for name, _ in rule.ingredients):
            continue
        if sufficient_ingredients(rule, stock.get) and creation_wanted(frame, target):
            return True
        if not continuing or stock.get(rule.product) not in (None, 0):
            continue
        if (not observed_fixture(frame, rule.product)
                and all(stock[name] is None or stock[name] >= minimum
                        for name, minimum in rule.ingredients)
                and (any(stock[name] is None for name, _ in rule.ingredients)
                     or rule.product in stock and stock[rule.product] is None)):
            return True
    return False


def creation_target(perception, operation):
    """Backward-compatible singleton query, never resolve an ambiguous choice."""
    targets = creation_targets(perception, operation)
    return targets[0] if len(targets) == 1 else None


def creation_evidence_fields(operation, target):
    if operation == "CRAFT" and (rule := inventory_recipe(target)) is not None:
        return tuple(("Inventory", name) for name, _ in rule.ingredients) + (("Inventory", rule.product),)
    if operation == "PLACE" and (material := placement_product(target)) is not None:
        return ("Inventory", material), ("PlaceCell", target)
    raise ValueError("invalid creation target")


def corroborates_creation(operation, before, after, target=PRODUCT):
    """Only exact changes to the same material and same placement cell."""
    if before is None or after is None or len(before) != len(after):
        return False
    if any(type(value) is not int for value in (*before, *after)):
        return False
    if operation == "CRAFT":
        rule = inventory_recipe(target)
        if rule is None:
            return False
        names = tuple(name for name, _ in rule.ingredients) + (rule.product,)
        if len(before) != len(names):
            return False
        return production_delta_matches(dict(zip(names, before, strict=True)),
                                        dict(zip(names, after, strict=True)),
                                        rule.ingredients, rule.product, rule.produced)
    if operation == "PLACE" and len(before) == 2:
        return before[0] >= 1 and before[1] == 0 and after == (before[0] - 1, 1)
    return False
