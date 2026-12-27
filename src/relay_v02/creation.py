"""The first registered CREATE-family skills, using only current body observations."""

import re

from .classification_profiles import minecraft_building_profile, minecraft_materials_profile
from .menu import menu_operation

RECIPES = minecraft_materials_profile()["recipes"]
LEGACY_PLACE_PRODUCTS = frozenset(minecraft_materials_profile()["placements"])
PLACE_PRODUCTS = LEGACY_PLACE_PRODUCTS | frozenset(minecraft_building_profile()["building"])
FIXTURE_PRODUCTS = minecraft_materials_profile().get("fixture_products", {})

def recipe_product(target):
    return RECIPES[target].get("product", target)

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
            offered = [s.subject for s in state if s.type == "CraftReady" and s.subject in RECIPES and s.value == 1]
            result = []
            for target in offered:
                rule = RECIPES[target]
                inputs, outputs = quantities.get(rule["material"]), quantities.get(recipe_product(target))
                if (type(inputs) is int and inputs >= rule["consumed"] and type(outputs) is int
                        and outputs + rule["produced"] <= 64):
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


def creation_wanted(frame, target):
    product = recipe_product(target)
    return (any(s.type == "Inventory" and s.subject == product and s.value == 0
                for s in frame.percepts) and not observed_fixture(frame, product))


def creation_target(perception, operation):
    """Backward-compatible singleton query, never resolve an ambiguous choice."""
    targets = creation_targets(perception, operation)
    return targets[0] if len(targets) == 1 else None


def creation_evidence_fields(operation, target):
    if operation == "CRAFT" and target in RECIPES:
        return ("Inventory", RECIPES[target]["material"]), ("Inventory", recipe_product(target))
    if operation == "PLACE" and (material := placement_product(target)) is not None:
        return ("Inventory", material), ("PlaceCell", target)
    raise ValueError("invalid creation target")


def corroborates_creation(operation, before, after, target=PRODUCT):
    """Only exact changes to the same material and same placement cell."""
    if before is None or after is None or len(before) != 2 or len(after) != 2:
        return False
    if any(type(value) is not int for value in (*before, *after)):
        return False
    if operation == "CRAFT":
        rule = RECIPES.get(target)
        return bool(rule and before[0] >= rule["consumed"] and after == (
            before[0] - rule["consumed"], before[1] + rule["produced"]))
    if operation == "PLACE":
        return before[0] >= 1 and before[1] == 0 and after == (before[0] - 1, 1)
    return False
