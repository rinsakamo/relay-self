"""Own-player armor targets from a Minecraft WorldBody equipment view."""

import json
import re
from dataclasses import dataclass
from importlib.resources import files

# Retain accepted old typed receipts for historical CPU clients. Current
# Native emits the full armor view, with the same common USE/UNUSE Skills.
EQUIPMENT_EFFECTS = {"USE": "equip_head", "UNUSE": "unequip_head"}
ARMOR_EFFECTS = {"USE": "equip_armor", "UNUSE": "unequip_armor"}
EQUIPMENT_WIRE_EFFECTS = frozenset((*EQUIPMENT_EFFECTS.values(), *ARMOR_EFFECTS.values()))
EQUIPMENT_OPERATIONS = frozenset(EQUIPMENT_EFFECTS)
EQUIPMENT_REASONS = {"USE": "OBSERVED_EQUIPPED", "UNUSE": "OBSERVED_UNEQUIPPED"}
EQUIPMENT_GOALS = {
    "USE": ("threat:EQUIP_HEAD:self", "EQUIP", "手元にある防具を身に着けたい"),
    "UNUSE": ("threat:REPLACE_HEAD:self", "UNEQUIP", "より適した防具に替えるため今の装備を外したい"),
}
_NAMES = ("empty", "leather_helmet", "iron_helmet", "other")
_PROOF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,110}:(?:equip_head|unequip_head|equip_armor|unequip_armor)")
_PROFILE = json.loads(files("relay_v02").joinpath(
    "world_profiles", "minecraft_armor.json",
).read_text(encoding="utf-8"))
# The order is a wire identifier only, not an equipment preference.
_ROLES = tuple((row["slot"], row["role"]) for row in _PROFILE["slots"])
_ARMOR = {
    code: (slot["slot"], f"{material}_{slot['suffix']}", rank)
    for index, slot in enumerate(_PROFILE["slots"])
    for rank, material in enumerate(_PROFILE["materials"], 1)
    for code in (index * len(_PROFILE["materials"]) + rank,)
}
_OTHER = len(_ARMOR) + 1


@dataclass(frozen=True)
class EquipmentView:
    # Legacy: head + carry 9..44. Current: armor slots 5..8 + carry 9..44.
    slots: tuple[int, ...]
    proof: str | None = None

    def __post_init__(self):
        if (
            type(self.slots) is not tuple or len(self.slots) not in (37, 40)
            or not all(type(code) is int and 0 <= code <= (_OTHER if self.generalized else 3)
                       for code in self.slots)
            or self.generalized and any(
                code in _ARMOR and _ARMOR[code][0] != slot
                for (slot, _), code in zip(_ROLES, self.slots[:4], strict=True)
            )
            or (self.proof is not None and (
                type(self.proof) is not str or _PROOF.fullmatch(self.proof) is None
            ))
        ):
            raise ValueError("invalid equipment view")

    @property
    def generalized(self):
        return len(self.slots) == 40

    @property
    def carry(self):
        return self.slots[4:] if self.generalized else self.slots[1:]

    def item_name(self, code):
        if self.generalized:
            return _ARMOR[code][1] if code in _ARMOR else None
        return _NAMES[code] if code in (1, 2) else None


@dataclass(frozen=True)
class ArmorPlan:
    code: int
    gear_slot: int
    carry_slot: int


def armor_offers(operation, view):
    carry = view.carry[:27]
    plans = []
    for gear_slot, _ in _ROLES:
        current = view.slots[gear_slot - 5]
        if operation == "USE" and current == 0:
            plans.extend(ArmorPlan(code, gear_slot, i + 9)
                         for i, code in enumerate(carry)
                         if code in _ARMOR and _ARMOR[code][0] == gear_slot)
        elif operation == "UNUSE" and current in _ARMOR and 0 in carry:
            plans.append(ArmorPlan(current, gear_slot, carry.index(0) + 9))
    return tuple(plans)


def _armor_offer(operation, view, *, intent=False):
    plans = armor_offers(operation, view)
    return bool(plans) if intent else next(iter(plans), None)


def offers(operation, view):
    if not isinstance(view, EquipmentView):
        return ()
    if view.generalized:
        return armor_offers(operation, view)
    bound = offer(operation, view)
    return (bound,) if bound is not None else ()


def selected_offer(operation, view, target):
    return next((p for p in offers(operation, view) if offer_target(p) == target), None)


def offer(operation, view):
    if not isinstance(view, EquipmentView):
        return None
    if view.generalized:
        return _armor_offer(operation, view)
    head = view.slots[0]
    carry = view.carry[:27]
    if operation == "USE" and head == 0:
        item = 2 if 2 in carry else 1 if 1 in carry else None
        if item is not None:
            return item, carry.index(item) + 9
    elif operation == "UNUSE" and head == 1 and 2 in carry and 0 in carry:
        return 1, carry.index(0) + 9
    return None


def replacement_basis(view, gear_slot):
    """Observed current gear and distinct alternatives in the same role."""
    if not isinstance(view, EquipmentView) or not view.generalized:
        return None
    current = view.slots[gear_slot - 5]
    if current not in _ARMOR:
        return None
    alternatives = frozenset(code for code in view.carry[:27]
                             if code in _ARMOR and _ARMOR[code][0] == gear_slot and code != current)
    return (current, alternatives) if alternatives else None


def replacement_targets(view, reviewed):
    return tuple(offer_target(plan) for plan in armor_offers("UNUSE", view)
                 if (basis := replacement_basis(view, plan.gear_slot)) is not None
                 and reviewed.get(plan.gear_slot) != basis)


def confirmed_equipment_basis(target, view):
    """An already verified USE result identifies the one role just selected."""
    if not isinstance(view, EquipmentView) or not view.generalized:
        return None
    parts = target.split(":")
    if len(parts) != 4 or parts[0] != "armor":
        return None
    slot = next((slot for slot, role in _ROLES if role == parts[1]), None)
    if slot is None or view.item_name(view.slots[slot - 5]) != parts[2]:
        return None
    return slot, replacement_basis(view, slot)


def equipment_intent(operation, view):
    if view.generalized:
        if operation == "USE":
            return bool(armor_offers(operation, view))
        return any(any(code in _ARMOR and _ARMOR[code][0] == plan.gear_slot
                       and code != plan.code for code in view.carry[:27])
                   for plan in armor_offers(operation, view))
    head, carry = view.slots[0], view.carry[:27]
    return head == 0 and (1 in carry or 2 in carry) if operation == "USE" else head == 1 and 2 in carry


def equipment_effect(operation, view):
    return (ARMOR_EFFECTS if isinstance(view, EquipmentView) and view.generalized
            else EQUIPMENT_EFFECTS)[operation]


def offer_target(binding):
    if binding is None:
        return None
    if isinstance(binding, ArmorPlan):
        role = dict(_ROLES)[binding.gear_slot]
        return f"armor:{role}:{_ARMOR[binding.code][1]}:{binding.carry_slot}"
    return f"head:{_NAMES[binding[0]]}:{binding[1]}"


def equipment_targets(perception, operation):
    if not perception.operation_ready(operation) or perception.body_frame is None:
        return ()
    return tuple(offer_target(p) for p in offers(operation, perception.body_frame.equipment))


def equipment_target(perception, operation):
    return next(iter(equipment_targets(perception, operation)), None)


def equipment_confirmed(operation, target, before, after, action_id):
    bound = selected_offer(operation, before, target)
    if (
        bound is None or target != offer_target(bound) or not isinstance(after, EquipmentView)
        or after.proof != action_id or after.generalized != before.generalized
    ):
        return False
    expected = list(before.slots)
    if isinstance(bound, ArmorPlan):
        gear_index, carry_index, item = bound.gear_slot - 5, bound.carry_slot - 5, bound.code
    else:
        item, slot = bound
        gear_index, carry_index = 0, slot - 8
    expected[gear_index], expected[carry_index] = (item, 0) if operation == "USE" else (0, item)
    return tuple(expected) == after.slots
