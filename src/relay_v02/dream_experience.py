"""Bounded remembered outcome evidence for ordinary DREAM review."""

import math
import re
from dataclasses import dataclass
from datetime import datetime

from .creation import corroborates_creation, placement_product
from .observations import LIMITS, observed_block_name, observed_entity_kind
from .observed_effects import measured_effect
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
    # Verified experiments are distinct from ordinary physical terminals.
    verification: tuple = ()
    observed_types: tuple = ()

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
        if self.verification:
            result["verification"] = dict(self.verification)
        if self.observed_types:
            result["observed_types"] = [list(row) for row in self.observed_types]
        return result


_OPERATIONS = {"PICKUP": "ACQUIRE"}
_PLACE = re.compile(r"[a-z0-9_.:/-]{1,128}@[1-9][0-9]{0,15}:-?[0-9]{1,9}:-?[0-9]{1,5}:-?[0-9]{1,9}(?:#[a-z0-9_]+)?")


def _bounded_pair(value):
    if (type(value) is list and len(value) == 2
            and all(type(pair) is list and len(pair) == 2 and all(
                type(n) is int and 0 <= n <= LIMITS["Inventory"] for n in pair) for pair in value)):
        return tuple(tuple(pair) for pair in value)
    return ()


def _ordered_native_evidence(evidence):
    seq = tuple(evidence.get(key) for key in ("before", "ack", "after"))
    return all(type(n) is int for n in seq) and 0 <= seq[0] < seq[1] < seq[2]


def observed_types_projection(operation, outcome, evidence):
    """Concrete types retained by Action only after matching its receipt.
    Reject malformed, out-of-kind, nonterminal and opaque target data."""
    allowed = {"DIG": {"block"}, "ACQUIRE": {"item"}, "HARVEST": {"crop"}, "LOOK": {"block", "entity"}}
    rows = evidence.get("observed_types")
    if (outcome != "SUCCESS" or operation not in allowed
            or not _ordered_native_evidence(evidence)
            or not isinstance(evidence.get("native_session"), str)
            or not evidence["native_session"] or type(rows) is not list
            or not 1 <= len(rows) <= (23 if operation == "LOOK" else 1)
            or not all(type(row) is list and len(row) == 2 and type(row[0]) is str and row[0] in allowed[operation]
                       and (observed_entity_kind(row[1]) if row[0] == "entity"
                            else observed_block_name(row[1])) for row in rows)):
        return ()
    return tuple(dict.fromkeys(tuple(row) for row in rows))


def dream_projection(record_id, event, skill, outcome, reason, at, session_id, review_session, level):
    """Only a validated indexed terminal is supplied by Memory. Strip authority/identities."""
    try:
        if (type(at) is not str or len(at) > 64 or datetime.fromisoformat(at).tzinfo is None):
            return None
    except ValueError:
        return None
    row = event["payload"]
    operation = _OPERATIONS.get(skill, skill)
    if skill == "EQUIP":
        operation = "PREPARE_HAND" if reason == "OBSERVED_FARM_HAND" else "USE"
    elif skill == "UNEQUIP":
        operation = "UNUSE"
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
    elif operation in {"CRAFT", "TABLE_CRAFT", "DEPOSIT", "WITHDRAW", "USE", "UNUSE", "PREPARE_HAND"} and outcome == "SUCCESS":
        effect = measured_effect(operation, raw, evidence, row.get("request_id"))
        if effect is not None:
            if operation in {"CRAFT", "TABLE_CRAFT"}:
                product, ingredients = effect["product"], effect["ingredients"]
                before, after = effect["before"], effect["after"]
                if len(ingredients) == 1:
                    material = ingredients[0][0]
                    target = (("material", material), ("product", product))
                    facts = (("material_before", before[material]), ("product_before", before[product]),
                             ("material_after", after[material]), ("product_after", after[product]))
                else:
                    target = (("product", product),)
                    facts = (("ingredients", tuple((name, before[name], after[name]) for name, _ in ingredients)),
                             ("product_before", before[product]), ("product_after", after[product]))
            elif operation in {"DEPOSIT", "WITHDRAW"}:
                target = (("item", effect["item"]), ("transfer_role", effect["role"]))
                facts = (("inventory_before", effect["before"]), ("inventory_after", effect["after"]))
            elif operation == "PREPARE_HAND":
                target = (("item", effect["item"]), ("equipment_role", "hand"))
                facts = tuple((k, effect[k]) for k in ("count", "hand_slot", "source_slot", "returned", "returned_count"))
            else:
                target = (("item", effect["item"]), ("equipment_role", effect["role"]))
                facts = (("equipped", effect["equipped"]),)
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
    observed_types = observed_types_projection(operation, outcome, evidence)
    if observed_types and operation == "DIG":
        target = (("material", observed_types[0][1]),)
    elif observed_types and operation == "ACQUIRE":
        target = (("item", observed_types[0][1]),)
    elif observed_types and operation == "HARVEST":
        target = (("kind", observed_types[0][1]),)
    return DreamExperience(
        record_id, skill, operation, outcome, reason, at,
        "EARLIER_ACTION_CURRENT_STATE_UNVERIFIED" if session_id == review_session
        else "PAST_SESSION_CURRENT_WORLD_BODY_UNKNOWN",
        review_session, target, facts,
        level if isinstance(level, str) and re.fullmatch(r"[a-z0-9_.-]{1,48}:[a-z0-9_./-]{1,64}", level) else None,
        observed_types=observed_types,
    )


def related_outcome_pair(first, second):
    """Only candidate comparison; related target does not prove same conditions."""
    if (first.record_id == second.record_id or first.operation != second.operation
            or first.observed_level != second.observed_level):
        return False
    a, b = dict(first.verification), dict(second.verification)
    if a and b:
        return (a.get("knowledge_id") != b.get("knowledge_id")
                and all(a.get(k) == b.get(k) for k in ("predicate", "subject"))
                and {a.get("verification_status"), b.get("verification_status")} == {"SUPPORTED", "REFUTED"})
    return (bool(first.target) and first.target == second.target
            and {first.outcome, second.outcome} == {"SUCCESS", "FAILED"})
