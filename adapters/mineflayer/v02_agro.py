"""WorldBody's typed readback for the exact crop operations."""
from math import dist, floor

from relay_v02.agro import CROPS, agro_choice, agro_views, corroborates_agro


def qualified_view(snapshot):
    view = snapshot.agro
    if (
        view is None or snapshot.actor is None or snapshot.health <= 0
        or not snapshot.hand_ready or not snapshot.nearby_ready
        or snapshot.nearby_entities_coverage.truncated
    ):
        return None
    if not all(_qualified(snapshot, row) for row in agro_views(view)):
        return None
    return view


def _qualified(snapshot, view):
    player = [item for item in snapshot.inventory if 9 <= item.slot <= 44]
    counts = tuple(
        sum(item.count for item in player if item.name == name) for name in (CROPS[view.crop]["seed"], CROPS[view.crop]["product"])
    )
    if len({item.slot for item in player}) != len(player) or counts != (view.seeds, view.wheat):
        return None
    def stack(slot):
        item=next((i for i in player if i.slot==slot),None)
        return (item.name,item.count) if item is not None else (None,0)
    if view.prepare is not None:
        plan=view.prepare
        if (stack(plan.source),stack(plan.hand)) != ((plan.item,plan.count),(plan.carried,plan.carried_count)):
            return None
    if view.readback is not None and view.readback.transfer is not None:
        plan=view.readback.transfer
        if (stack(plan.hand),stack(plan.source)) != ((plan.item,plan.count),(plan.carried,plan.carried_count)):
            return None
    for tool in (view.tool,view.readback.tool if view.readback else None):
        if tool is not None and stack(tool[1]) != (tool[0],1):
            return None
    cells = (view.sow, view.harvest, view.till,
             view.readback.cell if view.readback and not view.readback.transfer else None)
    # Generic hand transfers use the actual current actor cell; farm work
    # still requires a neighboring plot. Both require exact slot evidence.
    for hand in (view.prepare, view.readback.transfer if view.readback else None):
        if hand is not None:
            pos = snapshot.position
            if hand.cell[1] != pos.y or abs(hand.cell[0]-floor(pos.x))+abs(hand.cell[2]-floor(pos.z)) != (0 if hand.generic else 1):
                return None
    pos = snapshot.position
    if any(
        p is not None and (p[1] != pos.y or abs(p[0] - floor(pos.x)) + abs(p[2] - floor(pos.z)) != 1)
        for p in cells
    ):
        return None
    return view


def agro_binding(row, operation, target):
    view = agro_choice(qualified_view(row.snapshot), operation, target) if row is not None else None
    return (
        view.scope, row.snapshot.actor, view.cell(operation), view.seeds, view.wheat, view.crop, view.prepare if operation=="PREPARE_HAND" else view.tool if operation=="TILL" else None
    ) if view is not None and view.target(operation) == target else None


def same_agro_site(before, current):
    a, b = before.snapshot.position, current.snapshot.position
    first, last = (a.x, a.y, a.z), (b.x, b.y, b.z)
    return (
        all(floor(start) == floor(end) for start, end in zip(first, last, strict=True))
        and dist(first, last) <= 0.05
    )


def agro_evidence(operation, target, before, after):
    initial = agro_choice(qualified_view(before.snapshot), operation, target)
    final_view = qualified_view(after.snapshot)
    final = next((row for row in agro_views(final_view)
                  if initial is not None and row.crop == initial.crop and row.readback is not None), None)
    if (
        before.session_id != after.session_id or before.snapshot.actor != after.snapshot.actor
        or not same_agro_site(before, after)
        or not corroborates_agro(operation, target, initial, final, before.request_id)
    ):
        return None
    facts = {"site": target, "crop": initial.crop, "sown": operation == "SOW"}
    if operation == "SOW":
        facts["seed_count"] = [initial.seeds, final.seeds]
    return facts
