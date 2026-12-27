"""Scoped observed material and food gathering for the existing WorldBody."""

from dataclasses import dataclass
from hashlib import sha256
from math import dist

from relay_v02.classification_profiles import (
    minecraft_building_profile,
    minecraft_food_profile,
    minecraft_materials_profile,
)
from relay_v02.observations import LIMITS, valid_value
from relay_v02.perception import State

GATHER_MODES = ("dig", "acquire", "both")
_OPERATIONS = {"DIG": "dig", "ACQUIRE": "pickup"}
_PROFILE = minecraft_materials_profile()
_LOGS = frozenset(_PROFILE["logs"])
_BASE_MATERIALS = _LOGS | frozenset(_PROFILE["collectibles"]) | frozenset(_PROFILE["hoes"])
_BUILDING = minecraft_building_profile()
_WALL_DIG = {**_BUILDING['dig'], 'dirt': 'dirt', 'grass_block': 'dirt'}
_MATERIALS = _BASE_MATERIALS | frozenset(_BUILDING['building']) | frozenset(_WALL_DIG.values())
_SEED_PLANTS = _PROFILE["seed_plants"]
TERRAIN_DIG = frozenset(_WALL_DIG)
_FOODS = frozenset(minecraft_food_profile()["edible"])


@dataclass(frozen=True)
class Collection:
    entity_id: int
    born_seq: int
    count: int

    def __post_init__(self):
        if not (
            valid_value("HostileEntity", self.entity_id) and self.entity_id is not None
            and type(self.born_seq) is int and 0 < self.born_seq < 2**53
            and type(self.count) is int and 0 < self.count <= LIMITS["Inventory"]
        ):
            raise ValueError("invalid collection evidence")


@dataclass(frozen=True)
class GatherObservation:
    witness: str
    level: str
    epoch: int
    removed: tuple[int, int, int] | None
    collected: tuple[Collection, ...]


def _count(snapshot, item):
    slots = [i.slot for i in snapshot.inventory]
    if not snapshot.hand_ready or len(set(slots)) != len(slots):
        return None
    count = sum(i.count for i in snapshot.inventory if i.name == item and 9 <= i.slot <= 44)
    return count if 0 <= count <= LIMITS["Inventory"] else None


def gather_inventory_states(snapshot, existing):
    """Current carried quantities for the existing pickup vocabulary.

    A settled pickup can remove the drop from observation; the inventory
    evidence must still be projected on the linked after-frame. This is
    read-only, and does not bind or broaden an acquisition target.
    """
    projected = {state.subject for state in existing if state.type == "Inventory"}
    bound = snapshot.actor is not None and snapshot.health > 0
    observed = getattr(snapshot, "observed_objects", None)
    names = _BASE_MATERIALS | _FOODS | {i.name for i in snapshot.inventory if i.name in _MATERIALS}
    if observed is not None:
        names |= {d.item for d in observed.drops if d.item in _MATERIALS}
        names |= {_WALL_DIG[b.block] for b in observed.current_blocks if b.block in _WALL_DIG}
    # A terminal linked pickup can remove the drop and carry its last item.
    for name in sorted(names - projected):
        yield State("Inventory", _count(snapshot, name) if bound else None, name)


def _target(op, row, key):
    actor = row.snapshot.actor
    objects = row.snapshot.observed_objects
    return _scope_target(op, row, objects.scope, key, actor)


def _scope_target(op, row, scope, key, actor):
    # References are opaque to Context; only the current independently read
    # cell/Registry binding can be used at the native boundary.
    identity = repr((row.session_id, actor.entity_id, actor.spawn_seq, scope, key))
    return f"{_OPERATIONS[op]}:{sha256(identity.encode()).hexdigest()[:32]}"


def _pickup_bindings(row):
    if row is None:
        return ()
    snap = row.snapshot
    objects = snap.observed_objects
    if (snap.actor is None or snap.health <= 0 or not snap.nearby_ready
            or snap.nearby_entities_coverage.truncated or objects is None):
        return ()
    nearby = {e.entity_id: e.distance for e in snap.nearby_entities
              if e.name == "item" and e.distance <= 0.8}
    return tuple(
        (d.item, _target("ACQUIRE", row, d.key), d.key)
        for d in sorted(objects.drops, key=lambda d: (nearby.get(d.entity_id, 99), d.entity_id))
        if d.entity_id in nearby and d.item in (_MATERIALS | _FOODS)
        and _count(snap, d.item) is not None
    )


def food_drop_offers(row):
    return tuple((item, target) for item, target, _ in _pickup_bindings(row)
                 if item in _FOODS)


def gather_bindings(operation, row, *, excluded=(), include_food=False):
    """All bounded, current physical binding facts; stock preference is Self's.

    Output (opaque ref, exact identity/cell, observed kind), never a reward claim.
    """
    if row is None or operation not in _OPERATIONS:
        return ()
    snap, p = row.snapshot, row.snapshot.position
    objects = snap.observed_objects
    if operation == "ACQUIRE":
        return tuple((ref, key, item) for item, ref, key in _pickup_bindings(row)
                     if ref not in excluded and (include_food or item in _MATERIALS))
    if (snap.actor is None or snap.health <= 0 or not snap.nearby_ready
            or snap.nearby_entities_coverage.truncated or objects is None):
        return ()
    result = []
    ordinary = objects.blocks
    # Additional facts are scoped to adjacent editable walls; they are not a
    # generic grant to collect every kind of block outside ordinary gaze.
    walls = tuple(b for b in objects.adjacent_walls if b.block in TERRAIN_DIG)
    for block in dict.fromkeys((*ordinary, *walls)):
        product = block.block if block.block in _LOGS else _SEED_PLANTS.get(block.block)
        if block.block in TERRAIN_DIG:
            # The Body may expose a separate exact normal DIG target on a
            # neighboring wall; no underfoot excavation is permitted.
            if (abs(block.x - int(p.x // 1)) + abs(block.z - int(p.z // 1)) != 1
                    or block.y not in (int(p.y // 1), int(p.y // 1) + 1)):
                continue
            product = _WALL_DIG[block.block]
        if product is None or _count(snap, product) is None:
            continue
        at = (block.x, block.y, block.z)
        if dist((p.x, p.y + 1.6, p.z), tuple(n + 0.5 for n in at)) <= 4:
            ref = _target(operation, row, at)
            if ref not in excluded:
                result.append((ref, at, block.block))
    return tuple(result)


def gather_binding(operation, row, target=None, *, excluded=()):
    return next(((ref, key) for ref, key, _ in gather_bindings(
        operation, row, excluded=excluded, include_food=target is not None)
        if target is None or ref == target), None)


def gather_evidence(operation, target, before, after):
    source = gather_binding(operation, before, target)
    evidence = after.snapshot.gather
    if (
        source is None or source[0] != target or evidence is None
        or before.session_id != after.session_id or before.seq >= after.seq
        or before.snapshot.actor != after.snapshot.actor or after.snapshot.health <= 0
        or (evidence.level, evidence.epoch) != before.snapshot.observed_objects.scope
        or evidence.witness != before.request_id
    ):
        return None
    if operation == "DIG" and evidence.removed == source[1]:
        return {"block": list(source[1]), "level": evidence.level}
    if operation == "ACQUIRE":
        collected = next((
            row for row in evidence.collected if (row.entity_id, row.born_seq) == source[1]
        ), None)
        item = next((d.item for d in before.snapshot.observed_objects.drops if d.key == source[1]), None)
        origin, result = _count(before.snapshot, item), _count(after.snapshot, item)
        if item is not None and collected is not None and origin is not None and result == origin + collected.count:
            return {"entity": collected.entity_id, "born_seq": collected.born_seq,
                    "count": [origin, result]}
    return None


def gather_observed_targets(row):
    proof = row.snapshot.gather
    if proof is None or row.snapshot.actor is None:
        return ()
    scope = proof.level, proof.epoch
    targets = [
        _scope_target("ACQUIRE", row, scope, (c.entity_id, c.born_seq), row.snapshot.actor)
        for c in proof.collected
    ]
    if proof.removed is not None:
        targets.append(_scope_target("DIG", row, scope, proof.removed, row.snapshot.actor))
    return tuple(targets)
