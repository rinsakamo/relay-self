"""SLEEP uses a witnessed adjacent bed and is distinct from REST and DREAM."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .decision import Goal
    from .plugins import Ref

BED_FIELDS = tuple((f"Bed{axis}", "self") for axis in "XYZ")
SLEEP_FIELDS = (("Sleeping", "self"), *BED_FIELDS)


def bed_target(cell):
    return "bed:" + ":".join(map(str, cell))


def sleep_target(perception):
    facts = tuple(perception.get(*key) for key in (*SLEEP_FIELDS, ("Stationary", "self")))
    if not all(f.frame is not None and f.frame.sequence == perception.body_sequence for f in facts):
        return None
    sleeping, *xyz, stationary = (f.state.value for f in facts)
    if (
        sleeping != 1 and stationary == 1 and None not in xyz
        and perception.operation_ready("SLEEP")
    ):
        return bed_target(xyz)
    return None


def witnessed_sleep(target, before, during, after):
    return (
        before is not None and 1 != before[0] and None not in before[1:]
        and during is not None and during == (1, *before[1:])
        and target == bed_target(before[1:]) and after[0] == 0
    )


@dataclass
class SleepDreamScope:
    """Ephemeral evidence for one physical Run; never controls sleep or schedules THINK."""

    ref: "Ref"
    body_epoch: int
    bed: str
    goal: "Goal"
    health: int
    opening_sequence: int | None = None
    sustained: bool = False
    awoke: bool = False
    invalid: bool = False

    @property
    def can_start(self):
        return self.sustained and not (self.awoke or self.invalid)

    def _probe(self, frame, purpose):
        probe, _, index = (frame.native_probe or "").rpartition(":")
        return (
            probe == f"{self.ref.request_id}:{purpose}" and index.isascii() and index.isdecimal()
        )

    def observe(self, p, frame, *, danger=...):
        if self.invalid:
            return False
        if (
            (p.self_id, p.session_id, p.body_epoch)
            != (self.ref.self_id, self.ref.session_id, self.body_epoch)
            or frame.body_change is not None or frame.damage is not None
        ):
            self.invalid = True
            return False
        if not frame.percepts:
            return False  # Speech is neither health nor evidence of waking.
        facts = {item.type: item.value for item in frame.percepts if item.subject == "self"}
        sleeping, health = facts.get("Sleeping"), facts.get("BodyHealth")
        cell = tuple(facts.get(f"Bed{axis}") for axis in "XYZ")
        bound = None not in cell and self.bed == bed_target(cell)
        safe = (
            facts.get("SleepSafe") == 1 and (facts.get("Threat") if danger is ... else danger) == 0
            and health is not None and health > 0 and health >= self.health
        )
        if not safe:
            self.invalid = True
            return False
        self.health = health
        if self.opening_sequence is None:
            # The existing adapter emits this probe only after the matched
            # SLEEP ACK. Positive current same-actor pose and bed are still required.
            if self._probe(frame, "sleep") and sleeping == 1:
                self.invalid = not bound or facts.get("Resting") == 1
                if not self.invalid:
                    self.opening_sequence = frame.sequence
            return False

        if sleeping not in (0, 1):
            self.invalid = True
            return False
        if sleeping == 0:
            # Healthy normal waking closes admission, not an already-started
            # bounded review. Later damage/body loss still invalidates that review.
            self.awoke = True
            return False
        if self.awoke or not bound or facts.get("Resting") == 1:
            self.invalid = True
            return False
        stationary = facts.get("Stationary") == 1
        if self.sustained:
            self.invalid = not stationary
        elif stationary and self._probe(frame, "sleep_end"):
            # Existing dwell samples follow the body owner's wait, without a new timer.
            self.sustained = True
            return True
        return False
