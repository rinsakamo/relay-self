"""Bind one focused Perception sample to the existing isolated LOOK request."""

from dataclasses import asdict

from relay_v02.look import look_correlated

LOOK_EFFECT = "look_at_observed"


def look_binding(row, target):
    if row is None:
        return None
    snapshot = row.snapshot
    view = snapshot.look_focus
    if (
        snapshot.actor is None or not snapshot.nearby_ready
        or snapshot.nearby_entities_coverage.truncated or snapshot.health <= 0
        or view is None or target not in view.targets
        or view.witness is not None and (not view.directional or target == view.target)
    ):
        return None
    return snapshot.actor, snapshot.position, view.pose


def look_evidence(target, before, after):
    bound = look_binding(before, target)
    if bound is None:
        return None
    actor, position, _ = bound
    snapshot = after.snapshot
    view = snapshot.look_focus
    if (
        before.session_id != after.session_id or before.seq >= after.seq or after.kind != "probe"
        or before.request_id is None or after.request_id != f"{before.request_id[:-7]}:after:0"
        or actor != snapshot.actor or position != snapshot.position
        or snapshot.health <= 0 or not snapshot.nearby_ready
        or snapshot.nearby_entities_coverage.truncated
        or not look_correlated(target, before.snapshot.look_focus, view, before.request_id)
    ):
        return None
    facts = dict(level=view.level, epoch=view.epoch, scope="POSITIVE_ONLY", entities=[
        dict(id=row.entity_id, born_seq=row.born_seq, kind=row.kind, position=row.position)
        for row in view.entities
    ])
    if view.front_surface is not None:
        facts["front_surface"] = asdict(view.front_surface)
    if view.terrain:
        facts["terrain"] = [asdict(row) for row in view.terrain]
    return facts
