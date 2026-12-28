"""Current native crafting/placement witnesses, not a second effect owner."""

import re
from dataclasses import dataclass

from relay_v02.creation import (
    INVENTORY_RECIPES,
    LEGACY_PLACE_PRODUCTS,
    MATERIAL,
    PLACE_PRODUCTS,
    PRODUCT,
    RECIPES,
    corroborates_creation,
    inventory_recipe,
    placement_product,
    recipe_product,
)
from relay_v02.observations import valid_value
from relay_v02.perception import State

from .v02_production import carried_totals

CREATION_EFFECT = {"CRAFT": "craft_oak_planks", "PLACE": "place_oak_plank"}
CREATION_MODES = {
    "off": frozenset(),
    "craft": frozenset({"CRAFT"}),
    "place": frozenset({"PLACE"}),
    "both": frozenset(CREATION_EFFECT),
}


@dataclass(frozen=True)
class PlaceCell:
    level: str
    epoch: int
    x: int
    y: int
    z: int
    material: str | None = None

    def __post_init__(self):
        if (
            type(self.level) is not str or not re.fullmatch(r"[a-z0-9_.:/-]{1,128}", self.level)
            or type(self.epoch) is not int or not 0 < self.epoch < 2**53
            or self.material is not None and self.material not in PLACE_PRODUCTS
            or not all(type(value) is int and valid_value(key, value) for key, value in (
                ("PositionX", self.x), ("PositionY", self.y), ("PositionZ", self.z)
            ))
        ):
            raise ValueError("invalid placement cell")

    @property
    def target(self):
        return f"{self.level}@{self.epoch}:{self.x}:{self.y}:{self.z}" + (f"#{self.material}" if self.material else "")


@dataclass(frozen=True)
class CreateReadback:
    witness: str
    effect: str
    logs: int
    planks: int
    cell: PlaceCell | None
    recipe: str | None = None
    quantities: tuple[int, ...] | None = None

    def __post_init__(self):
        if (
            type(self.witness) is not str
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,120}:before", self.witness)
            or self.effect not in CREATION_EFFECT.values()
            or not all(type(n) is int and 0 <= n <= 36 * 64 for n in (self.logs, self.planks))
            or (self.cell is not None and not isinstance(self.cell, PlaceCell))
            or (self.cell is not None) != (self.effect == CREATION_EFFECT["PLACE"])
            or self.recipe is not None and (self.recipe not in INVENTORY_RECIPES or self.effect != CREATION_EFFECT["CRAFT"])
            or self.recipe in INVENTORY_RECIPES - RECIPES.keys() and self.quantities is None
            or self.quantities is not None and (self.effect != CREATION_EFFECT["CRAFT"]
                or type(self.quantities) is not tuple
                or len(self.quantities) != len(inventory_recipe(self.recipe or PRODUCT).ingredients)+1
                or any(type(n) is not int or not 0 <= n <= 36 * 64 for n in self.quantities)
                or self.quantities[:2] != (self.logs, self.planks))
        ):
            raise ValueError("invalid creation readback")


@dataclass(frozen=True)
class CreationView:
    craft_ready: bool
    site: PlaceCell | None
    readback: CreateReadback | None
    recipe: str | None = None
    recipes: tuple[str, ...] | None = None
    sites: tuple[PlaceCell, ...] | None = None

    def __post_init__(self):
        if self.recipe is not None and (self.recipe not in INVENTORY_RECIPES or not self.craft_ready):
            raise ValueError("invalid recipe offer")
        if (self.recipes is None) != (self.sites is None):
            raise ValueError("incomplete creation offers")
        if self.recipes is not None and (
            type(self.recipes) is not tuple or len(self.recipes) > len(INVENTORY_RECIPES)
            or any(type(r) is not str or r not in INVENTORY_RECIPES for r in self.recipes)
            or len(set(self.recipes)) != len(self.recipes)
            or self.craft_ready != bool(self.recipes)
            or self.recipe is not None and self.recipes != (self.recipe,)
        ):
            raise ValueError("invalid creation recipe offers")
        if self.sites is not None and (
            type(self.sites) is not tuple or len(self.sites) > 13 * 36
            or any(type(c) is not PlaceCell for c in self.sites)
            or len({(c.level,c.epoch,c.x,c.y,c.z,c.material or PRODUCT) for c in self.sites}) != len(self.sites)
            or self.site is not None and self.sites != (self.site,)
        ):
            raise ValueError("invalid creation placement offers")

    @property
    def offered_recipes(self):
        return self.recipes if self.recipes is not None else ((self.recipe or PRODUCT,) if self.craft_ready else ())

    @property
    def offered_sites(self):
        return self.sites if self.sites is not None else ((self.site,) if self.site is not None else ())


def creation_counts(snapshot, target=PRODUCT):
    """Only actual player inventory slots; duplicate slots make a view unknown."""
    stock = carried_totals(snapshot.inventory)
    if stock is None:
        return None
    names = ((tuple(name for name, _ in inventory_recipe(target).ingredients) + (recipe_product(target),))
             if target in INVENTORY_RECIPES else (None, target))
    return tuple(stock[name] for name in names)


def creation_binding(row, operation, target):
    if row is None or row.snapshot.creation is None or not row.snapshot.hand_ready:
        return None
    snapshot = row.snapshot
    view = snapshot.creation
    item = target if operation == "CRAFT" else placement_product(target)
    counts = creation_counts(snapshot,item) if item in (INVENTORY_RECIPES | PLACE_PRODUCTS) else None
    if counts is None or snapshot.actor is None:
        return None
    if operation == "CRAFT":
        if (target in view.offered_recipes and (rule := inventory_recipe(target)) is not None
                and all(n >= required for n, (_, required) in zip(counts[:-1], rule.ingredients, strict=True))
                and counts[-1] + rule.produced <= 36 * 64):
            return snapshot.actor, counts, None
    elif operation == "PLACE":
        if counts[1] and snapshot.nearby_ready:
            cell = next((site for site in view.offered_sites if site.target == target), None)
            if cell is not None:
                return snapshot.actor, counts, cell
    return None


def creation_states(snapshot):
    view = snapshot.creation
    counts = creation_counts(snapshot) if snapshot.hand_ready else None
    yield State("Inventory", counts[0] if counts is not None else None, MATERIAL)
    yield State("Inventory", counts[1] if counts is not None else None, PRODUCT)
    names = {rule["material"] for rule in RECIPES.values()} | {recipe_product(target) for target in RECIPES} | LEGACY_PLACE_PRODUCTS
    # Do not project hundreds of irrelevant absent building blocks on each frame.
    names.update(item.name for item in snapshot.inventory if item.name in PLACE_PRODUCTS)
    if view is not None:
        names.update(cell.material or PRODUCT for cell in view.offered_sites)
        for target in (*view.offered_recipes, *((view.readback.recipe,) if view.readback and view.readback.recipe else ())):
            rule = inventory_recipe(target)
            if rule:
                names.update(name for name, _ in rule.ingredients)
                names.add(rule.product)
        if view.readback is not None and view.readback.cell is not None:
            names.add(view.readback.cell.material or PRODUCT)
    stock = carried_totals(snapshot.inventory) if snapshot.hand_ready else None
    for name in sorted(names - {MATERIAL,PRODUCT}):
        yield State("Inventory", stock[name] if stock is not None else None, name)
    yield State("CraftReady", int(view.craft_ready) if view is not None and counts else None)
    if view is not None:
        for recipe in view.offered_recipes:
            yield State("CraftReady", 1, recipe)
        for cell in view.offered_sites:
            yield State("PlaceCell", 0, cell.target)
    if (
        view is not None and (proof := view.readback) is not None
        and proof.cell is not None and snapshot.hand_ready
        and (proof.logs, proof.planks) == creation_counts(snapshot,proof.cell.material or PRODUCT)
        and proof.cell not in view.offered_sites
    ):
        yield State("PlaceCell", 1, proof.cell.target)


def creation_effect_evidence(operation, target, before, after):
    bound = creation_binding(before, operation, target)
    result = after.snapshot.creation
    if bound is None or result is None or (proof := result.readback) is None:
        return None
    actor, quantities, cell = bound
    current = creation_counts(after.snapshot, target if operation == "CRAFT" else placement_product(target))
    if (
        actor != after.snapshot.actor or current is None or before.request_id != proof.witness
        or proof.effect != CREATION_EFFECT[operation] or current != (proof.quantities if proof.quantities is not None else (proof.logs, proof.planks))
        or (proof.recipe or PRODUCT) != (target if operation == "CRAFT" else PRODUCT)
        or proof.cell != cell
    ):
        return None
    if operation == "CRAFT":
        if proof.quantities is not None:
            from relay_v02.prerequisites import production_delta_matches
            prior, later = carried_totals(before.snapshot.inventory), carried_totals(after.snapshot.inventory)
            rule = inventory_recipe(target)
            if prior is None or later is None or not production_delta_matches(prior, later, rule.ingredients, rule.product, rule.produced):
                return None
        witnesses = quantities, current
    else:
        if cell in result.offered_sites or current[0] != quantities[0]:
            return None
        witnesses = (quantities[1], 0), (current[1], 1)
    if not corroborates_creation(operation, *witnesses, target=target):
        return None
    return dict(before=list(quantities), after=list(current), cell=target if cell else None)
