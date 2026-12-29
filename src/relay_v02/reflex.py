"""Fixed DIRECT reflexes; no queued trigger or deliberation."""

import asyncio
import logging
from uuid import uuid4

from .decision import BRACE, Skill, adjacent_target, attack_skill, hostile_target
from .observations import LIMITS, WATER_ESCAPE_STATUS
from .perception import attack_available
from .plugins import Ref
from .walk import retreat_gain


def _normal_health(perception, minimum):
    health = perception.get("BodyHealth")
    if (
        health.frame is not None
        and perception.body_since <= health.frame.sequence == perception.body_sequence
        and health.state.value is not None and health.state.value >= minimum
    ):
        return health
    return None


class Reflex:
    def __init__(self, action, continuity, stop, *, on_terminal=None, counter_min_health=None,
                 can_respond=None, on_response_terminal=None):
        if counter_min_health is not None and (
            type(counter_min_health) is not int or not 1 <= counter_min_health <= LIMITS["BodyHealth"]
        ):
            raise ValueError("counter-attack requires an explicit normal-health floor")
        self._stop = stop
        self._counter_min_health = counter_min_health
        self.action = action
        self.continuity = continuity
        self._on_terminal = on_terminal
        self._can_respond = can_respond
        self._on_response_terminal = on_response_terminal
        self._runs = {}
        self._water_attempt = None
        self._damage_seen = None

    @property
    def running(self):
        # Console reports presence, not a count or the owner of a body operation.
        return next((task for task in self._runs.values() if not task.done()), None)

    def blocks(self, operation):
        # Reserve just the ordinary physical admission while a response owns
        # or is about to own its single step. Neither cognition nor chat is a
        # competing body write.
        return (operation in self.action.capability.operations
                and operation not in {"THINK", "CHAT"}
                and any(pattern in ("EVADE", "COUNTER_RESPONSE") and not task.done()
                        for (pattern, _), task in self._runs.items()))

    def observe(self, observation):
        state = observation.state
        if (
            state.subject == "self" and state.value == 1
            and "BRACE" in self.action.capability.operations and not self.blocks("BRACE")
        ):
            self._offer("BRACE", BRACE)

    def observe_water(self, frame):
        cap,p = self.action.capability,self.action.capability.perception
        if ("SWIM" not in cap.operations or not p.body_available or frame is not p.body_frame
                or self.blocks("SWIM")):
            return
        values = {s.type:s.value for s in frame.percepts if s.subject=="self"}
        in_water, submerged, oxygen, mode = (values.get(k) for k in
            ("BodyInWater","BodySubmerged","BodyOxygen","WaterEscape"))
        # Do not spend or renew an attempt while the previous same reflex
        # owns physical execution. Its eventual authority release is not a
        # fresh escape qualification by itself.
        if any(pattern == "WATER_ESCAPE" and not task.done()
               for (pattern, _), task in self._runs.items()):
            return
        if in_water == 0:
            self._water_attempt = None
            return
        if in_water != 1:
            return
        # A positive surface grant may identify only a safe local segment.
        # The Body determines how far to advance; L0 still requests breathing,
        # never treats changed position alone as confirmation that air is reached.
        target = ("surface" if submerged == 1 and oxygen is not None and oxygen <= 10 and mode == 1
                  else "shore" if submerged == 0 and mode == 2 else None)
        if target is None:
            # A known disqualification followed by a positive new grant may
            # re-open the same position. Missing observations alone do not.
            status = values.get("WaterEscapeStatus")
            if (status in (WATER_ESCAPE_STATUS["STANCE"], WATER_ESCAPE_STATUS["UNQUALIFIED"],
                           WATER_ESCAPE_STATUS["OBSTRUCTED"], WATER_ESCAPE_STATUS["BOUNDED"])
                    or submerged == 0 and self._water_attempt is not None
                    and self._water_attempt[3] == "surface"
                    or oxygen is not None and oxygen > 10 and mode == 1):
                self._water_attempt = None
            return
        key = (p.self_id, p.session_id, p.body_epoch, target,
               values.get("PositionX"), values.get("PositionY"), values.get("PositionZ"))
        available = getattr(self.action.world, "confirmed_available", None)
        if not callable(available):
            return
        if not available("SWIM", p.self_id, p.session_id):
            self._water_attempt = None
            return
        if key == self._water_attempt:
            return
        self._water_attempt = key
        self._offer("WATER_ESCAPE",Skill("MOVE","SWIM","WaterEscape",target))

    def observe_damage(self, frame):
        """Consume an accepted occurrence once, never a cached or replayed stimulus."""
        minimum_health = self._counter_min_health
        if minimum_health is None or frame.damage is None:
            return
        cap = self.action.capability
        p = cap.perception
        if (
            not p.body_available or "ATTACK" not in cap.operations
            or (frame.self_id, frame.session_id, frame.sequence) != (p.self_id, p.session_id, p.sequence)
        ):
            return
        source = frame.damage.observed_source
        if source is None or source != hostile_target(p):
            return

        # Use the accepted body meter available at the stimulus, never a
        # damage amount or a claim that health was measured after this hit.
        health = _normal_health(p, minimum_health)
        if health is None or health.frame.sequence >= frame.sequence:
            return
        self._offer(
            "COUNTER_ATTACK", attack_skill(source), minimum_health,
            stimulus_sequence=frame.sequence,
            observed_health=health.state.value,
            health_sequence=health.frame.sequence,
        )

    def observe_damage_response(self, frame):
        """Only one DIRECT response to an accepted, source-bound occurrence.

        Prefer a corroborated favorable counter if still admissible; otherwise
        one short, positively qualified land step. No speculative opponent,
        persistent flight policy, retry, or second response to the same hit.
        """
        cap, p = self.action.capability, self.action.capability.perception
        body = p.body_frame
        occurrence = frame.self_id, frame.session_id, frame.sequence
        if (frame.damage is None or occurrence != (p.self_id, p.session_id, p.sequence)
                or occurrence == self._damage_seen):
            return
        self._damage_seen = occurrence
        if (self._stop.is_set() or self.running is not None or not p.body_available
                or body is None or body.subject_scope is None or body.subject_origin is None
                or body.sequence >= frame.sequence or body.observed_at > frame.observed_at):
            return
        source = frame.damage.source_entity_id, frame.damage.source_seen_since
        if None in source:
            return
        scope, epoch = body.subject_scope, p.body_epoch

        def current_source():
            current = p.body_frame
            if (self._stop.is_set() or not p.body_available or p.body_epoch != epoch
                    or (p.self_id, p.session_id) != (frame.self_id, frame.session_id)
                    or current is None or current.subject_scope != scope or not cap.threat_active()
                    or any(state.subject == "self" and state.value == 1
                           and state.type in ("BodyInWater", "BodySubmerged")
                           for state in current.percepts)):
                # A land response never displaces the existing SWIM reflex.
                return None
            return next((r for r in current.nearby_subjects or ()
                         if (r.entity_id, r.born_seq) == source), None)

        if current_source() is None:
            return
        available = getattr(self.action.world, "confirmed_available", None)

        def may_operate(operation, hook):
            return (operation in cap.operations and callable(available)
                    and callable(self._can_respond) and self._can_respond(operation)
                    and available(operation, p.self_id, p.session_id) is True
                    and callable(getattr(self.action.world, hook, None)))

        stimulus = dict(stimulus_sequence=frame.sequence, source_entity_id=source[0],
                        source_seen_since=source[1], observation_sequence=body.sequence)
        attack_target = frame.damage.observed_source
        health = p.get("BodyHealth")

        def counter_current():
            # If a new readback loses HP, do not conceal that adverse turn
            # behind older positive exchange evidence, even when the amount
            # cannot yet be independently attributed to this source.
            now = p.get("BodyHealth")
            return (current_source() is not None and attack_available(p, attack_target)
                    and health.frame is body and health.state.value is not None
                    and now.frame is p.body_frame and now.state.value is not None
                    and now.state.value >= health.state.value
                    and cap.exploration.appraisal.reflex_counter_ready(attack_target))

        if (may_operate("ATTACK", "operate_counterattack") and counter_current()):
            self._offer("COUNTER_RESPONSE", attack_skill(attack_target, mob=True),
                        guard=counter_current, **stimulus)
            return  # An aborted counter is not permission to issue a second response.

        walk = body.walk
        target = adjacent_target(p)
        if (walk is None or walk.route_only or walk.direction_xz is None or not walk.retreat_clearance
                or walk.origin_xz != (body.subject_origin[0], body.subject_origin[2])
                or target is None or not may_operate("MOVE", "operate_retreat")):
            return
        direction = walk.direction_xz

        def evade_current():
            row = current_source()
            if row is None:
                return False
            x, _, z = row.relative_position
            # No horizontal bearing exactly overhead/underfoot. Don't step
            # towards the attacker or the nearest current observed danger.
            if ((x, z) == (0, 0) or retreat_gain((x, z), direction) is None
                    or cap._retreat_gain(direction) is None):
                return False
            # The private probe may hide the public menu. The physical owner
            # still validates the exact selected step before and at START.
            current = p.body_frame
            return (current.walk is None or current.walk.direction_xz == direction)

        if evade_current():
            self._offer("EVADE", Skill("MOVE", "MOVE", "StepOpen", target),
                        guard=evade_current, observed_direction=direction, **stimulus)

    def _offer(self, pattern, skill, minimum_health=None, *, guard=None, **stimulus):
        key = (pattern, skill.target)
        existing = self._runs.get(key)
        if self._stop.is_set() or (existing is not None and not existing.done()):
            return
        p = self.action.capability.perception
        ref = Ref(p.self_id, p.session_id, str(uuid4()), str(uuid4()))
        task = asyncio.create_task(
            self._run(pattern, skill, ref, p.body_epoch, minimum_health, stimulus, guard)
        )
        self._runs[key] = task

        def forget(done):
            if self._runs.get(key) is done:
                del self._runs[key]
            if pattern in ("EVADE", "COUNTER_RESPONSE") and self._on_response_terminal is not None:
                self._on_response_terminal(ref, epoch)

        epoch = p.body_epoch
        task.add_done_callback(forget)

    async def _run(self, pattern, skill, ref, epoch, minimum_health, stimulus, guard):
        cap = self.action.capability
        p = cap.perception
        if (
            self._stop.is_set() or not p.body_available or p.body_epoch != epoch
            or (ref.self_id, ref.session_id) != (p.self_id, p.session_id)
            or skill.operation not in cap.operations
            or (minimum_health is not None and _normal_health(p, minimum_health) is None)
            or (guard is not None and not guard())
        ):
            return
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
                counter_min_health=minimum_health,
            )
        self.continuity.record(ref.session_id, "RUN_STARTED", "Reflex", detail.copy())
        outcome, reason = "UNKNOWN", "ACTION_ERROR"
        try:
            if self._stop.is_set():  # A synchronous RUN_STARTED listener may request shutdown.
                outcome, reason = None, "CANCELLED"
                return
            # Shared Action revalidates ATTACK's exact live target/readiness;
            # any native contention, admission or WAL remains WorldBody-owned.
            result = await self.action.run(skill, ref, **(
                {"counter_current": guard} if pattern == "COUNTER_RESPONSE" else
                {"inspection_current": guard, "retreat": True} if guard is not None else {}))
            outcome, reason = result.outcome, result.reason
            if result.evidence is not None:
                detail["native_evidence"] = result.evidence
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
