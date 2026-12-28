"""Fixed DIRECT reflexes. No queued trigger, priority, or cognition."""

import asyncio
import logging
from uuid import uuid4

from .decision import BRACE, Skill, attack_skill, hostile_target
from .observations import LIMITS, WATER_ESCAPE_STATUS
from .plugins import Ref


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
    def __init__(self, action, continuity, stop, *, on_terminal=None, counter_min_health=None):
        if counter_min_health is not None and (
            type(counter_min_health) is not int or not 1 <= counter_min_health <= LIMITS["BodyHealth"]
        ):
            raise ValueError("counter-attack requires an explicit normal-health floor")
        self._stop = stop
        self._counter_min_health = counter_min_health
        self.action = action
        self.continuity = continuity
        self._on_terminal = on_terminal
        self._runs = {}
        self._water_attempt = None

    @property
    def running(self):
        # Console reports presence, not a count or the owner of a body operation.
        return next((task for task in self._runs.values() if not task.done()), None)

    def observe(self, observation):
        state = observation.state
        if (
            state.subject == "self" and state.value == 1
            and "BRACE" in self.action.capability.operations
        ):
            self._offer("BRACE", BRACE)

    def observe_water(self, frame):
        cap,p = self.action.capability,self.action.capability.perception
        if ("SWIM" not in cap.operations or not p.body_available or frame is not p.body_frame):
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

    def _offer(self, pattern, skill, minimum_health=None, **stimulus):
        key = (pattern, skill.target)
        existing = self._runs.get(key)
        if self._stop.is_set() or (existing is not None and not existing.done()):
            return
        p = self.action.capability.perception
        ref = Ref(p.self_id, p.session_id, str(uuid4()), str(uuid4()))
        task = asyncio.create_task(
            self._run(pattern, skill, ref, p.body_epoch, minimum_health, stimulus)
        )
        self._runs[key] = task

        def forget(done):
            if self._runs.get(key) is done:
                del self._runs[key]

        task.add_done_callback(forget)

    async def _run(self, pattern, skill, ref, epoch, minimum_health, stimulus):
        cap = self.action.capability
        p = cap.perception
        if (
            self._stop.is_set() or not p.body_available or p.body_epoch != epoch
            or (ref.self_id, ref.session_id) != (p.self_id, p.session_id)
            or skill.operation not in cap.operations
            or (minimum_health is not None and _normal_health(p, minimum_health) is None)
        ):
            return
        detail = dict(
            run_id=ref.run_id,
            request_id=ref.request_id,
            skill_id=skill.skill_id,
            version=skill.version,
            target=skill.target,
            goal_id={"BRACE":"reflex:threat","WATER_ESCAPE":"reflex:breathing"}.get(pattern,"reflex:counter_attack"),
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
            result = await self.action.run(skill, ref)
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
