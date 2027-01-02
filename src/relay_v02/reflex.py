"""Fixed DIRECT reflexes; no queued trigger or deliberation."""

import asyncio
import logging
import math
from dataclasses import replace
from time import monotonic
from uuid import uuid4

from . import dev_trace as trace
from .area_exploration import _local_evidence, local_material_changed
from .body_facts import adjacent_target
from .capability import BRACE, DEFENSE_BRACE, Skill, attack_skill
from .experience_confidence import OBSERVED_HALF_LIFE_MS, decayed_weight
from .observations import WATER_ESCAPE_STATUS
from .perception import attack_available
from .plugins import Ref, activity_owner
from .recent import remember_recent
from .survival import REFLEX_OXYGEN_LIMIT
from .walk import retreat_gain


class Reflex:
    def __init__(self, action, continuity, stop, *, on_terminal=None,
                 can_respond=None, on_response_terminal=None, preempt_response=None,
                 approach_handled=None, escape_serves_response=None, response_block_reason=None,
                 breathing_active=None):
        self._stop = stop
        self.action = action
        self.continuity = continuity
        self._on_terminal = on_terminal
        self._can_respond = can_respond
        self._preempt_response = preempt_response
        self._on_response_terminal = on_response_terminal
        self._runs = {}
        self._water_attempt = None
        self._water_attempt_at = -1
        self._water_requalify = False
        self._damage_seen = None
        self._approach_scope = None
        self._approach_spent = False
        self._approach_handled = approach_handled
        self._escape_serves_response = escape_serves_response
        self._response_block_reason = response_block_reason
        self._breathing_active = breathing_active
        self._evade_denials = {}

    @property
    def running(self):
        # Console reports presence, not a count or the owner of a body operation.
        return next((task for task in self._runs.values() if not task.done()), None)

    def _priority_pattern(self, pattern):
        return (pattern in ("EVADE", "COUNTER")
                or pattern == "BRACE" and callable(getattr(activity_owner(self.action.world), "operate_brace", None))
                or pattern == "WATER_ESCAPE" and callable(getattr(activity_owner(self.action.world), "operate_reflex_swim", None)))

    def blocks(self, operation):
        # Reserve just the ordinary physical admission while a response owns
        # or is about to own its single step. Neither cognition nor chat is a
        # competing body write.
        return (operation in self.action.capability.operations
                and operation not in {"THINK", "CHAT"}
                and any(self._priority_pattern(pattern) and not task.done()
                        for (pattern, _), task in self._runs.items()))

    def block_reason(self, operation):
        return "REFLEX_PRIORITY_RESERVED" if self.blocks(operation) else None

    def observe(self, observation):
        state = observation.state
        if (
            state.subject == "self" and state.value == 1
            and not callable(getattr(activity_owner(self.action.world), "operate_brace", None))
            and "BRACE" in self.action.capability.operations and not self.blocks("BRACE")
        ):
            self._offer("BRACE", BRACE)

    def observe_water(self, frame):
        cap, p = self.action.capability, self.action.capability.perception
        if ("SWIM" not in cap.operations or not p.body_available or frame is not p.body_frame
                or self.blocks("SWIM") or self._stop.is_set()):
            return
        direct = callable(getattr(activity_owner(self.action.world), "operate_reflex_swim", None))
        values = {s.type:s.value for s in frame.percepts if s.subject=="self"}
        in_water, submerged, oxygen, mode = (values.get(k) for k in
                ("BodyInWater", "BodySubmerged", "BodyOxygen", "WaterEscape"))
        if any(pattern == "WATER_ESCAPE" and not task.done()
               for (pattern, _), task in self._runs.items()):
            return
        if in_water == 0:
            self._water_attempt = None
            return
        if in_water != 1:
            return
        # Breathing urgency is a stimulus, not an ordinary route qualification.
        # A native direct-capable Body owns the physical ascent/release checks.
        target = ("surface" if submerged == 1 and oxygen is not None and oxygen <= REFLEX_OXYGEN_LIMIT
                  and (direct or mode == 1)
                  else "shore" if submerged == 0 and mode == 2 else None)
        if target is None:
            status = values.get("WaterEscapeStatus")
            if (status in (WATER_ESCAPE_STATUS["STANCE"], WATER_ESCAPE_STATUS["UNQUALIFIED"],
                           WATER_ESCAPE_STATUS["OBSTRUCTED"], WATER_ESCAPE_STATUS["BOUNDED"])
                    or submerged == 0 and self._water_attempt is not None
                    and self._water_attempt[3] == "surface"
                    or oxygen is not None and oxygen > REFLEX_OXYGEN_LIMIT and mode == 1):
                self._water_attempt = None
            return
        # An already running, bounded ordinary ascent is the same response,
        # not a reason to cancel it and substitute a shorter pulse.
        if target == "surface" and self._breathing_active is not None and self._breathing_active():
            return
        key = (p.self_id, p.session_id, p.body_epoch, target,
               values.get("PositionX"), values.get("PositionY"), values.get("PositionZ"))
        if not direct:
            # Preserve the declared legacy exact-route Body contract.
            available = getattr(activity_owner(self.action.world), "confirmed_available", None)
            if not callable(available):
                return
            if not available("SWIM", p.self_id, p.session_id):
                self._water_attempt = None
                return
            if key == self._water_attempt:
                return
        else:
            if getattr(activity_owner(self.action.world), "physical_authority_held", False) is True:
                return
            # Getting onto an already qualified shore is not a breathing
            # emergency. Do not interrupt an ordinary writer merely for it.
            if target == "shore":
                available = getattr(activity_owner(self.action.world), "confirmed_available", None)
                if not callable(available) or not available("SWIM", p.self_id, p.session_id):
                    self._water_attempt = None
                    return
            scope_key = frame.subject_scope
            previous = self._water_attempt
            if previous is not None and previous[:-1] == key:
                if scope_key is None:
                    scope_key = previous[-1]
                elif previous[-1] is None:
                    # Newly available scope is not proof of a relocation.
                    self._water_attempt = (*key, scope_key)
            key += (scope_key,)
            # A genuinely new observation or new location can re-open a
            # response. Repeated low oxygen at one pose is bounded in time,
            # rather than suppressed forever or dispatched every frame.
            if key == self._water_attempt:
                positive = mode == 1 and self._water_requalify
                if not positive and (target != "surface" or frame.observed_at - self._water_attempt_at < 1000):
                    if mode != 1 and values.get("WaterEscapeStatus") in (
                            WATER_ESCAPE_STATUS["STANCE"], WATER_ESCAPE_STATUS["UNQUALIFIED"],
                            WATER_ESCAPE_STATUS["OBSTRUCTED"], WATER_ESCAPE_STATUS["BOUNDED"]):
                        self._water_requalify = True
                    return
            self._water_requalify = False
            self._water_attempt_at = frame.observed_at
        self._water_attempt = key
        skill = Skill("MOVE", "SWIM", "WaterEscape", target)
        if not direct:
            self._offer("WATER_ESCAPE", skill)
            return
        epoch, identity = p.body_epoch, (p.self_id, p.session_id)
        scope = frame.subject_scope

        def water_current():
            nonlocal scope
            current = p.body_frame
            if (not p.body_available or current is None or p.body_epoch != epoch
                    or (p.self_id, p.session_id) != identity or self._stop.is_set()
                    or scope is not None and current.subject_scope not in (None, scope)):
                return False
            if scope is None:
                scope = current.subject_scope
            now = {s.type:s.value for s in current.percepts if s.subject == "self"}
            return now.get("BodyInWater") == 1 and (
                target == "surface" and now.get("BodySubmerged") == 1
                and now.get("BodyOxygen") is not None and now["BodyOxygen"] <= REFLEX_OXYGEN_LIMIT
                or target == "shore" and now.get("BodySubmerged") == 0
                and now.get("WaterEscape") == 2)

        self._offer("WATER_ESCAPE", skill, guard=water_current, stimulus_sequence=frame.sequence,
                    observation_sequence=frame.sequence,
                    stimulus_kind="LOW_OXYGEN" if target == "surface" else "SHORE_AVAILABLE")

    @staticmethod
    def _evade_premise(frame, epoch, direction):
        if frame is None or frame.subject_scope is None or frame.subject_origin is None:
            return None
        # Changes of sub-cell pose, coarse intended bearing or body motion
        # mode are new premises. Unrelated entities and new frame numbers are
        # not geometry changes. This is a preference, not a route grant.
        cell = tuple(math.floor(x) for x in frame.subject_origin)
        heading = tuple(round(v * 1000) for v in direction)
        posture = tuple((s.type, s.value) for s in frame.percepts if s.subject == "self"
                        and s.type in {"Stationary", "BodyInWater", "BodySubmerged", "WaterGrounded"})
        key = (frame.self_id, frame.session_id, epoch, frame.subject_scope,
               tuple(round(x * 8) for x in frame.subject_origin),
               tuple(round(v * 8) for v in direction), posture)
        evidence = _local_evidence(frame, cell, heading, "forward", frame.subject_scope, span=2)
        return key, evidence

    def _evade_redundant(self, frame, epoch, direction):
        premise = self._evade_premise(frame, epoch, direction)
        if premise is None:
            return False
        key, evidence = premise
        previous = self._evade_denials.get(key)
        return bool(previous is not None and not local_material_changed(previous[1], evidence)
                    and frame.observed_at >= previous[0]
                    and decayed_weight(1., frame.observed_at - previous[0],
                                       half_life_ms=OBSERVED_HALF_LIFE_MS / 8) > .5)

    def observe_damage_response(self, frame):
        """Only one DIRECT response to an accepted, source-bound occurrence.

        A current corroborated approach can precede a swing; a relevant
        observed swing and then actual damage remain independent events.
        A directional land intention is not a physical grant. Prefer the
        existing independently corroborated counter on actual damage only.
        No speculative target, persistent flight policy, or duplicate response.
        """
        cap, p = self.action.capability, self.action.capability.perception
        body = p.body_frame
        occurrence = frame.self_id, frame.session_id, frame.sequence
        event = frame.attack_cue or frame.damage
        cue = frame.attack_cue is not None
        signal = getattr(event, "signal", "SWING") if cue else None
        approach = False
        native_directional = callable(getattr(activity_owner(self.action.world), "operate_reflex_retreat", None))

        def breathing_priority(current):
            values = {s.type: s.value for s in current.percepts if s.subject == "self"}
            wet = any(values.get(k) == 1 for k in ("BodyInWater", "BodySubmerged"))
            if not wet:
                return False
            if not native_directional:
                return True
            oxygen = values.get("BodyOxygen")
            # A positively observed surface is available to ordinary
            # directional evasion. Unknown submergence plus low/unknown
            # oxygen must not displace the existing breathing priority.
            return (values.get("BodySubmerged") != 0 and
                    (oxygen is None or oxygen <= REFLEX_OXYGEN_LIMIT))

        if event is None:
            # Anticipatory response requires a Body that accepts a direction
            # intention independently from its ordinary positive primary.
            # Legacy exact-step adapters retain their existing cue/damage reflex.
            if (frame is not body or not p.body_available or body.subject_scope is None
                    or not callable(getattr(activity_owner(self.action.world), "operate_reflex_retreat", None))
                    or not cap.threat_active() and not cap.danger_clear()):
                return
            appraisal = cap.exploration.appraisal
            episode = (p.self_id, p.session_id, p.body_epoch, body.subject_scope)
            if episode != self._approach_scope or appraisal.approach_rearmed(body):
                self._approach_scope, self._approach_spent = episode, False
            if (self._approach_spent or self.running is not None or self._stop.is_set()
                    or breathing_priority(body)):
                return
            row = min(appraisal.approaching_dangers(body, fresh=True),
                      key=lambda r: (r.distance, r.entity_id), default=None)
            if row is None:
                return
            source = row.entity_id, row.born_seq
            if callable(self._approach_handled) and self._approach_handled(source):
                return
            # Once per independently observed danger episode, not every frame.
            self._approach_spent = True
            approach = True
            stimulus_kind = "APPROACHING_DANGER"
        else:
            if (occurrence != (p.self_id, p.session_id, p.sequence)
                    or occurrence == self._damage_seen):
                return
            self._damage_seen = occurrence
            source = event.source_entity_id, event.source_seen_since
            stimulus_kind = ("ANIMATION_CUE" if signal == "SWING" else signal) if cue else "DAMAGE"

        def disposition(reason):
            # First relevant gate for a genuine occurrence; not a claim about
            # damage amount, attack intention, or physical effect.
            trace.emit("reflex.stimulus", sequence=frame.sequence,
                       stimulus=stimulus_kind, reason=reason)

        if (self._stop.is_set() or self.running is not None or not p.body_available
                or body is None or body.subject_scope is None or body.subject_origin is None
                or (not approach and body.sequence >= frame.sequence)
                or body.observed_at > frame.observed_at):
            disposition("REFLEX_ACTIVE" if self.running is not None else "BODY_NOT_CURRENT")
            return
        if None in source:
            disposition("SOURCE_UNBOUND")
            return
        scope, epoch = body.subject_scope, p.body_epoch

        def current_source():
            current = p.body_frame
            if (self._stop.is_set() or not p.body_available or p.body_epoch != epoch
                    or (p.self_id, p.session_id) != (frame.self_id, frame.session_id)
                    or current is None or current.subject_scope != scope or not cap.threat_active()
                    or breathing_priority(current)):
                # A land response never displaces the existing SWIM reflex.
                return None
            row = next((r for r in current.nearby_subjects or ()
                        if (r.entity_id, r.born_seq) == source), None)
            # Recheck the cue's own source after a delayed owner handoff and
            # the Body's actual read, not merely any still-present danger.
            if approach and (row is None or row not in cap.exploration.appraisal.approaching_dangers(current)):
                return None
            cue_range = (4.5 if signal == "SWING" else
                         (current.nearby_subjects_range or 0.) / 2)
            if cue and (row is None or row.distance > cue_range or not any(
                    (r.entity_id, r.born_seq) == source
                    for r in cap.exploration.danger_subjects)):
                return None
            if cue and current.observed_at - frame.observed_at > 1000:
                # A transient cue is bounded by the same observed-time
                # freshness as its Body source pair. Never replay a past cue.
                return None
            if signal == "INCOMING_MOTION" and any(
                assessment.get("closing") == "RECEDING"
                for assessment in cap.exploration.appraisal.view(f"{source[0]}:{source[1]}")
            ):
                return None
            return row

        observed = current_source()
        if observed is None:
            disposition("SOURCE_OR_DANGER_NOT_CURRENT")
            return
        # Swing alone cannot identify a victim. Require a current observed
        # nearby danger and the observed horizontal facing inference. An
        # unrelated or ambiguous swing is not an attack on this Self.
        if cue and event.toward_self is not True:
            disposition("SWING_NOT_CORROBORATED" if signal == "SWING" else "INCOMING_NOT_CORROBORATED")
            return
        if (not cue and not approach and callable(self._escape_serves_response)
                and self._escape_serves_response(source)):
            disposition("CURRENT_ESCAPE_GAINS_DISTANCE")
            return
        available = getattr(activity_owner(self.action.world), "confirmed_available", None)

        def may_operate(operation, hook):
            return (operation in cap.operations and callable(available)
                    and callable(self._can_respond) and self._can_respond(operation)
                    and available(operation, p.self_id, p.session_id) is True
                    and callable(getattr(activity_owner(self.action.world), hook, None)))

        stimulus = dict(stimulus_sequence=frame.sequence, source_entity_id=source[0],
                        source_seen_since=source[1], observation_sequence=body.sequence,
                        stimulus_kind=stimulus_kind)
        # A single current defense intention takes priority over movement for
        # an observed incoming cue. The Body must corroborate current
        # equipment/use/release, not invent a block of damage.
        if cue and "BRACE" in cap.operations and body.defense_available is True and callable(
                getattr(activity_owner(self.action.world), "operate_brace", None)):
            def brace_current():
                current = p.body_frame
                return (current_source() is not None and current is not None
                        and current.defense_available is True)

            if brace_current():
                disposition("BRACE_INTENTION")
                self._offer("BRACE", DEFENSE_BRACE, guard=brace_current, **stimulus)
                return  # No second response to the same occurrence, even after refusal.
        attack_target = event.observed_source if event is not None else None
        health = p.get("BodyHealth")
        counter_deadline = monotonic() + 1.0

        def counter_current():
            # If a new readback loses HP, do not conceal that adverse turn
            # behind older positive exchange evidence, even when the amount
            # cannot yet be independently attributed to this source.
            now = p.get("BodyHealth")
            # Priority can now join an ongoing writer. Do not turn that
            # join into a replay of an old damage occurrence.
            return (monotonic() <= counter_deadline and current_source() is not None
                    and p.body_frame.observed_at - frame.observed_at <= 1000
                    and attack_available(p, attack_target)
                    and health.frame is body and health.state.value is not None
                    and now.frame is p.body_frame and now.state.value is not None
                    and now.state.value >= health.state.value
                    and cap.exploration.appraisal.reflex_counter_ready(attack_target))

        if (not cue and not approach and "ATTACK" in cap.operations
                and callable(getattr(activity_owner(self.action.world), "operate_counterattack", None))
                and counter_current()):
            disposition("COUNTER_INTENTION")
            self._offer("COUNTER", attack_skill(attack_target, mob=True),
                        guard=counter_current, **stimulus)
            return  # An aborted counter is not permission to issue a second response.

        walk = body.walk
        target = adjacent_target(p)
        if native_directional:
            if "MOVE" not in cap.operations:
                disposition("MOVE_UNSUPPORTED")
                return
            x, _, z = observed.relative_position
            length = math.hypot(x, z)
            if length == 0:
                disposition("DANGER_DIRECTION_UNCONFIRMED")
                return
            # Directional intent is distinct from a physical walking grant.
            direction = (-x/length, -z/length)
            if self._evade_redundant(body, epoch, direction):
                disposition("UNCHANGED_INPUT_REFUSAL")
                return
            target = target or "step:intent"
        else:
            if (walk is None or walk.route_only or walk.direction_xz is None or not walk.retreat_clearance
                    or walk.origin_xz != (body.subject_origin[0], body.subject_origin[2])
                    or target is None or not may_operate("MOVE", "operate_retreat")):
                disposition("LEGACY_BODY_STEP_UNAVAILABLE")
                return
            direction = walk.direction_xz

        def evade_current(chosen_direction=None):
            row = current_source()
            if row is None:
                return False
            x, _, z = row.relative_position
            # No horizontal bearing exactly overhead/underfoot. Don't step
            # towards the attacker or the nearest current observed danger.
            selected_direction = direction if chosen_direction is None else chosen_direction
            if ((x, z) == (0, 0) or retreat_gain((x, z), selected_direction) is None
                    or cap._retreat_gain(selected_direction) is None):
                return False
            # The private probe may hide the public menu. The physical owner
            # still validates the exact selected step before and at START.
            current = p.body_frame
            return native_directional or current.walk is None or current.walk.direction_xz == selected_direction

        def current_step():
            # A newer positive Body grant can replace the invitation that
            # triggered this same one-shot response. Never refresh direction,
            # source or scope, and never borrow an adaptive frontier grant.
            current = p.body_frame
            if current is None or current_source() is None:
                return None, "SOURCE_OR_SCOPE_UNCONFIRMED"
            if not evade_current():
                return None, "DIRECTION_CHANGED"
            step, origin = current.walk, current.subject_origin
            if (step is None or origin is None or step.route_only
                    or not step.retreat_clearance or step.direction_xz != direction
                    or step.origin_xz != (origin[0], origin[2])):
                return None, "SHORT_STEP_UNCONFIRMED"
            if not may_operate("MOVE", "operate_retreat"):
                return None, "OWNER_UNAVAILABLE"
            target = adjacent_target(p)
            return target, None if target is not None else "GRANT_UNCONFIRMED"

        if evade_current():
            disposition("EVADE_INTENTION")
            self._offer("EVADE", Skill("MOVE", "MOVE", "StepOpen", target),
                        guard=evade_current, rebind=current_step,
                        observed_direction=direction, **stimulus)
        else:
            disposition("DANGER_DIRECTION_UNCONFIRMED")

    def _offer(self, pattern, skill, *, guard=None, rebind=None, **stimulus):
        key = (pattern, skill.target)
        existing = self._runs.get(key)
        if self._stop.is_set() or (existing is not None and not existing.done()):
            return
        p = self.action.capability.perception
        ref = Ref(p.self_id, p.session_id, str(uuid4()), str(uuid4()))
        task = asyncio.create_task(
            self._run(pattern, skill, ref, p.body_epoch, stimulus, guard, rebind)
        )
        self._runs[key] = task

        def forget(done):
            if self._runs.get(key) is done:
                del self._runs[key]
            if self._priority_pattern(pattern) and self._on_response_terminal is not None:
                self._on_response_terminal(ref, epoch)

        epoch = p.body_epoch
        task.add_done_callback(forget)

    async def _run(self, pattern, skill, ref, epoch, stimulus, guard, rebind=None):
        cap = self.action.capability
        p = cap.perception
        if (
            self._stop.is_set() or not p.body_available or p.body_epoch != epoch
            or (ref.self_id, ref.session_id) != (p.self_id, p.session_id)
            or skill.operation not in cap.operations
            or (guard is not None and rebind is None and not guard())
        ):
            if rebind is not None:
                trace.emit("reflex.move_denial", ref=ref, reason="RUN_SCOPE_UNAVAILABLE",
                           seq=p.body_sequence)
            return
        directional_retreat = (rebind is not None
                               and callable(getattr(activity_owner(self.action.world), "operate_reflex_retreat", None)))
        native_brace = pattern == "BRACE" and guard is not None
        native_swim = pattern == "WATER_ESCAPE" and guard is not None
        native_counter = pattern == "COUNTER" and guard is not None
        native_response = directional_retreat or native_brace or native_counter or native_swim and skill.target == "surface"
        if rebind is not None or native_response:
            operation = skill.operation
            denial_event = {
                "BRACE": "reflex.brace_denial", "SWIM": "reflex.swim_denial",
                "ATTACK": "reflex.counter_denial",
            }.get(operation, "reflex.move_denial")
            # The priority intent must join the old actual writer before
            # using the shared physical resource. True HOLD is never cleared.
            if (native_response and callable(self._preempt_response)
                    and callable(self._can_respond) and not self._can_respond(operation, ref)):
                if guard is not None and guard():
                    await self._preempt_response(operation, ref)
            if not callable(self._can_respond) or not self._can_respond(operation, ref):
                gate = self._response_block_reason(operation, ref) if callable(self._response_block_reason) else None
                trace.emit(denial_event, ref=ref, reason="OWNER_UNAVAILABLE", owner_gate=gate, seq=p.body_sequence)
                return
            if guard is not None and not guard():
                trace.emit(denial_event, ref=ref, reason="SOURCE_OR_DIRECTION_CHANGED", seq=p.body_sequence)
                return
            if rebind is not None and not directional_retreat:
                # Compatibility for bodies exposing only the old exact step
                # contract. A native directional owner binds its own current
                # grant once, on the ordinary correlated :before read.
                target, reason = rebind()
                if target is None:
                    trace.emit(denial_event, ref=ref, reason=reason, seq=p.body_sequence)
                    return
                if target != skill.target:
                    stimulus = dict(stimulus, offered_target=skill.target,
                                    rebound_sequence=p.body_sequence)
                    skill = replace(skill, target=target)
        detail = dict(
            run_id=ref.run_id,
            request_id=ref.request_id,
            skill_id=skill.skill_id,
            version=skill.version,
            target=skill.target,
            goal_id={"BRACE":"reflex:threat","WATER_ESCAPE":"reflex:breathing",
                     "EVADE":"reflex:evasion"}.get(pattern,"reflex:counter_attack"),
            identifier="REFLEX",
            before=cap.current(),
            before_sequence=p.sequence,
            **stimulus,
        )
        if stimulus:
            detail.update(
                pattern_id=pattern, operation=skill.operation, body_epoch=epoch,
            )
        self.continuity.record(ref.session_id, "RUN_STARTED", "Reflex", detail.copy())
        outcome, reason = "UNKNOWN", "ACTION_ERROR"
        try:
            if self._stop.is_set():  # A synchronous RUN_STARTED listener may request shutdown.
                outcome, reason = None, "CANCELLED"
                return
            # Shared Action revalidates ATTACK's exact live target/readiness;
            # any native contention, admission or WAL remains WorldBody-owned.
            refusal_premise = self._evade_premise(p.body_frame, epoch, stimulus["observed_direction"]) if directional_retreat else None
            result = await self.action.run(skill, ref, **(
                {"counter_current": guard} if pattern == "COUNTER" else
                {"brace_current": guard} if native_brace else
                {"swim_current": guard} if native_swim else
                {"inspection_current": guard, "retreat": True,
                 **({"retreat_direction": stimulus["observed_direction"]} if directional_retreat else {})}
                if guard is not None else {}))
            outcome, reason = result.outcome, result.reason
            if directional_retreat and refusal_premise is not None and p.body_epoch == epoch:
                key, evidence = refusal_premise
                # No-effect physical refusal only. Ownership, stale target,
                # unknown pose or cancellation never create an avoidance memory.
                if outcome is None and reason in {
                        "REFLEX_KNOWN_HAZARD", "REFLEX_OBSTRUCTED", "REFLEX_FALL_RISK", "REFLEX_MIXED_BLOCKED"}:
                    current = p.body_frame
                    updated = self._evade_premise(current, epoch, stimulus["observed_direction"])
                    if updated is not None and updated[0] == key and not local_material_changed(evidence, updated[1]):
                        remember_recent(self._evade_denials, key, (current.observed_at, evidence), 32)
                elif outcome == "SUCCESS":
                    self._evade_denials.pop(key, None)
            if directional_retreat and result.move_frames is not None:
                start, end = result.move_frames
                source = (stimulus.get("source_entity_id"), stimulus.get("source_seen_since"))
                pair = [next((r for r in f.nearby_subjects or ()
                              if (r.entity_id, r.born_seq) == source), None) for f in (start, end)]
                detail["source_distance_delta"] = (
                    pair[1].distance - pair[0].distance if all(r is not None for r in pair) else None)
            if result.evidence is not None:
                detail["native_evidence"] = result.evidence
                if directional_retreat and "bound_target" in result.evidence:
                    detail["offered_target"] = result.evidence["offered_target"]
                    detail["target"] = result.evidence["bound_target"]
                    detail["rebound_sequence"] = result.evidence["binding_sequence"]
        except asyncio.CancelledError:
            reason = "CANCELLED_AFTER_DISPATCH"
        except Exception:
            logging.exception("Reflex action failed")
        finally:
            self.continuity.record(
                ref.session_id,
                "RUN_ENDED",
                "Reflex",
                dict(
                    detail,
                    outcome=outcome,
                    reason=reason,
                    after=cap.current(),
                    after_sequence=p.sequence,
                ),
            )
            if self._on_terminal is not None:
                self._on_terminal(ref, epoch)

    def cancel_running(self):
        for task in tuple(self._runs.values()):
            if not task.done() and not task.cancelling():
                task.cancel()

    async def close(self):
        running = tuple(self._runs.values())
        self.cancel_running()
        if running:
            # Reader shutdown can interrupt a death join. Only cancel_running()
            # may cancel the task; never interrupt its ongoing native cleanup twice.
            await asyncio.shield(asyncio.gather(*running, return_exceptions=True))
