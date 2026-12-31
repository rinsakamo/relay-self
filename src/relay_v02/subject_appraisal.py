"""Schema-local, bounded appraisal of observed subjects.

Estimates describe observed comparisons and the conditions of the evidence,
not innate species capacities, physical eligibility, or a policy to act.
"""
from dataclasses import dataclass
from math import dist

from .experience_confidence import (
    OBSERVED_HALF_LIFE_MS,
    combat_band,
    combat_weight,
    complete_condition,
    condition_key,
    decayed_weight,
)
from .observations import LIMITS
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
    imminent: bool = False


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
    harm_at: int | None = None
    difficulty: str = "UNKNOWN"
    attempts: float = 0
    attempt_at: int | None = None
    condition: tuple | None = None
    present: bool = True
    route: str | None = None
    judgement_condition: str | None = None
    historical_difficulty: tuple[str, int] = ("UNKNOWN", 0)
    combat_samples: tuple = ()
    combat: tuple[str, int] = ("UNKNOWN", 0)
    combat_basis: str | None = None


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

    def __init__(self, danger_known, judgement=None):
        self._danger_known = danger_known
        self._judgement = judgement
        self._combat_history = self._combat_sink = None
        self.reset()

    def configure_combat(self, history=None, sink=None):
        """Runtime's bounded Memory query and accepted independent harm sink."""
        self._combat_history, self._combat_sink = history, sink

    def reset(self):
        self._subjects = {}
        self._scope = None
        self._body_token = getattr(self, "_body_token", 0) + 1
        self._session = None
        self._condition = None
        self._health = None
        self._pending_damage = None
        self._damage_revision = 0
        self._sample_sequence = None
        self._signature = None
        self._danger_status = None
        self._danger_subjects = ()
        self._pressure = None
        self._imminent = False
        self._incoming = {}  # transient positive incoming-object evidence only
        self._observed_clock = None
        self.revision = getattr(self, "revision", 0) + 1

    def _condition_for(self, frame, facts):
        equipment = frame.equipment
        armor = (equipment.equipped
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
                      s.difficulty, s.historical_difficulty, s.harm_amount, s.harm_condition, s.condition, s.anchor, s.combat, s.combat_basis)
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
            self._damage_revision += 1
            source = frame.damage.observed_source
            subject = self._subjects.get(source) if source is not None else None
            # Multiple unresolved damage events could contribute to one HP
            # readback. Preserve each observed source's harm evidence, but
            # never attribute the combined amount to the most recent source.
            prior_kind = subject.row.kind if subject is not None and subject.present else None
            before = self._health if self._pending_damage is None and prior_kind is not None else None
            self._pending_damage = (source, before, frame.sequence, self._condition, prior_kind)
            if subject is not None:
                subject.harm = True
            self._danger_status = 1
            self._danger_subjects = tuple(s.row for s in self._subjects.values()
                                          if s.present and (s.harm or s.known is True))
            self._pressure = .95
            self._imminent = True
            self.revision += 1
            self._signature = (self._state_signature(), self._condition, self._health, 1)
            return AppraisalUpdate(1, self._danger_subjects, .95, True, False, True, True)
        cue = frame.attack_cue
        if (cue is not None and cue.signal == "INCOMING_OBJECT" and cue.toward_self is True
                and self._scope is not None):
            subject = self._subjects.get(cue.observed_source)
            if subject is not None and subject.present and subject.row.projectile:
                self._incoming[cue.observed_source] = (frame.observed_at, subject.row.distance)
                self._danger_status = 1
                self._danger_subjects = tuple(dict.fromkeys((*self._danger_subjects, subject.row)))
                self._pressure = .95
                self._imminent = True
                self.revision += 1
                return AppraisalUpdate(1, self._danger_subjects, .95, True, False, False, True)
        if rows is None:
            if facts:
                # A legacy body sample has no reliable individual view.
                self._subjects.clear()
                self._incoming.clear()
                self._pending_damage = None
                self._condition = None
                self._health = facts.get("BodyHealth")
                self._danger_status = facts.get("Threat")
                self._danger_subjects = ()
                self._pressure = None
                self._imminent = self._danger_status == 1
                signature = ("LEGACY", self._health, self._danger_status)
                changed = self._signature != signature
                self._signature = signature
                if changed:
                    self.revision += 1
                return AppraisalUpdate(self._danger_status, (), None, changed, False, False, self._imminent)
            return AppraisalUpdate(self._danger_status, self._danger_subjects,
                                   self._pressure, False, False, False, self._imminent)

        condition = self._condition_for(frame, facts)
        judgement_condition = condition_key(frame, facts)
        self._sample_sequence = frame.sequence
        advancing_clock = self._observed_clock is None or frame.observed_at >= self._observed_clock
        if advancing_clock:
            self._observed_clock = frame.observed_at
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
                    s.difficulty, s.attempts, s.attempt_at = "UNKNOWN", 0, None
                    s.harm_amount, s.harm_condition, s.harm_at = None, None, None
                    s.combat_samples = ()
                    s.combat = ("UNKNOWN", 0)
                    s.combat_basis = None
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
                    s.difficulty, s.attempts, s.attempt_at = "UNKNOWN", 0, None
                s.route = route
            if advancing_clock and s.attempt_at is not None:
                s.difficulty = self._difficulty(self._local_weight(s))
            # Only a positively reobserved relevant condition can use past
            # difficulty. No current grant, danger or classification follows.
            s.judgement_condition = judgement_condition
            s.historical_difficulty = ("UNKNOWN", 0)
            if self._judgement is not None and advancing_clock and judgement_condition is not None and self._scope is not None:
                s.historical_difficulty = self._judgement(ref, row.kind, judgement_condition,
                                                          route, frame.observed_at)
            self._movement(s, row, origin, frame)
            if self._pending_damage is not None:
                source, before, seq, old_condition, prior_kind = self._pending_damage
                if source == ref and (prior_kind is None or prior_kind == row.kind):
                    s.harm = True
                    # Admit net HP loss only on an immediately successive
                    # observation in the same known body condition.
                    if (frame.sequence == seq + 1 and old_condition == condition
                            and before is not None and health is not None and before > health):
                        s.harm_amount = before - health
                        s.harm_condition = condition
                        s.harm_at = frame.observed_at
                        if advancing_clock and self._scope is not None:
                            self._note_combat(s, frame.sequence, frame.observed_at, -1)
                            if (self._combat_sink is not None and judgement_condition is not None
                                    and complete_condition(judgement_condition)):
                                self._combat_sink(frame, dict(
                                    operation="COMBAT", subject=ref, kind=row.kind,
                                    condition=judgement_condition, observed_at=frame.observed_at,
                                    observed_sequence=frame.sequence, issued_sequence=seq,
                                    before_hp=before, after_hp=health,
                                    basis="OBSERVED_SOURCE_HP_LOSS"))
            if advancing_clock:
                if s.harm_at is not None and combat_weight(-1, frame.observed_at - s.harm_at) < .15:
                    # Do not present stale exact damage as recent observed loss.
                    # Observed source identity still informs danger recognition.
                    s.harm_amount, s.harm_condition, s.harm_at = None, None, None
                self._refresh_combat(s, frame.observed_at)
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
        damage_source = self._pending_damage[0] if self._pending_damage is not None else None
        self._subjects = current
        self._pending_damage = None
        self._condition, self._health = condition, health
        self._incoming = {ref: stamp for ref, stamp in self._incoming.items()
                          if ref in current and current[ref].present and current[ref].row.projectile
                          and 0 <= frame.observed_at - stamp[0] <= self._REOBSERVE_MS
                          and current[ref].row.distance <= stamp[1] + self._DISTANCE_DELTA}
        incoming = tuple(current[ref].row for ref in self._incoming)
        danger_rows = tuple(s.row for s in current.values()
                            if s.present and (s.known is True or s.harm))
        danger_rows += tuple(row for row, hint in unidentified if hint is True)
        danger_rows = tuple(dict.fromkeys((*danger_rows, *incoming)))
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
        if incoming:
            pressures.append(1.)
        injury = meter_pressure("BodyHealth", health) or 0.
        # Positive dangerous capture warrants immediate attention, before damage.
        # Closing increases urgency; unknown/nonhostile movement alone never does.
        closing = any(s.present and (s.known is True or s.harm)
                      and s.closing == "APPROACHING" for s in current.values())
        pressure = round(min(.95, .58 + .37 * max(max(pressures), injury)
                             + (.06 if closing else 0)), 2) if pressures else None
        # Observed imminent risk uses the same range-relative proximity and
        # accumulated approach evidence, never a species or fixed world distance.
        # A far known danger remains an ordinary competing concern.
        imminent = bool(incoming) or any(
            s.present and (s.known is True or s.harm)
            and (s.anchor <= horizon / 4 or s.closing == "APPROACHING" and s.anchor <= horizon / 2
                 or ref == damage_source)
            for ref, s in current.items()
        ) or any(hint is True and row.distance <= horizon / 4 for row, hint in unidentified)
        uncertain_closing = any(s.present and s.known is None and not s.harm and
                                s.closing == "APPROACHING" for s in current.values())
        signature = (self._state_signature(), condition, health, status, imminent,
                     tuple((r.entity_id, r.kind, h) for r, h in unidentified), tuple(self._incoming))
        changed = signature != self._signature
        if changed:
            self.revision += 1
        self._signature = signature
        self._danger_status, self._danger_subjects, self._pressure = status, danger_rows, pressure
        self._imminent = imminent
        return AppraisalUpdate(status, danger_rows, pressure, changed, uncertain_closing, False, imminent)

    def incoming_only(self):
        """Incoming inanimate danger supports retreat, not combat desire."""
        return bool(self._incoming) and bool(self._danger_subjects) and all(
            subject_ref(row) in self._incoming and row.projectile
            for row in self._danger_subjects
        )

    def current_response(self):
        """Read already accepted current assessment, without replaying observation."""
        return AppraisalUpdate(self._danger_status, self._danger_subjects,
                               self._pressure, False, False, False, self._imminent)

    def approaching_dangers(self, frame, *, fresh=False):
        """Current, positively known danger closing in the existing near crisis band.

        These are accepted relative observations, not a prediction of a strike.
        Motion evidence also prevents Self's own approach to a stationary target
        from by itself triggering an automatic evasive reaction.
        """
        if (frame is None or frame.sequence != self._sample_sequence
                or frame.subject_scope is None or frame.subject_scope != self._scope
                or (frame.self_id, frame.session_id) != self._session
                or frame.subject_origin is None or not frame.nearby_subjects_range):
            return ()
        return tuple(s.row for s in self._subjects.values()
                     if s.present and (s.known is True or s.harm)
                     and s.row.distance <= frame.nearby_subjects_range / 4
                     and s.closing == "APPROACHING" and s.motion in {"SIMILAR", "HIGHER"}
                     and not self.reflex_counter_ready(subject_ref(s.row))
                     and (not fresh or s.closing_time == frame.observed_at))

    def approach_rearmed(self, frame):
        """End an acute approach episode only on a positively observed retreat/clear.

        An incomplete sample, momentary absence or stale motion is not a reset.
        Reuse the existing wider crisis approach band for distance hysteresis.
        """
        if (frame is None or frame.sequence != self._sample_sequence
                or frame.subject_scope is None or frame.subject_scope != self._scope
                or (frame.self_id, frame.session_id) != self._session
                or not frame.nearby_subjects_complete or not frame.nearby_subjects_range):
            return False
        if self._danger_status == 0:
            return True
        return bool(self._danger_subjects) and all(
            (s := self._subjects.get(subject_ref(row))) is not None and s.present
            and s.closing == "RECEDING" and row.distance > frame.nearby_subjects_range / 2
            for row in self._danger_subjects)

    def attempt_context(self, target):
        ref = _target_ref(target)
        s = self._subjects.get(ref)
        if s is None or not s.present:
            return None
        return self._session, self._scope, self._body_token, ref, (s.row.kind, s.condition), s.route

    def judgement_context(self, target):
        s = self._subjects.get(_target_ref(target))
        if s is None or not s.present or s.judgement_condition is None:
            return None
        return s.judgement_condition

    @staticmethod
    def _health_band(health):
        if health is None:
            return "UNKNOWN"
        maximum = LIMITS["BodyHealth"]
        return "CRITICAL" if health <= maximum / 5 else "LOW" if health <= maximum / 2 else "HIGH"

    def combat_signature(self, target):
        """Only coarse changes; not a physical authority or an action policy."""
        s = self._subjects.get(_target_ref(target))
        if s is None or not s.present:
            return None
        return (*s.combat, self._health_band(self._health), s.motion)

    def reflex_counter_ready(self, target):
        """Corroborated local favorable exchange; not a claim of superior power.

        Historical/weak single-hit experience can inform L1, but cannot by
        itself make an immediate hit. This predicate is epistemic only:
        Reflex independently binds the actual damage source, and Body checks
        current range/health/control before dispatch.
        """
        s = self._subjects.get(_target_ref(target))
        if (s is None or not s.present or self.combat_context(target) is None
                or self._observed_clock is None or self._health_band(self._health) != "HIGH"
                or s.combat[0] != "FAVORABLE" or s.combat[1] == 0
                or s.harm_amount is not None):
            return False
        # Reuse the same evidence weight/freshness threshold as the reported
        # appraisal. Two distinct correlated local samples are corroboration,
        # not grounds to raise the existing weak favorable confidence cap.
        recent = tuple(sign for _, at, sign in s.combat_samples
                       if combat_weight(sign, self._observed_clock - at) >= .15)
        return recent.count(1) >= 2 and -1 not in recent

    @staticmethod
    def combat_deteriorated(previous, current):
        if previous is None or current is None:
            return False
        prior, prior_confidence, before_health, _ = previous
        now, confidence, health, _ = current
        health_order = {"HIGH": 2, "LOW": 1, "CRITICAL": 0}
        # Displacement alone while voluntarily stationary is not proof
        # of changed comparative capacity; keep it as L1 context only.
        return ((now == "UNFAVORABLE" and confidence > 0 and prior != now)
                or (now == prior == "UNFAVORABLE" and confidence >= prior_confidence + 2)
                or (now == "UNFAVORABLE" and confidence > 0 and health in health_order
                    and before_health in health_order and health_order[health] < health_order[before_health]))

    def combat_context(self, target):
        s = self._subjects.get(_target_ref(target))
        if (s is None or not s.present or self._scope is None or self._health is None
                or s.judgement_condition is None or not complete_condition(s.judgement_condition)):
            return None
        return (self._session, self._scope, self._body_token, subject_ref(s.row), s.row.kind,
                s.judgement_condition, self._health, self._damage_revision, self._sample_sequence)

    @staticmethod
    def _note_combat(s, seq, at, sign):
        if s.combat_samples and seq <= s.combat_samples[-1][0]:
            return False
        s.combat_samples = (*s.combat_samples[-31:], (seq, at, sign))
        return True

    def _refresh_combat(self, s, at):
        positive = sum(combat_weight(sign, at - then) for _, then, sign in s.combat_samples if sign > 0)
        negative = sum(combat_weight(sign, at - then) for _, then, sign in s.combat_samples if sign < 0)
        local_weight = positive + negative
        historical_weight = 0.
        if (self._combat_history is not None and self._scope is not None and (s.harm or s.known is True)
                and s.judgement_condition is not None and complete_condition(s.judgement_condition)):
            # Once a locally observed sample is durable, never count it twice.
            since = s.combat_samples[0][1] if s.combat_samples else None
            old_pos, old_neg = self._combat_history(subject_ref(s.row), s.row.kind,
                                                     s.judgement_condition, at, since)
            positive += old_pos
            negative += old_neg
            historical_weight = old_pos + old_neg
        s.combat = combat_band(positive, negative)
        # Keep the epistemic origin visible. A positive classification of
        # danger today plus historical comparative evidence is not a current exchange.
        s.combat_basis = None if not s.combat[1] else (
            "MIXED_CURRENT_PAST_EXCHANGE_NOT_MAX_POWER" if local_weight > 0 and historical_weight > 0 else
            "PAST_COMPARABLE_EXCHANGE_CURRENT_UNVERIFIED" if historical_weight > 0 else
            "OBSERVED_EXCHANGE_NOT_MAX_POWER")

    def note_combat_hit(self, target, *, context, before_frame, settled, issued_sequence, observed_sequence):
        """A correlated hit without own observed loss is weak exchange evidence.

        The Action proof remains with Execution. Here both accepted frame
        endpoints and the absence of any intervening damage must agree.
        A passive target, missing equipment, missing target, or changed body
        cannot turn a successful hit receipt into relative-power knowledge.
        """
        if context is None or before_frame is None or settled is None:
            return None
        current = self.combat_context(target)
        s = self._subjects.get(_target_ref(target))
        if (current is None or current[:-1] != context[:-1] or s is None or not (s.harm or s.known is True)
                or settled.sequence != observed_sequence or self._sample_sequence < observed_sequence
                or not (context[-1] <= issued_sequence <= before_frame.sequence < settled.sequence)
                or before_frame.observed_at > settled.observed_at):
            return None
        for frame in (before_frame, settled):
            facts = {r.type: r.value for r in frame.percepts if r.subject == "self"}
            if ((frame.self_id, frame.session_id) != context[0] or frame.subject_scope != context[1]
                    or frame.body_change is not None or facts.get("BodyHealth") != context[6]
                    or condition_key(frame, facts) != context[5]
                    or not any(subject_ref(row) == context[3] and row.kind == context[4]
                               for row in frame.nearby_subjects or ())):
                return None
        if (s.combat_samples and issued_sequence < s.combat_samples[-1][0]
                or not self._note_combat(s, observed_sequence, settled.observed_at, 1)):
            return None
        old = (s.combat, s.combat_basis)
        self._refresh_combat(s, self._observed_clock)
        if old != (s.combat, s.combat_basis):
            if self._signature is not None:
                self._signature = (self._state_signature(), *self._signature[1:])
            self.revision += 1
        return dict(operation="COMBAT", subject=context[3], kind=context[4],
                    condition=context[5], observed_at=settled.observed_at,
                    observed_sequence=observed_sequence, issued_sequence=issued_sequence,
                    before_hp=context[6], after_hp=context[6], basis="OBSERVED_HIT_NO_NET_LOSS")

    def preference(self, target):
        s = self._subjects.get(_target_ref(target))
        if s is None or not s.present:
            return 1.0
        direction, band = s.historical_difficulty
        return 1.0 + (.02 * band if direction == "EASIER" else -.02 * band if direction == "HARDER" else 0.0)

    def _local_weight(self, subject):
        if subject.attempt_at is None or self._observed_clock is None:
            return subject.attempts
        return decayed_weight(subject.attempts, self._observed_clock - subject.attempt_at,
                              half_life_ms=OBSERVED_HALF_LIFE_MS)

    @staticmethod
    def _difficulty(weight):
        return "APPROACH_DIFFICULT" if weight >= 1.5 else "APPROACH_FAILED" if weight >= .5 else "UNKNOWN"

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
            subject.attempts, subject.attempt_at = 0, None
            subject.difficulty = "UNKNOWN"
        elif (reason in {"ROUTE_UNCONFIRMED", "ROUTE_UNKNOWN", "ROUTE_BLOCKED",
                          "NO_ROUTE", "NO_PROGRESS", "BLOCKED", "DESTINATION_BLOCKED",
                          "NO_OBSERVED_PROGRESS", "DESTINATION_NO_PROGRESS"} and outcome != "UNKNOWN"):
            subject.attempts = min(2, self._local_weight(subject) + 1)
            subject.attempt_at = self._observed_clock
            new = self._difficulty(subject.attempts)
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
            direction, confidence = s.historical_difficulty
            if confidence:
                row["past_approach"] = {"direction": direction, "confidence": confidence,
                                        "basis": "PAST_CONDITIONS_CURRENT_UNVERIFIED"}
            if s.harm_amount is not None and s.harm_condition == self._condition:
                row["observed_net_hp_loss"] = s.harm_amount
            if s.harm or s.known is True:
                # Harm to the Self is contextual risk, not comparable combat
                # output or proof of the other's maximum strength.
                row["power"] = "UNKNOWN"
                row["combat"], row["combat_confidence"] = s.combat
                if s.combat[1]:
                    row["combat_basis"] = s.combat_basis
                if self._health is not None:
                    row["current_hp"] = self._health
            if s.condition is not None and s.condition[0] is not None:
                row["self_in_water"] = bool(s.condition[0])
            rows.append(row)
        # Current rows follow adapter order and never infer a missing identity.
        return tuple(rows)
