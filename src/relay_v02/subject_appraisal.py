"""Schema-local, bounded appraisal of observed subjects.

Estimates describe observed comparisons and the conditions of the evidence,
not innate species capacities, physical eligibility, or a policy to act.
"""
from dataclasses import dataclass
from math import dist

from .survival import meter_pressure


def subject_ref(row):
    return (f"{row.entity_id}:{row.born_seq}"
            if row.born_seq is not None and row.born_seq > 0 else None)


def _target_ref(value):
    return value.removeprefix("subject:") if isinstance(value, str) else None


@dataclass(frozen=True)
class AppraisalUpdate:
    danger_status: int | None
    danger_subjects: tuple
    pressure: float | None
    changed: bool
    uncertain_closing: bool
    damage: bool


@dataclass
class _Subject:
    row: object
    anchor: float
    motion: str = "UNKNOWN"
    movement_origin: tuple | None = None
    movement_target: tuple | None = None
    movement_sequence: int = 0
    movement_time: int = 0
    closing: str = "UNKNOWN"
    closing_time: int = 0
    known: bool | None = None
    harm: bool = False
    harm_amount: int | None = None
    harm_condition: tuple | None = None
    difficulty: str = "UNKNOWN"
    attempts: int = 0
    condition: tuple | None = None
    present: bool = True
    route: str | None = None


class SubjectAppraisal:
    # These are observation-resolution bands, not physical/semantic ratings.
    # Anchor comparisons accumulate small displacements and don't switch on
    # alternating samples crossing a fixed distance bucket.
    _DISTANCE_DELTA = .75
    _MOTION_DELTA = .25
    _MOTION_RATIO = 1.25
    # Reobserved stationary interval invalidates the previous motion sample.
    # This only takes effect on a real received frame, never schedules a wake.
    _REOBSERVE_MS = 1000

    def __init__(self, danger_known):
        self._danger_known = danger_known
        self.reset()

    def reset(self):
        self._subjects = {}
        self._scope = None
        self._body_token = getattr(self, "_body_token", 0) + 1
        self._session = None
        self._condition = None
        self._health = None
        self._pending_damage = None
        self._signature = None
        self._danger_status = None
        self._danger_subjects = ()
        self._pressure = None
        self.revision = getattr(self, "revision", 0) + 1

    def _condition_for(self, frame, facts):
        equipment = frame.equipment
        armor = (tuple(equipment.slots[:4 if equipment.generalized else 1])
                 if equipment is not None else None)
        return (facts.get("BodyInWater"), facts.get("BodySubmerged"), armor)

    def _movement(self, subject, row, origin, frame):
        if origin is None or getattr(frame, "subject_scope", None) is None:
            subject.motion = "UNKNOWN"
            subject.movement_origin = subject.movement_target = None
            return
        target = tuple(x + y for x, y in zip(origin, row.relative_position, strict=True))
        if (subject.movement_origin is None or subject.movement_sequence >= frame.sequence
                or subject.movement_time >= frame.observed_at):
            subject.movement_origin, subject.movement_target = origin, target
            subject.movement_sequence, subject.movement_time = frame.sequence, frame.observed_at
            subject.motion = "UNKNOWN"
            return
        own = dist(origin, subject.movement_origin)
        other = dist(target, subject.movement_target)
        if max(own, other) < self._MOTION_DELTA:
            if frame.observed_at - subject.movement_time >= self._REOBSERVE_MS:
                subject.motion = "UNKNOWN"
                subject.movement_origin, subject.movement_target = origin, target
                subject.movement_sequence, subject.movement_time = frame.sequence, frame.observed_at
            return
        # Both displacements span exactly the same observed time interval.
        # This is not a maximum speed, pursuit result, or species ability.
        subject.motion = ("HIGHER" if other > own * self._MOTION_RATIO else
                          "LOWER" if own > other * self._MOTION_RATIO else "SIMILAR")
        subject.movement_origin, subject.movement_target = origin, target
        subject.movement_sequence, subject.movement_time = frame.sequence, frame.observed_at

    def _state_signature(self):
        return tuple((ref, s.present, s.known, s.harm, s.motion, s.closing,
                      s.difficulty, s.harm_amount, s.harm_condition, s.condition, s.anchor)
                     for ref, s in sorted(self._subjects.items()))

    def observe(self, frame, facts):
        rows = frame.nearby_subjects
        body_sample = bool(frame.percepts) and rows is not None
        session = (frame.self_id, frame.session_id)
        new_scope = getattr(frame, "subject_scope", None)
        if (self._session != session or frame.body_change is not None or
                (body_sample and new_scope != self._scope)):
            self.reset()
        self._session = session
        if body_sample:
            self._scope = new_scope
        if frame.body_change == "DIED":
            return AppraisalUpdate(None, (), None, True, False, False)

        if frame.damage is not None:
            source = frame.damage.observed_source
            subject = self._subjects.get(source) if source is not None else None
            # Multiple unresolved damage events could contribute to one HP
            # readback. Preserve each observed source's harm evidence, but
            # never attribute the combined amount to the most recent source.
            before = self._health if self._pending_damage is None and source is not None else None
            self._pending_damage = (source, before, frame.sequence, self._condition)
            if subject is not None:
                subject.harm = True
            self._danger_status = 1
            self._danger_subjects = tuple(s.row for s in self._subjects.values()
                                          if s.present and (s.harm or s.known is True))
            self._pressure = .95
            self.revision += 1
            self._signature = (self._state_signature(), self._condition, self._health, 1)
            return AppraisalUpdate(1, self._danger_subjects, .95, True, False, True)
        if rows is None:
            if facts:
                # A legacy body sample has no reliable individual view.
                self._subjects.clear()
                self._pending_damage = None
                self._condition = None
                self._health = facts.get("BodyHealth")
                self._danger_status = facts.get("Threat")
                self._danger_subjects = ()
                self._pressure = None
                signature = ("LEGACY", self._health, self._danger_status)
                changed = self._signature != signature
                self._signature = signature
                if changed:
                    self.revision += 1
                return AppraisalUpdate(self._danger_status, (), None, changed, False, False)
            return AppraisalUpdate(self._danger_status, self._danger_subjects,
                                   self._pressure, False, False, False)

        condition = self._condition_for(frame, facts)
        health = facts.get("BodyHealth")
        origin = getattr(frame, "subject_origin", None)
        known = {}
        unidentified = []
        current = {}
        for row in rows:
            key = row.kind, row.danger_hint
            if key not in known:
                known[key] = self._danger_known(*key)
            ref = subject_ref(row)
            if ref is None:
                unidentified.append((row, known[key]))
                continue
            s = self._subjects.get(ref)
            # Reappearance after an occlusion resets motion and anchors.
            if s is None or s.row.kind != row.kind:
                s = _Subject(row, row.distance, condition=condition)
            elif not s.present or s.condition != condition:
                s.row = row
                s.anchor = row.distance
                s.motion = s.closing = "UNKNOWN"
                s.movement_origin = s.movement_target = None
                if s.condition != condition:
                    s.difficulty, s.attempts = "UNKNOWN", 0
                    s.harm_amount, s.harm_condition = None, None
                s.condition = condition
            else:
                delta = row.distance - s.anchor
                if abs(delta) >= self._DISTANCE_DELTA:
                    s.closing = "APPROACHING" if delta < 0. else "RECEDING"
                    s.closing_time = frame.observed_at
                    s.anchor = row.distance
                elif frame.observed_at - s.closing_time >= self._REOBSERVE_MS:
                    s.closing = "UNKNOWN"
            s.present, s.row, s.known = True, row, known[key]
            walk = frame.walk
            approaches = ((*walk.approaches, walk.destination) if walk is not None else ())
            route = next((d.route_key for d in approaches if d is not None and
                          d.target == "subject:" + ref and d.route_key is not None), None)
            if route is not None:
                if s.route is not None and route != s.route:
                    s.difficulty, s.attempts = "UNKNOWN", 0
                s.route = route
            self._movement(s, row, origin, frame)
            if self._pending_damage is not None:
                source, before, seq, old_condition = self._pending_damage
                if source == ref:
                    s.harm = True
                    # Admit net HP loss only on an immediately successive
                    # observation in the same known body condition.
                    if (frame.sequence == seq + 1 and old_condition == condition
                            and before is not None and health is not None and before > health):
                        s.harm_amount = before - health
                        s.harm_condition = condition
            current[ref] = s

        # Occlusion is not a safe classification. Remember bounded previously
        # observed harmful subjects without presenting them as current Targets.
        if not frame.nearby_subjects_complete:
            for ref, s in self._subjects.items():
                if (ref not in current and (s.harm or s.known is True) and len(current) < 16
                        and all(other.row.entity_id != s.row.entity_id for other in current.values())):
                    s.present = False
                    s.motion = s.closing = "UNKNOWN"
                    s.movement_origin = s.movement_target = None
                    current[ref] = s
        self._subjects = current
        self._pending_damage = None
        self._condition, self._health = condition, health
        danger_rows = tuple(s.row for s in current.values()
                            if s.present and (s.known is True or s.harm))
        danger_rows += tuple(row for row, hint in unidentified if hint is True)
        full_clear = (frame.nearby_subjects_complete and all(s.known is False and not s.harm
                                                           for s in current.values())
                      and all(hint is False for _, hint in unidentified))
        status = 1 if danger_rows else 0 if full_clear else None
        horizon = frame.nearby_subjects_range
        pressures = [max(0., min(1., 1. - s.anchor / horizon))
                     for s in current.values() if s.present and (s.known is True or s.harm)]
        pressures.extend(max(0., min(1., 1. - row.distance / horizon))
                         for row, hint in unidentified if hint is True)
        # A witnessed loss relative to current HP is a contextual risk, not
        # an estimate of enemy attack strength. It can raise but never lower
        # the existing threat from physical proximity.
        if health is not None and health > 0:
            pressures.extend(min(1., s.harm_amount / health) for s in current.values()
                             if s.present and s.harm_amount is not None and s.harm_condition == condition)
        injury = meter_pressure("BodyHealth", health) or 0.
        pressure = round(.25 + .70 * max(max(pressures), injury), 2) if pressures else None
        uncertain_closing = any(s.present and s.known is None and not s.harm and
                                s.closing == "APPROACHING" for s in current.values())
        signature = (self._state_signature(), condition, health, status,
                     tuple((r.entity_id, r.kind, h) for r, h in unidentified))
        changed = signature != self._signature
        if changed:
            self.revision += 1
        self._signature = signature
        self._danger_status, self._danger_subjects, self._pressure = status, danger_rows, pressure
        return AppraisalUpdate(status, danger_rows, pressure, changed, uncertain_closing, False)

    def attempt_context(self, target):
        ref = _target_ref(target)
        s = self._subjects.get(ref)
        if s is None or not s.present:
            return None
        return self._session, self._scope, self._body_token, ref, (s.row.kind, s.condition), s.route

    def note_attempt(self, target, reason, outcome=None, *, context=None):
        """Only positive current individual scope; refusal is route evidence,
        never a claim that the target is faster or capture is impossible."""
        subject = self._subjects.get(_target_ref(target))
        if context is not None and context != self.attempt_context(target):
            return False
        if subject is None or not subject.present:
            return False
        if outcome == "SUCCESS":
            if subject.attempts == 0:
                return False
            subject.attempts = 0
            subject.difficulty = "UNKNOWN"
        elif (reason in {"ROUTE_UNCONFIRMED", "ROUTE_UNKNOWN", "ROUTE_BLOCKED",
                          "NO_ROUTE", "NO_PROGRESS", "BLOCKED", "DESTINATION_BLOCKED",
                          "NO_OBSERVED_PROGRESS", "DESTINATION_NO_PROGRESS"} and outcome != "UNKNOWN"):
            subject.attempts = min(2, subject.attempts + 1)
            new = "APPROACH_DIFFICULT" if subject.attempts >= 2 else "APPROACH_FAILED"
            if new == subject.difficulty:
                return False
            subject.difficulty = new
        else:
            return False
        if self._signature is not None:
            self._signature = (self._state_signature(), *self._signature[1:])
        self.revision += 1
        return True

    def view(self, target=None):
        ref_filter = _target_ref(target)
        rows = []
        for ref, s in self._subjects.items():
            if ref_filter is not None and ref != ref_filter:
                continue
            if not s.present:
                if ref_filter is None and (s.harm or s.known is True):
                    rows.append(dict(subject=ref, kind=s.row.kind, current="UNKNOWN",
                                     danger="LAST_OBSERVED_HARM" if s.harm else "LAST_KNOWN_DANGER",
                                     basis="OCCLUDED"))
                continue
            row = dict(subject=ref, kind=s.row.kind, current="OBSERVED",
                       distance_estimate=round(s.anchor, 1),
                       motion=s.motion, closing=s.closing,
                       motion_basis="OBSERVED_DISPLACEMENT" if s.motion != "UNKNOWN" else "UNKNOWN",
                       danger=("OBSERVED_HARM" if s.harm else "KNOWN_DANGER" if s.known is True else
                               "NO_DANGER_INDICATION" if s.known is False else "UNKNOWN"),
                       difficulty=s.difficulty)
            if s.harm_amount is not None and s.harm_condition == self._condition:
                row["observed_net_hp_loss"] = s.harm_amount
            if s.harm or s.known is True:
                # Harm to the Self is contextual risk, not comparable combat
                # output or proof of the other's maximum strength.
                row["power"] = "UNKNOWN"
                if self._health is not None:
                    row["current_hp"] = self._health
            if s.condition is not None and s.condition[0] is not None:
                row["self_in_water"] = bool(s.condition[0])
            rows.append(row)
        # Current rows follow adapter order and never infer a missing identity.
        return tuple(rows)
