"""DROP evidence for the same authoritative Minecraft actor and native effect."""

import re
from dataclasses import dataclass
from math import dist

from relay_v02.perception import State
from relay_v02.release import drop_parts, valid_drop_slot


@dataclass(frozen=True)
class DropReadback:
    witness: str
    slot: int
    entity_id: int
    born_seq: int
    item: str = "dirt"
    count: int = 1

    def __post_init__(self):
        if (
            type(self.witness) is not str
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,120}:before", self.witness)
            or not valid_drop_slot(self.slot)
            or drop_parts(f"{self.item}:{self.slot}:{self.count}") is None
            or not all(type(n) is int and 0 < n < 2**53 for n in (self.entity_id, self.born_seq))
        ):
            raise ValueError("invalid DROP readback")


@dataclass(frozen=True)
class DropView:
    level: str
    epoch: int
    slot: int | None
    readback: DropReadback | None
    offers: tuple[str, ...] | None = None

    def __post_init__(self):
        if (
            type(self.level) is not str or not re.fullmatch(r"[a-z0-9_.:/-]{1,128}", self.level)
            or type(self.epoch) is not int or not 0 < self.epoch < 2**53
            or self.slot is not None and not valid_drop_slot(self.slot)
            or self.readback is not None and type(self.readback) is not DropReadback
            or self.offers is not None and (type(self.offers) is not tuple or len(self.offers) > 27
                or any(drop_parts(target) is None or target.count(":") != 2 for target in self.offers)
                or len({drop_parts(target)[1] for target in self.offers}) != len(self.offers))
        ):
            raise ValueError("invalid DROP view")

    @property
    def scope(self):
        return self.level, self.epoch


def _inventory(snapshot):
    if not snapshot.hand_ready:
        return None
    rows = {i.slot: (i.name, i.count) for i in snapshot.inventory if 9 <= i.slot <= 44}
    if len(rows) != sum(9 <= i.slot <= 44 for i in snapshot.inventory):
        return None
    return rows if all(0 < count <= 64 for _, count in rows.values()) else None


def _local_scope(snapshot, *, empty=False):
    return (
        snapshot.actor is not None and snapshot.health > 0 and snapshot.nearby_ready
        and not snapshot.nearby_entities_coverage.truncated
        and (not empty or not snapshot.nearby_entities)
    )


def drop_binding(row, target):
    if row is None or (view := row.snapshot.release) is None or (parts := drop_parts(target)) is None:
        return None
    item, slot, count = parts
    if view.offers is not None and target not in view.offers or view.offers is None and target != f"dirt:{view.slot}":
        return None
    inventory = _inventory(row.snapshot)
    if (
        _local_scope(row.snapshot, empty=True) and inventory is not None
        and set(inventory) == set(range(9, 45))
        and inventory.get(slot) == (item, count)
    ):
        return view.scope, row.snapshot.actor, slot, inventory, row.snapshot.position
    return None


def _position_distance(a, b):
    return dist((a.x, a.y, a.z), (b.x, b.y, b.z))


def same_drop_binding(before, latest, target):
    initial = drop_binding(before, target)
    current = drop_binding(latest, target)
    return (
        initial is not None and current is not None and initial[:-1] == current[:-1]
        and _position_distance(initial[-1], current[-1]) <= 0.05
    )


def drop_states(row):
    view = row.snapshot.release
    if view is not None and view.offers is not None:
        eligible = tuple(target for target in view.offers if drop_binding(row, target))
        yield State("DropPressure", int(bool(eligible)))
        for target in eligible:
            yield State("DropOffer", drop_parts(target)[2], target)
        if view.readback is not None:
            proof = view.readback
            yield State("DroppedOffer", proof.count, f"{proof.item}:{proof.slot}:{proof.count}")
        return
    slot = view.slot if view is not None and drop_binding(row, f"dirt:{view.slot}") else None
    proof = view.readback if view is not None else None
    yield State("DropDirtSlot", slot)
    yield State("DroppedDirtSlot", proof.slot if proof is not None else None)


def drop_effect_evidence(target, before, after):
    bound = drop_binding(before, target)
    view = after.snapshot.release
    if (
        bound is None or view is None or (proof := view.readback) is None
        or not _local_scope(after.snapshot)
        or before.session_id != after.session_id or not before.seq < proof.born_seq < after.seq
        or proof.witness != before.request_id
    ):
        return None
    scope, actor, slot, inventory, first = bound
    item, _, count = drop_parts(target)
    if (proof.item, proof.count) != (item, count):
        return None
    objects = after.snapshot.observed_objects
    nearby = after.snapshot.nearby_entities
    if (
        view.scope != scope or after.snapshot.actor != actor or proof.slot != slot
        or objects is None or objects.scope != scope
        or not any(d.key == (proof.entity_id, proof.born_seq) and d.item == item for d in objects.drops)
        or len(nearby) != 1 or nearby[0].entity_id != proof.entity_id
        or nearby[0].name != "item" or nearby[0].distance > 3
    ):
        return None
    last = nearby[0].position
    if _position_distance(first, last) > 3:
        return None
    expected = {s: value for s, value in inventory.items() if s != slot}
    if _inventory(after.snapshot) != expected:
        return None
    return dict(slot=slot, item=item, count=[count, 0], drop=proof.entity_id, born_seq=proof.born_seq)
