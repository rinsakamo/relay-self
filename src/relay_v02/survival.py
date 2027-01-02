"""SC12 survival facts: a small, volatile response, never a new body meter."""

from .observations import LIMITS

HUNGER_GOAL = "hunger:SATISFY_HUNGER:self"
FOOD_RESERVE_GOAL = "acquisition:KEEP_FOOD:self"
RECOVERY_GOAL = "recovery:RECOVER:self"
BREATHING_GOAL = "breathing:ASCEND:self"
# An emergency fallback, not the normal time to start breathing.
REFLEX_OXYGEN_LIMIT = LIMITS["BodyOxygen"] // 4
THREAT_GOAL = "threat:AVOID:self"
COMBAT_GOAL = "combat:CONFRONT:self"
REST_GOAL = "fatigue:REST:self"
SLEEP_GOAL = "fatigue:SLEEP:self"
SURVIVAL_GOALS = frozenset({BREATHING_GOAL, THREAT_GOAL, COMBAT_GOAL, REST_GOAL, SLEEP_GOAL})
# A sampled interval or actual recovery, not a timer-triggered inference.
_REST_SAMPLE_MS = 1000


def meter_pressure(kind, value):
    return None if value is None else (LIMITS[kind] - value) / LIMITS[kind]


def breathing_pressure(oxygen):
    """Bounded reciprocal pressure; no urgency inferred from unknown oxygen."""
    if oxygen is None:
        return None
    return min(1.0, (LIMITS["BodyOxygen"] - oxygen) / max(1, oxygen))


class FatigueResponse:
    """One optional, same-body activity/relief episode; no clock or saved fatigue."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.opening = None
        self.previous_hunger = None
        self.daylight = None
        self._pause = None

    def observe(self, frame, facts):
        if frame.body_change is not None:
            self.reset()
        if frame.damage is not None:
            self._pause = None
        if not facts or frame.body_change == "DIED":
            return

        if "Daylight" in facts:
            self.daylight = facts["Daylight"]
        health = facts.get("BodyHealth")
        if "BodyHunger" in facts:
            previous, self.previous_hunger = self.previous_hunger, facts["BodyHunger"]
            if (
                self.opening is None and health is not None and health > 0
                and previous is not None and self.previous_hunger is not None
                and self.previous_hunger < previous and facts.get("Stationary") == 0
                and facts.get("Resting") != 1 and facts.get("Sleeping") != 1
                and facts.get("Threat") != 1
            ):
                # A visible activity + depletion correlation is only a modest drive,
                # not a measured fatigue value or a diagnosis of what caused depletion.
                self.opening = frame.sequence

        calm = (
            health is not None and health > 0 and facts.get("Threat") == 0
            and facts.get("NearbyReady") == 1
        )
        resting, sleeping = facts.get("Resting"), facts.get("Sleeping")
        if not calm or resting == sleeping == 1:
            self._pause = None
            return
        cell = tuple(facts.get(f"Bed{axis}") for axis in "XYZ")
        pose = None
        if sleeping == 1 and None not in cell:
            pose = ("sleep", cell)
        elif resting == 1 and facts.get("Stationary") == 1:
            pose = ("rest",)

        before = self._pause
        if before is not None:
            old_pose, at, previous_health = before
            standing_after = (
                old_pose == ("rest",) and resting == 0 and sleeping != 1
                and facts.get("Stationary") == 1
            ) or (old_pose[0] == "sleep" and sleeping == 0)
            relevant = pose == old_pose or (pose is None and standing_after)
            if (
                relevant and health >= previous_health and frame.observed_at > at
                and (health > previous_health or frame.observed_at - at >= _REST_SAMPLE_MS)
            ):
                self.opening = None
            if pose == old_pose and health >= previous_health:
                return
        # UNKNOWN, conflicting pose, hazard or an interrupted interval cannot
        # attest relief; a later new resting observation starts a new interval.
        self._pause = (pose, frame.observed_at, health) if pose is not None else None

    def pressure(self):
        if self.opening is None:
            return 0.0, 0.0
        if self.daylight == 1:
            return 0.22, 0.0
        if self.daylight == 0:
            return 0.12, 0.32
        return 0.18, 0.10
