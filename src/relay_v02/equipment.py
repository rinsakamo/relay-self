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
# Material order is a provisional conservative upgrade preference, not
# a claim about effective armor in all combat situations.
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


def _armor_offer(operation, view, *, intent=False):
    carry = view.carry[:27]  # Main storage 9..35. Hotbar is read-only.
    plans = []
    for gear_slot, _ in _ROLES:
        current = view.slots[gear_slot - 5]
        matches = [
            (code, index + 9) for index, code in enumerate(carry)
            if code in _ARMOR and _ARMOR[code][0] == gear_slot
        ]
        if not matches:
            continue
        desired, source = max(matches, key=lambda pair: (_ARMOR[pair[0]][2], -pair[1]))
        rating = _ARMOR[desired][2]
        if operation == "USE" and current == 0:
            plans.append((rating, ArmorPlan(desired, gear_slot, source)))
        elif operation == "UNUSE" and current in _ARMOR and rating > _ARMOR[current][2]:
            if intent:
                return True
            if 0 in carry:
                plans.append((rating - _ARMOR[current][2],
                              ArmorPlan(current, gear_slot, carry.index(0) + 9)))
    if intent:
        return bool(plans)
    if not plans:
        return None
    # Same deterministic concrete offer on host and Native; L1 still decides.
    return max(plans, key=lambda pair: (pair[0], -pair[1].gear_slot, -pair[1].carry_slot))[1]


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


def equipment_intent(operation, view):
    if view.generalized:
        return _armor_offer(operation, view, intent=True)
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


def equipment_target(perception, operation):
    if not perception.operation_ready(operation) or perception.body_frame is None:
        return None
    return offer_target(offer(operation, perception.body_frame.equipment))


def equipment_confirmed(operation, target, before, after, action_id):
    bound = offer(operation, before)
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
