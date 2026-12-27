"""Bounded remembered outcome evidence for ordinary DREAM review."""

import math
import re
from dataclasses import dataclass
from datetime import datetime

from .creation import RECIPES, corroborates_creation, placement_product, recipe_product
from .observations import observed_entity_kind
from .walk import FRONTIER_DISTANCE, MOVE_DESTINATION_MAX_SEGMENTS, frontier_control, subject_target


@dataclass(frozen=True)
class DreamExperience:
    record_id: str
    skill: str
    operation: str
    outcome: str
    reason: str
    at: str
    scope_relationship: str
    review_session: str
    target: tuple = ()
    facts: tuple = ()
    observed_level: str | None = None

    def view(self):
        result = dict(record_id=self.record_id, skill=self.skill, operation=self.operation,
                      outcome=self.outcome, reason=self.reason, at=self.at,
                      epistemic_status="REMEMBERED", scope_relationship=self.scope_relationship)
        if self.observed_level is not None:
            result["observed_level"] = self.observed_level
        if self.target:
            result["target"] = dict(self.target)
        if self.facts:
            result["facts"] = dict(self.facts)
        return result


_OPERATIONS = {"PICKUP": "ACQUIRE"}
_PLACE = re.compile(r"[a-z0-9_.:/-]{1,128}@[1-9][0-9]{0,15}:-?[0-9]{1,9}:-?[0-9]{1,5}:-?[0-9]{1,9}(?:#[a-z0-9_]+)?")


def _bounded_pair(value):
    if (type(value) is list and len(value) == 2
            and all(type(pair) is list and len(pair) == 2 and all(
                type(n) is int and 0 <= n <= 64 for n in pair) for pair in value)):
        return tuple(tuple(pair) for pair in value)
    return ()


def _ordered_native_evidence(evidence):
    seq = tuple(evidence.get(key) for key in ("before", "ack", "after"))
    return all(type(n) is int for n in seq) and 0 <= seq[0] < seq[1] < seq[2]


def dream_projection(record_id, event, skill, outcome, reason, at, session_id, review_session, level):
    """Only a validated indexed terminal is supplied by Memory. Strip authority/identities."""
    try:
        if (type(at) is not str or len(at) > 64 or datetime.fromisoformat(at).tzinfo is None):
            return None
    except ValueError:
        return None
    row = event["payload"]
    operation = _OPERATIONS.get(skill, skill)
    if row.get("operation", operation) != operation:
        return None
    raw = row.get("target")
    target, facts = (), ()
    evidence = row.get("native_evidence")
    evidence = evidence if isinstance(evidence, dict) else {}
    if skill == "MOVE":
        direction = frontier_control(raw)
        if direction is not None:
            target = (("kind", "frontier"), ("direction", direction))
        elif raw == "shelter":
            target = (("kind", "shelter"),)
        elif subject_target(raw) is not None:
            target = (("kind", "tracked_subject"),)
        elif isinstance(raw, str) and re.fullmatch(r"step:[1-9][0-9]{0,15}", raw):
            target = (("kind", "adjacent_step"),)
        segments = evidence.get("segments")
        if type(segments) is int and 1 <= segments <= MOVE_DESTINATION_MAX_SEGMENTS:
            facts = (("segments", segments),)
        if direction is not None and evidence.get("frontier") == raw:
            progress, distance = evidence.get("progress_blocks"), evidence.get("horizontal_blocks")
            if all(type(n) in (int, float) and math.isfinite(n) and
                   abs(n) <= FRONTIER_DISTANCE for n in (progress, distance)) and distance >= abs(progress):
                facts += (("progress_blocks", progress), ("horizontal_blocks", distance))
    elif skill == "CRAFT" and isinstance(raw, str) and raw in RECIPES:
        target = (("material", RECIPES[raw]["material"]), ("product", recipe_product(raw)))
        readings = _bounded_pair(evidence.get("craft_quantities"))
        if readings and _ordered_native_evidence(evidence) and corroborates_creation("CRAFT", *readings, raw):
            facts = (("material_before", readings[0][0]), ("product_before", readings[0][1]),
                     ("material_after", readings[1][0]), ("product_after", readings[1][1]))
    elif skill == "PLACE" and isinstance(raw, str) and _PLACE.fullmatch(raw):
        item = placement_product(raw)
        if item is not None:
            target = (("material", item),)
            readings = _bounded_pair(evidence.get("classification_quantities"))
            if readings and _ordered_native_evidence(evidence) and corroborates_creation("PLACE", *readings, raw):
                facts = (("inventory_before", readings[0][0]), ("inventory_after", readings[1][0]),
                         ("cell_before", readings[0][1]), ("cell_after", readings[1][1]))
    elif skill == "EAT" and observed_entity_kind(raw):
        target = (("item", raw),)
        readings = _bounded_pair(evidence.get("classification_quantities"))
        if (readings and _ordered_native_evidence(evidence)
                and 0 <= readings[0][0] < readings[1][0] <= 20
                and readings[0][1] > 0 and readings[1][1] == readings[0][1] - 1):
            facts = (("hunger_before", readings[0][0]), ("inventory_before", readings[0][1]),
                     ("hunger_after", readings[1][0]), ("inventory_after", readings[1][1]))
    elif skill == "SLEEP":
        target = (("kind", "bed"),)
    return DreamExperience(
        record_id, skill, operation, outcome, reason, at,
        "EARLIER_ACTION_CURRENT_STATE_UNVERIFIED" if session_id == review_session
        else "PAST_SESSION_CURRENT_WORLD_BODY_UNKNOWN",
        review_session, target, facts,
        level if isinstance(level, str) and re.fullmatch(r"[a-z0-9_.-]{1,48}:[a-z0-9_./-]{1,64}", level) else None,
    )
