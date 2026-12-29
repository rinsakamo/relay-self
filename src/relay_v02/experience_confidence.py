"""Freshness of observed judgments, never physical authority."""

from math import isfinite

# A policy-level timescale, not a species property. Repeated independent
# evidence starts stronger, so it takes longer to become uncertain again.
OBSERVED_HALF_LIFE_MS = 60_000


def decayed_weight(weight, elapsed_ms, *, half_life_ms):
    """Evaluate nonnegative weight lazily; a backwards clock never strengthens it."""
    if (type(weight) not in (int, float) or not isfinite(weight) or weight < 0
            or type(elapsed_ms) not in (int, float) or not isfinite(elapsed_ms)
            or type(half_life_ms) not in (int, float) or not isfinite(half_life_ms)
            or half_life_ms <= 0):
        raise ValueError("invalid observed evidence freshness")
    return weight * 2.0 ** (-max(0, elapsed_ms) / half_life_ms)


def confidence_band(positive, negative):
    """Opposing independent observations cancel instead of inventing a fact."""
    score = positive - negative
    # Coarse changes only: small decay on every frame cannot wake L1.
    if abs(score) < .15:
        return "UNKNOWN", 0
    return ("EASIER" if score > 0 else "HARDER",
            3 if abs(score) >= 1.5 else 2 if abs(score) >= .5 else 1)


def condition_key(frame, facts):
    """Comparable measured body conditions, never inferred tool identity."""
    import json

    water, submerged = (facts.get(key) if facts.get(key) in (0, 1) else None
                        for key in ("BodyInWater", "BodySubmerged"))
    equipment = frame.equipment
    armor = (tuple("empty" if code == 0 else equipment.item_name(code)
                   for code in equipment.slots[:4 if equipment.generalized else 1])
             if equipment is not None else None)
    if water is None and submerged is None and armor is None:
        return None
    # Physical local route proof is a separate exact condition. Ambient
    # flowers/trees appearing in an unrelated bearing are not body changes.
    return json.dumps([water, submerged, armor], separators=(",", ":"))


def complete_condition(condition):
    import json
    water, submerged, armor = json.loads(condition)
    return water is not None and submerged is not None and (
        armor is not None and len(armor) == 4 and all(v is not None for v in armor))


def observed_result(operation, outcome, reason):
    """Independent approach terminals only, not unissued/refusal/unknown results."""
    if operation != "MOVE":
        return None
    if outcome == "SUCCESS" and reason == "DESTINATION_ARRIVED":
        return 1
    if outcome == "FAILED" and reason in {"DESTINATION_BLOCKED", "DESTINATION_NO_PROGRESS"}:
        return -1
    return None


def evidence_totals(rows, *, scope, subject, route, observed_at, complete):
    """Read bounded typed history. Same-kind/different-world evidence is weak context."""
    positive = negative = 0.0
    for old_scope, old_subject, old_route, at, sign in rows:
        if type(at) is not int or at > observed_at or sign not in (-1, 1):
            continue
        # ID is meaningful only inside the same body/world/session. A
        # previous session may share a dimension label, not World identity.
        exact = complete and old_scope == scope and old_subject == subject and bool(route) and route == old_route
        weight = (1.0 if exact else .35 if old_scope == scope else .2) * (1 if complete else .5)
        value = decayed_weight(weight, observed_at - at, half_life_ms=OBSERVED_HALF_LIFE_MS)
        if sign > 0:
            positive += value
        else:
            negative += value
    return positive, negative


def combat_band(positive, negative):
    """A hit without observed harm is weak exchange evidence, not relative power.

    Never let repeated weak hits alone become a confident claim of superiority.
    Stronger adverse evidence can still be weakened by later comparable hits.
    """
    direction, band = confidence_band(min(.49, positive), negative)
    return ({"EASIER": "FAVORABLE", "HARDER": "UNFAVORABLE"}.get(direction, "UNKNOWN"), band)


def combat_weight(sign, elapsed_ms, quality=1.0):
    return decayed_weight((.25 if sign > 0 else 1.) * quality, elapsed_ms,
                          half_life_ms=OBSERVED_HALF_LIFE_MS)
