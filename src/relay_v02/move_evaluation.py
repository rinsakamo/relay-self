"""Read-only MOVE diagnostics; never an action grant or derived success."""

import math
from dataclasses import dataclass

from .walk import ItemCollection


def _position(frame):
    p = frame.subject_origin
    if (type(p) is tuple and len(p) == 3
            and all(type(v) in (int, float) and math.isfinite(v) for v in p)):
        return p
    return None


def _cells(frame):
    return {c.key for c in frame.environment_cells if c.key[:2] == frame.subject_scope}


# These are diagnoses of the attempted input/segment, not a global
# reachability decision. A cliff may be traversable at a cost, and special
# movement capability or a bounded search may not yet describe a real route.
_CLEARANCE = {"FOOT_CLEARANCE", "HEAD_CLEARANCE", "JUMP_CLEARANCE", "ENTITY_OCCUPIED"}
_CONTROL_FAILURE = {"CONTROL_NO_PROGRESS", "NO_OBSERVED_PROGRESS"}


def move_stop_class(outcome, reason, cause):
    if cause == "POSE_UNCONFIRMED" or outcome is None:
        return "UNASSESSED"
    if outcome == "SUCCESS":
        return "TERMINAL_SUCCESS"
    if cause in _CLEARANCE and outcome == "FAILED":
        return "LOCAL_CLEARANCE"
    if cause == "SUPPORT":
        return "FOOTING_OR_FALL_RISK"
    if cause == "MODEL_UNSUPPORTED":
        return "BODY_MODE_UNSUPPORTED"
    if outcome == "FAILED" and (cause in _CONTROL_FAILURE or reason == "NO_OBSERVED_PROGRESS"):
        return "CONTROL_STALLED"
    if cause is None and outcome == "FAILED" and reason in {"DESTINATION_BLOCKED", "DESTINATION_NO_PROGRESS"}:
        return "CONTROL_STALLED"  # compatibility: no known geometry
    if cause == "TARGET_LOST" or reason == "DESTINATION_TARGET_LOST":
        return "TARGET_UNAVAILABLE"
    if cause in {"TIME_LIMIT", "DISTANCE_LIMIT"} or reason == "DESTINATION_LIMIT":
        return "BOUNDED"
    if cause in {"TERRAIN_UNKNOWN", "ENTITY_UNKNOWN"}:
        return "OBSERVATION_UNKNOWN"
    if cause in {"INTERRUPTED", "STANCE", "JUMP_ALIGNMENT", "DESCENT_ALIGNMENT"} or reason == "DESTINATION_INTERRUPTED":
        return "INTERRUPTED"
    return "ROUTE_UNCONFIRMED"


def move_evaluation(result):
    """One diagnostic projection; never promote a stopped attempt into arrival."""
    cached = getattr(result, "move_diagnostic", None)
    if cached is not None:
        return cached
    e = result.evidence or {}
    cause = e.get("move_stop_reason")
    kind = (move_stop_class(result.outcome, result.reason, cause)
            if result.terminal_observed else "UNASSESSED")
    row = dict(outcome=result.outcome, reason=result.reason, stop_cause=cause,
               physical_assessment=kind,
               route_blocked=kind == "LOCAL_CLEARANCE",
               physical_failure=kind in {"LOCAL_CLEARANCE", "CONTROL_STALLED"},
               arrival=result.terminal_observed and result.outcome == "SUCCESS"
               and result.reason in {"DESTINATION_ARRIVED", "OBSERVED_ARRIVAL"},
               displacement_blocks=None, horizontal_blocks=None,
               positive_cells_not_in_before=None,
               partial_displacement=False)
    stopped = e.get("stopped_route")
    if result.terminal_observed and isinstance(stopped, dict) and stopped.get("observed_sequence") == e.get("after"):
        row["stopped_route"] = {**stopped,
            "heading_basis": "REQUESTED_TRAVEL_DIRECTION" if stopped.get("heading_xz") is not None else "UNOBSERVED"}
    horizontal = e.get("horizontal_blocks")
    if (result.terminal_observed and e.get("frontier") and e.get("pose_confirmed") is not False
            and type(horizontal) in (int, float) and math.isfinite(horizontal) and horizontal >= 0):
        row["horizontal_blocks"] = horizontal
        row["partial_displacement"] = not row["arrival"] and horizontal >= .05
    if not result.terminal_observed or result.move_frames is None:
        return row
    start, after = result.move_frames
    if start.subject_scope is None:
        return row
    a, b = _position(start), _position(after)
    if a is not None and b is not None:
        row.update(displacement_blocks=math.dist(a, b),
                   horizontal_blocks=math.hypot(b[0] - a[0], b[2] - a[2]),
                   vertical_blocks=b[1] - a[1],
                   departure_position=a, settled_position=b)
    row["partial_displacement"] = bool(not row["arrival"] and
                                       (row["displacement_blocks"] or 0) >= .05)
    prior, final = _cells(start), _cells(after)
    if prior and final:
        row["positive_cells_not_in_before"] = len(final - prior)
    row.update(before_sequence=start.sequence, after_sequence=after.sequence)
    return row


def matched_move_frames(start, after, issued, perception, epoch, *, before_sequence=None):
    """Document one same-body, exact terminal matched by the Action."""
    if (start is None or after is None or epoch != perception.body_epoch
            or not perception.body_available or start.body_change is not None or after.body_change is not None
            or start.subject_scope != after.subject_scope
            or (start.self_id, start.session_id) != (after.self_id, after.session_id)
            or (start.self_id, start.session_id) != (perception.self_id, perception.session_id)
            or not issued < start.sequence < after.sequence <= perception.body_sequence
            or before_sequence is not None and start.sequence != before_sequence):
        return None
    return start, after


@dataclass(frozen=True)
class PurposeMeasurement:
    purpose: object
    after_count: int | None
    collection: ItemCollection | None

    def diagnostic(self):
        p, n, collection = self.purpose, self.after_count, self.collection
        return dict(goal_id=p.goal_id, before_count=p.before_count, after_count=n,
                    observed_stock_delta=n - p.before_count if n is not None else None,
                    goal_stock_satisfied=n >= p.minimum if n is not None else None,
                    acquired_target_item=collection.item if collection else None,
                    acquired_target_count=collection.count if collection else None)


@dataclass(frozen=True)
class PurposeAssessment:
    measurements: tuple[PurposeMeasurement, ...] = ()
    progress: tuple[dict, ...] = ()
    # Difference of the existing bounded area coverage proxy, not ground
    # truth visibility or a claim to exact new cells in the world.
    coverage_revision_gain: int | None = None


def purpose_measurements(strategy, result, terminal, *, world_scope=None):
    """Calculate once from the correlated terminal, not a later Body frame."""
    if (strategy is None or terminal is None or not result.terminal_observed
            or terminal.sequence != (result.evidence or {}).get("after")
            or (terminal.subject_scope if world_scope is None else world_scope) != strategy.world_scope):
        return ()
    collection = result.collection
    if (collection is not None and (strategy.recipe[:1] != ("subject",)
            or (collection.entity_id, collection.born_seq) != strategy.recipe[1:3])):
        collection = None
    stock = {s.subject: s.value for s in terminal.percepts if s.type == "Inventory"}
    rows = []
    for purpose in strategy.purposes:
        counts = tuple(stock.get(item) if item in stock else
                       terminal.carried_stock.count(item) if terminal.carried_stock is not None else None
                       for item in purpose.items)
        known = bool(counts) and all(type(n) is int and n >= 0 for n in counts)
        rows.append(PurposeMeasurement(purpose, sum(counts) if known else None,
                    collection if collection and collection.item in purpose.items else None))
    return tuple(rows)
