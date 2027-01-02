"""A3 local run lifecycle. DECISION and PICK serialize; actions do not."""

import asyncio
import math
import sqlite3
from collections import deque
from contextlib import nullcontext
from dataclasses import asdict, dataclass, field, replace
from uuid import uuid4

from . import dev_trace as trace
from .action_learning import (
    ACTION_OPERATIONS,
    ActionExperiment,
    ActionProbe,
    ActionWitness,
    OutcomeWitness,
    action_count,
    observed_outcome,
)
from .agro import AGRO_OPERATIONS, CROPS, agro_choice, agro_targets, agro_views
from .chat import Speech, SpeechBinding, accepted_dialogue_input
from .creation import CREATE_OPERATIONS, creation_targets, placement_product
from .decision import (
    COMBAT_GOAL,
    CURIOSITY_GOAL,
    EXPERIMENT_GOAL,
    GATHER_OPERATIONS,
    INTRINSIC_QUESTION_GOALS,
    RESUME_GOAL,
    RETREAT_MOTIVE,
    THINK_PRE_DISPATCH_TIMEOUT,
    THINK_REBUILD_DEADLINE,
    RunningQuestion,
    Schema,
    active_target,
    adjacent_target,
    aggregate_candidates,
    approach_opening,
    effect_context,
    hostile_target,
    rest_site_ready,
    subject_move_witness,
    terrain_effect_offer,
    walk_destination,
    walk_grant,
)
from .equipment import EQUIPMENT_OPERATIONS, equipment_targets
from .failure_review import FailureEvidence, ObservedEffect
from .imagine import IMAGINE_MAX_HYPOTHESES
from .look import LOOK_REASON, look_targets
from .memory import attributed_scope
from .menu import MENU_OPERATIONS
from .move_evaluation import matched_move_frames, move_evaluation
from .observations import LIMITS
from .observed_effects import measured_effect, measured_menu
from .perception import Frame, attack_available, gather_available, surface_water
from .plugins import (
    AttackPreflightRefusal,
    ChatPlaybackPolicy,
    ChatReceipt,
    DestinationMoveReceipt,
    FrontierMoveReceipt,
    MoveRouteRefusal,
    ObservedReceipt,
    PresentationReceipt,
    Receipt,
    Ref,
    ReflexMoveReceipt,
    TrackedMoveReceipt,
)
from .release import drop_targets
from .sleep import SleepDreamScope, sleep_target
from .state import nonempty
from .survival import RECOVERY_GOAL
from .think import CHAT_EPISTEMIC, ImagineInput
from .walk import (
    MOVE_DESTINATION_LIMIT_SECONDS,
    MOVE_DESTINATION_MAX_SEGMENTS,
    MOVE_DESTINATION_RESULTS,
    MOVE_STOP_CAUSES,
    ROUTE_START_REFUSALS,
    ApproachArrival,
    ItemCollection,
    ReflexInput,
    frontier_arrived,
    frontier_progress,
    frontier_view,
    frontier_views,
    valid_destination_target,
    valid_frontier_target,
    valid_route_key,
)


@dataclass(frozen=True)
class Result:
    ref: Ref
    outcome: str | None
    reason: str
    issued_sequence: int = -1
    evidence: dict | None = None
    settled_frame: Frame | None = field(default=None, compare=False, repr=False)
    # Only Action sets this after correlating a typed Body terminal with the
    # independently ingested observation. A later cancellation cannot undo it.
    terminal_observed: bool = field(default=False, compare=False, repr=False)
    action_witness: ActionWitness | None = field(default=None, compare=False, repr=False)
    ordinary_verifications: tuple[tuple[ActionExperiment, ActionWitness | OutcomeWitness | None], ...] = field(
        default=(), compare=False, repr=False)
    ordinary_outcome: tuple[ActionProbe, OutcomeWitness] | None = field(
        default=None, compare=False, repr=False)
    # Exact correlated preflight snapshot for an observed hit, not
    # an estimate from a later, unrelated Body frame.
    attack_before: Frame | None = field(default=None, compare=False, repr=False)
    state_effect: ObservedEffect | None = field(default=None, compare=False, repr=False)
    move_frames: tuple[Frame, Frame] | None = field(default=None, compare=False, repr=False)
    collection: ItemCollection | None = field(default=None, compare=False, repr=False)
    move_diagnostic: dict | None = field(default=None, compare=False, repr=False)


class Action:
    def __init__(self, world, capability):
        self.world = world
        self.capability = capability

    async def resolve_move_intent(self, candidate, ref, *, current):
        """Read-only Body requalification. Never dispatch a synthetic target."""
        cap, p = self.capability, self.capability.perception
        resolve = getattr(self.world, "resolve_move_intent", None)
        if not callable(resolve) or not current():
            return Result(ref, None, "MOVE_INTENT_STALE")
        before = p.body_sequence
        reply = await resolve(candidate.skill.target, ref)
        if isinstance(reply, Receipt):
            if reply.ref != ref or reply.sequence is not None:
                return Result(ref, None, "MOVE_INTENT_UNCONFIRMED")
            if reply.reason == "HOLD":
                return Result(ref, "UNKNOWN", "HOLD")
            if reply.reason.startswith("MOVE_INTENT_") or reply.reason in {
                "BUSY", "STOPPING_BEFORE_START",
            }:
                return Result(ref, None, reply.reason, before)
            return Result(ref, None, "MOVE_INTENT_UNCONFIRMED")
        if not isinstance(reply, str) or not current():
            return Result(ref, None, "MOVE_INTENT_STALE")
        frame = p.body_frame
        source = walk_grant(p)
        view = frontier_view(frame.walk, source, reply) if frame is not None and source is not None else None
        if (p.body_sequence <= before or view is None or view.direction_xz is None
                or not p.operation_ready("MOVE")
                or math.dist(view.direction_xz, candidate.move_intent.direction_xz) > 1e-3):
            return Result(ref, None, "MOVE_INTENT_UNCONFIRMED")
        if candidate.retreat_scope is not None:
            # Rebind the original selected escape scope/heading, never a
            # newly ranked nearest subject or a newly proposed direction.
            rows = tuple(row for c in cap.retreat_candidates(selected=candidate)
                         if (row := cap.qualify_candidate(c)) is not None)
        else:
            rows = tuple(cap.candidates(goal_limit=None, all_motives=True))
        actual = next((row for row in rows if row.goal_id == candidate.goal_id
                       and row.frontier is not None and row.skill.target == reply
                       and row.action_motive == candidate.action_motive
                       and row.retreat_scope == candidate.retreat_scope), None)
        if actual is None:
            return Result(ref, None, "MOVE_INTENT_STALE")
        return (replace(actual, retreat_heading=candidate.retreat_heading)
                if candidate.retreat_scope is not None else actual)

    async def communicate(self, binding, text, ref, *, expression=None, on_dispatch=lambda: None,
                          talk_parent=None, ordinal=None):
        p = self.capability.perception
        route = binding.speech.route
        if (
            binding.session_id != p.session_id
            or ref.session_id != p.session_id
            or ref.self_id != p.self_id
            or route is None
        ):
            return Result(ref, None, "STALE_CHAT_BINDING")
        send = getattr(self.world, "send_talk_segment" if talk_parent is not None else "send_chat", None)
        if (binding.talk is not None) != (talk_parent is not None):
            return Result(ref, None, "STALE_CHAT_BINDING")
        if "CHAT" not in self.capability.operations or send is None:
            return Result(ref, None, "CHAT_UNAVAILABLE")
        playback = getattr(self.world, "chat_playback", None)
        if playback is not None and type(playback) is not ChatPlaybackPolicy:
            return Result(ref, None, "CHAT_UNAVAILABLE")
        if expression is not None and (type(expression) is not str
                                       or expression not in getattr(self.world, "chat_expressions", ())):
            return Result(ref, "FAILED", "CHAT_EXPRESSION_UNAVAILABLE")
        # Ordinary text dispatch keeps its existing deadline; a presentation
        # Body instead owns the bounded playback terminal.
        on_dispatch()
        try:
            async with asyncio.timeout(playback.timeout_seconds if playback is not None else 2):
                kwargs = {"expression": expression} if expression is not None else {}
                if talk_parent is not None:
                    kwargs.update(parent=talk_parent, ordinal=ordinal)
                receipt = await send(binding, text, ref, **kwargs)
        except OSError:
            return Result(ref, "UNKNOWN", "CHAT_UNCONFIRMED")
        if not isinstance(receipt, ChatReceipt) or receipt.ref != ref or receipt.binding != binding:
            return Result(ref, "UNKNOWN", "CHAT_UNMATCHED")
        if playback is not None and type(receipt) is PresentationReceipt:
            return Result(ref, "SUCCESS" if receipt.playback_confirmed else "UNKNOWN",
                          "CHAT_PLAYED" if receipt.playback_confirmed else "CHAT_PRESENTATION_REPORTED",
                          evidence={"speech_segments": receipt.completed_segments,
                                    "rendered": receipt.rendered,
                                    "playback_confirmed": receipt.playback_confirmed,
                                    **({"expression_reported": receipt.expression_reported,
                                        "requested_expression": expression}
                                       if expression is not None else {})})
        if receipt.status == "SENT":
            return (Result(ref, "SUCCESS", "CHAT_SENT") if playback is None
                    else Result(ref, "UNKNOWN", "CHAT_UNCONFIRMED"))
        if receipt.status == "REJECTED":
            return Result(ref, "FAILED", "CHAT_REJECTED")
        return Result(ref, "UNKNOWN", "CHAT_UNCONFIRMED")

    async def run(self, skill, ref, *, inspection_current=None, retreat=False, experiment=None,
                  counter_current=None, retreat_direction=None, brace_current=None, swim_current=None):
        # Learning observes the already-selected ordinary action. It never
        # changes whether to execute, the Skill, target, or Body recheck.
        cap = self.capability
        plans = ()
        memory = getattr(cap, "memory", None)
        pending = getattr(memory, "pending_action_experiments", None)
        current_probes = getattr(cap, "action_probes", None)
        if (experiment is None and retreat_direction is None and skill.operation in ACTION_OPERATIONS
                and callable(pending) and callable(current_probes)):
            try:
                if getattr(memory, "has_pending_action_experiments", True):
                    plans = tuple(dict.fromkeys(
                        plan for probe in current_probes()
                        if (probe.operation, probe.target) == (skill.operation, skill.target)
                        for plan in pending(probe)
                    ))
            except sqlite3.Error:
                trace.emit("memory.ordinary_verification_unavailable", ref=ref)
        # A measured local terminal also belongs to ordinary EXPERIENCE,
        # even without a prior prediction. Capture the exact offered probe
        # before execution; no extra retrieval or change of chosen Skill.
        local_probe = None
        local_offers = getattr(cap, "_outcome_probe_candidates", None)
        if (experiment is None and retreat_direction is None and skill.operation in {"DIG", "PLACE", "MOVE"}
                and callable(local_offers)):
            local_probe = next((probe for probe, _ in local_offers()
                                if (probe.operation, probe.target) == (skill.operation, skill.target)), None)
        result = await self._run(skill, ref, inspection_current=inspection_current, retreat=retreat,
                                 experiment=experiment, ordinary_plans=plans, counter_current=counter_current,
                                 retreat_direction=retreat_direction, brace_current=brace_current, swim_current=swim_current)
        if skill.operation == "MOVE":
            result = replace(result, move_diagnostic=move_evaluation(result))
            if trace.active():
                trace.emit("world.reflex_evaluation" if retreat_direction is not None else "world.move_evaluation",
                           ref=ref, target=skill.target, **result.move_diagnostic)
        if local_probe is not None:
            witness = observed_outcome(local_probe, result, ref, cap.motive_scope())
            if witness is not None:
                result = replace(result, ordinary_outcome=(local_probe, witness))
        if not plans or result.ref != ref or result.issued_sequence < 0 or result.outcome is None:
            return result
        scope = cap.motive_scope()
        witnesses = dict(result.ordinary_verifications)
        for plan in plans:
            if plan.probe.scope != scope or plan.input_sequence > result.issued_sequence:
                continue
            probe = plan.probe
            if probe.predicate == "ACTION_OBSERVED_OUTCOME":
                witnesses[plan] = observed_outcome(probe, result, ref, scope)
            elif plan not in witnesses:
                # Unknown or unavailable independent count: do not consume an
                # unresolved question or infer an effect from invocation/ACK.
                witnesses[plan] = None
        return replace(result, ordinary_verifications=tuple(witnesses.items()))

    async def _run(self, skill, ref, *, inspection_current=None, retreat=False, experiment=None,
                   ordinary_plans=(), counter_current=None, retreat_direction=None, brace_current=None, swim_current=None):
        p = self.capability.perception
        directional_retreat = None
        reflex_scope = p.body_frame.subject_scope if p.body_frame is not None else None
        swim_scope = reflex_scope
        if retreat_direction is not None:
            directional_retreat = getattr(self.world, "operate_reflex_retreat", None)
            if (skill.operation != "MOVE" or skill.meter != "StepOpen" or skill.profile != "DIRECT"
                    or not retreat or experiment is not None or counter_current is not None or reflex_scope is None
                    or (ref.self_id, ref.session_id) != (p.self_id, p.session_id)
                    or not callable(directional_retreat) or not callable(inspection_current)
                    or not isinstance(retreat_direction, tuple) or len(retreat_direction) != 2
                    or not all(type(v) in (int, float) and math.isfinite(v) for v in retreat_direction)
                    or not math.isclose(math.hypot(*retreat_direction), 1., abs_tol=1e-8)
                    or not inspection_current()):
                return Result(ref, None, "STALE_BINDING")
        counterattack = None
        if counter_current is not None:
            counterattack = getattr(self.world, "operate_counterattack", None)
            if (skill.operation != "ATTACK" or skill.meter != "Mob" or skill.profile != "DIRECT"
                    or inspection_current is not None or retreat or experiment is not None
                    or not callable(counterattack) or not callable(counter_current)
                    or not counter_current()):
                return Result(ref, None, "STALE_COUNTER_BINDING")
        brace = None
        if brace_current is not None:
            brace = getattr(self.world, "operate_brace", None)
            if (skill.operation != "BRACE" or skill.meter != "DefenseAvailable"
                    or skill.target != "self" or skill.profile != "DIRECT"
                    or inspection_current is not None or retreat or experiment is not None
                    or counter_current is not None or retreat_direction is not None
                    or (ref.self_id, ref.session_id) != (p.self_id, p.session_id)
                    or not callable(brace) or not callable(brace_current) or not brace_current()):
                return Result(ref, None, "STALE_DEFENSE_BINDING")
        elif skill.operation == "BRACE" and skill.meter == "DefenseAvailable":
            return Result(ref, None, "STALE_DEFENSE_BINDING")
        swim = None
        if swim_current is not None:
            swim = getattr(self.world, "operate_reflex_swim", None)
            if (skill.operation != "SWIM" or skill.meter != "WaterEscape"
                    or skill.target not in ("surface", "shore") or skill.profile != "DIRECT"
                    or inspection_current is not None or retreat or experiment is not None
                    or counter_current is not None or brace_current is not None or retreat_direction is not None
                    or (ref.self_id, ref.session_id) != (p.self_id, p.session_id)
                    or not callable(swim) or not callable(swim_current) or not swim_current()):
                return Result(ref, None, "STALE_SWIM_BINDING")
        scoped_swim = skill.operation == "SWIM" and (
            swim is not None or getattr(self.world, "bounded_native_operations", False) is True
        )
        if experiment is not None:
            probe = experiment.probe
            if probe.predicate == "ACTION_OBSERVED_OUTCOME":
                current = self.capability.current_outcome_probe(probe)
                target = (current.skill.target if getattr(current, "skill", None) is not None
                          else getattr(current, "target", None))
                valid = probe.operation == skill.operation and target == skill.target
            else:
                valid = (probe.operation == skill.operation and probe.target == skill.target
                         and probe in self.capability.action_probes())
            if not valid:
                return Result(ref, None, "STALE_EXPERIMENT")
        if (directional_retreat is None and swim is None and not p.operation_ready(skill.operation)
                or (directional_retreat is not None or swim is not None) and not p.body_available):
            return Result(ref, None, "STALE_BINDING")
        if skill.operation == "REST" and not rest_site_ready(
                p, getattr(self.capability, "danger_override", lambda: ...)()):
            return Result(ref, None, "STALE_BINDING")
        if skill.operation == "ATTACK" and (
            (ref.self_id, ref.session_id) != (p.self_id, p.session_id)
            or (not attack_available(p, skill.target) if skill.meter == "Mob"
                else skill.target != hostile_target(p))
        ):
            return Result(ref, None, "STALE_BINDING")
        if skill.operation in CREATE_OPERATIONS and (
            (ref.self_id, ref.session_id) != (p.self_id, p.session_id)
            or skill.target not in creation_targets(p, skill.operation)
        ):
            return Result(ref, None, "STALE_BINDING")
        equipment = skill.operation in EQUIPMENT_OPERATIONS
        if equipment and (
            skill.operation not in self.capability.operations
            or (ref.self_id, ref.session_id) != (p.self_id, p.session_id)
            or skill.target not in equipment_targets(p, skill.operation)
        ):
            return Result(ref, None, "STALE_BINDING")
        menu = skill.operation in MENU_OPERATIONS
        if menu and (
            skill.operation not in self.capability.operations
            or (ref.self_id, ref.session_id) != (p.self_id, p.session_id)
            or skill.target not in self.capability.menu_targets(skill.operation)
        ):
            return Result(ref, None, "STALE_BINDING")
        farming = skill.operation in AGRO_OPERATIONS
        if farming and (
            skill.operation not in self.capability.operations
            or (ref.self_id, ref.session_id) != (p.self_id, p.session_id)
            or skill.target not in agro_targets(p, skill.operation)
        ):
            return Result(ref, None, "STALE_BINDING")
        looking = skill.operation == "LOOK"
        if looking and (
            "LOOK" not in self.capability.operations
            or (ref.self_id, ref.session_id) != (p.self_id, p.session_id)
            or skill.target not in look_targets(p)
        ):
            return Result(ref, None, "STALE_BINDING")
        gathering = skill.operation in GATHER_OPERATIONS
        if gathering and (
            (ref.self_id, ref.session_id) != (p.self_id, p.session_id)
            or not gather_available(p.body_frame, skill.operation, skill.target)
        ):
            return Result(ref, None, "STALE_BINDING")
        if skill.operation == "DROP" and (
            (ref.self_id, ref.session_id) != (p.self_id, p.session_id)
            or skill.target not in drop_targets(p)
        ):
            return Result(ref, None, "STALE_BINDING")
        if skill.operation == "SLEEP" and (
            (ref.self_id, ref.session_id) != (p.self_id, p.session_id)
            or skill.target != sleep_target(p)
        ):
            return Result(ref, None, "STALE_BINDING")
        adjacent = skill.operation == "MOVE" and skill.meter == "StepOpen"
        frame = p.body_frame
        if (
            directional_retreat is None and skill.operation == "MOVE" and frame is not None
            and frame.walk is not None and frame.walk.route_only
            and (not adjacent
                 or (inspection_current is not None or retreat) and not (
                     retreat and self.capability.danger_override() == 1 and (
                         valid_frontier_target(skill.target) or
                         ((descent := walk_destination(p, skill.target)) is not None and
                          descent.kind == "descent" and descent.drop_height is not None)
                     ))
                 or not (valid_frontier_target(skill.target) or valid_destination_target(skill.target)))
        ):
            trace.emit("world.move_denial", ref=ref, phase="ACTION_BINDING", reason="ROUTE_ONLY_MISMATCH",
                       seq=p.body_sequence)
            return Result(ref, None, "STALE_BINDING")
        if directional_retreat is None and adjacent and valid_frontier_target(skill.target):
            source = walk_grant(p)
            selected = frontier_view(frame.walk, source, skill.target) if frame is not None else None
            if (
                (ref.self_id, ref.session_id) != (p.self_id, p.session_id)
                or getattr(self.world, "supports_frontier_move", False) is not True
                or source is None or frame is None or frame.walk is None
                or selected is None
                or (inspection_current is not None) != retreat
                or retreat and not inspection_current()
            ):
                trace.emit("world.move_denial", ref=ref, phase="ACTION_BINDING", reason="FRONTIER_BINDING",
                           seq=p.body_sequence)
                return Result(ref, None, "STALE_BINDING")
            return await self._walk_to(None, ref, frontier=skill.target, frontier_view=selected,
                                       retreat_current=inspection_current if retreat else None)
        if directional_retreat is None and adjacent and valid_destination_target(skill.target):
            dest = walk_destination(p, skill.target)
            risk_retreat = (retreat and inspection_current is not None and dest is not None
                            and dest.kind == "descent" and dest.drop_height is not None and inspection_current())
            if (
                (ref.self_id, ref.session_id) != (p.self_id, p.session_id)
                or dest is None or skill.target != dest.target
                or (inspection_current is not None or retreat) and not risk_retreat
            ):
                trace.emit("world.move_denial", ref=ref, phase="ACTION_BINDING", reason="DESTINATION_BINDING",
                           seq=p.body_sequence)
                return Result(ref, None, "STALE_BINDING")
            return await self._walk_to(dest, ref, retreat_current=inspection_current if risk_retreat else None)
        if directional_retreat is None and adjacent and (
            (ref.self_id, ref.session_id) != (p.self_id, p.session_id)
            or skill.target != adjacent_target(p)
        ):
            trace.emit("world.move_denial", ref=ref, phase="ACTION_BINDING", reason="ADJACENT_BINDING",
                       seq=p.body_sequence)
            return Result(ref, None, "STALE_BINDING")
        inspection = None
        if inspection_current is not None and directional_retreat is None:
            inspection = getattr(self.world, "operate_retreat" if retreat else "operate_inspection", None)
            if not adjacent or not callable(inspection) or not inspection_current():
                return Result(ref, None, "STALE_INSPECTION")
        fields = skill.evidence_fields()
        before = tuple(p.get(*key).state.value for key in fields)
        issued = p.sequence
        evidence = deque(maxlen=16)
        # Keep the one matched starting frame across a slow consume or rest;
        # later observations may rotate out of the ordinary evidence window.
        preflight = sleeping = reflex_before = None
        reflex_epoch = p.body_epoch
        menu_before = None
        menu_frames = deque(maxlen=16)
        inspection_frames = deque(maxlen=16)
        experiment_before = None
        experiment_frames = deque(maxlen=16)
        attack_before = None
        attack_frames = deque(maxlen=16)
        editing = skill.operation in {"DIG", "PLACE"}
        edit_scope = self.capability.motive_scope() if editing else None
        edit_before = None
        edit_frames = deque(maxlen=16)
        move_before = None
        move_ends = deque(maxlen=16)

        def collect(frame):
            nonlocal experiment_before, attack_before, edit_before, reflex_before, move_before, swim_scope
            if skill.operation == "MOVE" and (trace.active() or directional_retreat is not None) and frame.native_probe:
                if frame.native_probe == f"{ref.request_id}:before":
                    move_before = frame
                elif (frame.native_probe == f"{ref.request_id}:after"
                      or frame.native_probe.startswith(f"{ref.request_id}:after:")):
                    move_ends.append(frame)
            if (directional_retreat is not None and frame.percepts and frame.body_change is None
                    and frame.native_probe == f"{ref.request_id}:before"):
                reflex_before = frame
            if editing and frame.percepts and frame.body_change is None and frame.damage is None and frame.native_probe is not None:
                if frame.native_probe == f"{ref.request_id}:before":
                    edit_before = frame
                elif frame.native_probe.startswith(f"{ref.request_id}:after:") and frame.terrain_readback is not None:
                    edit_frames.append(frame)
            if (skill.operation == "ATTACK" and frame.percepts and frame.body_change is None
                    and frame.native_probe is not None):
                if frame.native_probe == f"{ref.request_id}:before":
                    attack_before = frame
                elif (frame.native_probe == f"{ref.request_id}:after"
                      or frame.native_probe.startswith(f"{ref.request_id}:after:")):
                    attack_frames.append(frame)
            if ((experiment is not None or ordinary_plans) and frame.percepts and frame.body_change is None
                    and frame.native_probe is not None):
                if frame.native_probe == f"{ref.request_id}:before":
                    experiment_before = frame
                elif (frame.native_probe == f"{ref.request_id}:after"
                      or frame.native_probe.startswith(f"{ref.request_id}:after:")):
                    experiment_frames.append(frame)
            if inspection is not None and not retreat:
                inspection_frames.append(frame)
            nonlocal preflight, sleeping, menu_before
            if menu and frame.body_change is None:
                if frame.native_probe == f"{ref.request_id}:before":
                    menu_before = frame
                menu_frames.append(frame)
            values = {(state.type, state.subject): state.value for state in frame.percepts}
            if menu and frame.percepts:
                item = (frame.sequence, (
                    values.get(("MenuOffer", skill.target)) == 1,
                    values.get(("MenuProof", f"{ref.request_id}:after|{skill.target}")) == 1,
                ))
            elif equipment and frame.equipment is not None:
                item = (frame.sequence, frame.equipment)
            elif farming and frame.agro is not None:
                choice = next((row for row in agro_views(frame.agro)
                               if row.readback is not None and row.readback.witness == f"{ref.request_id}:before"), None)
                if choice is None:
                    choice = agro_choice(frame.agro, skill.operation, skill.target)
                if choice is None:
                    return
                item = (frame.sequence, choice)
            elif looking and frame.percepts:
                item = (frame.sequence, frame.look_focus)
            elif gathering and frame.percepts:
                item = (frame.sequence, (
                    gather_available(frame, skill.operation, skill.target),
                    skill.target in frame.gather_proofs,
                ))
            elif brace is not None:
                # A valid release proof from a different request, body or
                # World is not this one. Exclude every uncorrelated sample.
                if (not frame.percepts or frame.body_change is not None
                        or frame.subject_scope != reflex_scope or reflex_scope is None
                        or p.body_epoch != reflex_epoch
                        or frame.native_probe not in (f"{ref.request_id}:before",
                                                      f"{ref.request_id}:effect_release:brace_item")):
                    return
                item = (frame.sequence, (frame.defense_available, frame.defense_used))
            elif scoped_swim:
                if (not frame.percepts or frame.body_change is not None
                        or p.body_epoch != reflex_epoch
                        or (swim_scope is not None and frame.subject_scope not in (None, swim_scope))
                        or frame.native_probe is None
                        or (frame.native_probe != f"{ref.request_id}:before"
                            and not frame.native_probe.startswith(f"{ref.request_id}:after:"))):
                    return
                if swim_scope is None:
                    swim_scope = frame.subject_scope
                item = (frame.sequence, tuple(values.get(key) for key in fields))
            elif skill.operation == "ATTACK" and skill.meter == "Mob" and frame.percepts:
                item = (frame.sequence, (any(target == skill.target for _, target in frame.attack_offers),))
            elif any(key in values for key in fields):
                item = (frame.sequence, tuple(values.get(key) for key in fields))
            else:
                return
            evidence.append(item)
            if frame.native_probe == f"{ref.request_id}:before":
                preflight = item
            if (
                skill.operation == "SLEEP" and sleeping is None and item[1][0] == 1
                and frame.native_probe is not None
                and frame.native_probe.startswith(f"{ref.request_id}:sleep:")
            ):
                sleeping = item

        unsubscribe = p.subscribe_frames(collect)
        attack_refused = False
        try:
            try:
                timeout = 12 if getattr(self.world, "bounded_native_operations", False) is True else 2
                async with asyncio.timeout(timeout):
                    trace.emit("world.request", ref=ref, operation=skill.operation,
                               target=skill.target, inspect=inspection is not None, sequence=issued,
                               **({"retreat_direction": retreat_direction} if directional_retreat is not None else {}))
                    if brace is not None:
                        receipt = await brace(skill.target, ref, brace_current)
                    elif swim is not None:
                        receipt = await swim(skill.target, ref, swim_current)
                    elif counterattack is not None:
                        receipt = await counterattack(skill.target, ref, counter_current)
                    elif directional_retreat is not None:
                        receipt = await directional_retreat(retreat_direction, ref, inspection_current)
                    elif inspection is not None:
                        receipt = await inspection(skill.target, ref, inspection_current)
                    else:
                        receipt = await self.world.operate(skill.operation, skill.target, ref)
                    trace.emit("world.receipt", ref=ref, operation=skill.operation,
                               target=skill.target, receipt=receipt)
                    if (
                        not isinstance(receipt, Receipt)
                        or receipt.ref != ref
                        or not nonempty(receipt.reason)
                        or (receipt.sequence is not None and type(receipt.sequence) is not int)
                        or (isinstance(receipt, (ObservedReceipt, ReflexMoveReceipt)) and receipt.sequence is None)
                        or (isinstance(receipt, AttackPreflightRefusal) and receipt.sequence is not None)
                    ):
                        return Result(ref, "UNKNOWN", "UNMATCHED_RESPONSE")
                    if receipt.sequence is None:
                        if isinstance(receipt, AttackPreflightRefusal) and skill.meter == "Mob":
                            if (receipt.reason != "STALE_TARGET" or skill.operation != "ATTACK"
                                    or receipt.target != skill.target
                                    or not receipt.native_session
                                    or receipt.native_session != getattr(self.world, "native_session", None)
                                    or type(receipt.observed_sequence) is not int
                                    or receipt.observed_sequence < 0):
                                return Result(ref, "UNKNOWN", "UNMATCHED_RESPONSE", issued)
                            # A proven unissued refusal is not an effect. Join
                            # only the exact already-read Body frame, under the
                            # existing Action deadline, not an arbitrary future one.
                            attack_refused = True
                            await p.wait_through(receipt.observed_sequence)
                            exact = next((values for seq, values in evidence
                                          if seq == receipt.observed_sequence), None)
                            if receipt.observed_sequence > issued and exact == (False,):
                                return Result(ref, None, receipt.reason, issued,
                                              {"attack_refused_sequence": receipt.observed_sequence})
                        # Retiring a proven-finished writer releases Body authority,
                        # not the uncertainty of its physical outcome.
                        outcome = "UNKNOWN" if receipt.reason in {"HOLD", "EFFECT_AUTHORITY_RELEASED"} else None
                        return Result(ref, outcome, receipt.reason, issued)
                    if receipt.sequence <= issued:
                        return Result(ref, "UNKNOWN", "STALE_OBSERVATION")
                    await p.wait_through(receipt.sequence)
            except TimeoutError:
                if attack_refused:
                    return Result(ref, None, "STALE_TARGET", issued)
                return Result(ref, "UNKNOWN", "NO_OBSERVATION")
            after = next((values for seq, values in evidence if seq == receipt.sequence), None)
            if isinstance(receipt, ReflexMoveReceipt):
                start = reflex_before
                end = next((f for f in move_ends if f.sequence == receipt.sequence), None)
                pair = matched_move_frames(start, end, issued, p, reflex_epoch,
                                           before_sequence=receipt.before_sequence)
                # A linked release can survive a missing pose. A known different
                # scope cannot; Body epoch and ref are still mandatory.
                if (pair is None and start is not None and end is not None
                        and end.subject_scope is None and p.body_epoch == reflex_epoch
                        and p.body_available and end.body_change is None
                        and (start.self_id, start.session_id) == (end.self_id, end.session_id)
                        == (p.self_id, p.session_id)
                        and issued < start.sequence == receipt.before_sequence < end.sequence <= p.body_sequence):
                    pair = start, end
                inp = receipt.reflex_input
                if (directional_retreat is None or pair is None
                        or receipt.reason != "REFLEX_INPUT_RELEASED"
                        or not receipt.native_session
                        or receipt.native_session != getattr(self.world, "native_session", None)
                        or type(inp) is not ReflexInput or not inp.valid()
                        or inp != start.reflex_input
                        or start.subject_scope != reflex_scope or p.body_frame is None
                        or p.body_frame.subject_scope not in (None, reflex_scope)
                        or end.native_probe != f"{ref.request_id}:after:0"
                        or start.observed_at > end.observed_at
                        or bool(end.speech) or end.damage is not None or end.attack_cue is not None or not end.percepts
                        or not all(type(n) is int for n in (
                            receipt.before_sequence, receipt.start_sequence, receipt.stop_sequence, receipt.sequence))
                        or not receipt.before_sequence < receipt.start_sequence < receipt.stop_sequence < receipt.sequence
                        or inp.dx * retreat_direction[0] + inp.dz * retreat_direction[1] < -1e-8):
                    return Result(ref, "UNKNOWN", "UNMATCHED_EVIDENCE")
                a, b = start.subject_origin, end.subject_origin
                delta = (b[0] - a[0], b[2] - a[2]) if a is not None and b is not None else None
                return Result(ref, "SUCCESS", receipt.reason, issued, dict(
                    native_session=receipt.native_session, before=receipt.before_sequence,
                    ack=receipt.start_sequence, stop=receipt.stop_sequence, after=receipt.sequence,
                    reflex_input={"source_seq": inp.source_seq, "control": inp.control,
                                  "dx": inp.dx, "dz": inp.dz},
                    displacement_blocks=math.dist(a, b) if delta is not None else None,
                    directional_progress=delta[0] * inp.dx + delta[1] * inp.dz if delta is not None else None),
                    settled_frame=end, terminal_observed=True, move_frames=pair)
            if isinstance(receipt, ObservedReceipt):
                if (brace is not None and (not p.body_available or p.body_epoch != reflex_epoch
                        or p.body_frame is None or p.body_frame.subject_scope != reflex_scope)
                        or scoped_swim and (not p.body_available or p.body_epoch != reflex_epoch
                        or p.body_frame is None or swim_scope is not None
                        and p.body_frame.subject_scope not in (None, swim_scope))):
                    return Result(ref, "UNKNOWN", "UNMATCHED_EVIDENCE")
                direction_binding = {}
                if directional_retreat is not None:
                    start = reflex_before
                    walk = start.walk if start is not None else None
                    origin = start.subject_origin if start is not None else None
                    # Only the exact correlated current :before observation
                    # may bind a different step token. Never credit an
                    # arbitrary token reported by the Body or an old source.
                    source = next((r.value for r in start.percepts if r.type == "StepTarget"
                                   and r.subject == "self"), None) if start is not None else None
                    if (start is None or start.sequence != receipt.before_sequence
                            or p.body_epoch != reflex_epoch or not p.body_available
                            or start.subject_scope != reflex_scope or p.body_frame is None
                            or p.body_frame.subject_scope != reflex_scope
                            or walk is None or walk.route_only or not walk.retreat_clearance
                            or walk.direction_xz != retreat_direction or origin is None
                            or walk.origin_xz != (origin[0], origin[2])
                            or type(source) is not int or receipt.target != f"step:{source}"):
                        return Result(ref, "UNKNOWN", "UNMATCHED_EVIDENCE")
                    direction_binding = dict(offered_target=skill.target, bound_target=receipt.target,
                                             binding_sequence=start.sequence)
                    skill = replace(skill, target=receipt.target)
                matched = (
                    preflight[1]
                    if preflight and preflight[0] == receipt.before_sequence
                    else None
                )
                observed = (
                    sleeping[1] if sleeping and sleeping[0] == receipt.observed_effect_sequence
                    else None
                )
                if after is not None and not receipt.corroborated(skill, matched, after, observed):
                    return Result(ref, "UNKNOWN", "CONTRADICTORY_EVIDENCE")
                if (
                    after is None
                    or not receipt.matches(skill, issued)
                    or receipt.native_session != getattr(self.world, "native_session", None)
                    or (receipt.operation == "MOVE" and receipt.outcome == "SUCCESS"
                        and (receipt.reason, after[0]) not in (
                            ("OBSERVED_ARRIVAL", 1), ("OBSERVED_PROGRESS", 0)
                        ))
                ):
                    return Result(ref, "UNKNOWN", "UNMATCHED_EVIDENCE")
                def inventory_witness(probe):
                    if receipt.outcome != "SUCCESS" or probe.predicate != "ACTION_INVENTORY_DELTA":
                        return None
                    final = next((f for f in experiment_frames if f.sequence == receipt.sequence), None)
                    start = experiment_before
                    if (start is not None and final is not None and start.sequence == receipt.before_sequence
                            and self.capability.motive_scope() == probe.scope
                            and all((f.self_id, f.session_id) == probe.scope[:2]
                                    and self.capability._frame_scopes(f) == {probe.scope[3]}
                                    for f in (start, final))):
                        counts = tuple(action_count(f, probe.operation, probe.subject) for f in (start, final))
                        if (type(counts[0]) is int and counts[0] == probe.before
                                and type(counts[1]) is int and 0 <= counts[1] <= LIMITS["Inventory"]):
                            return ActionWitness(probe.scope, issued, start.sequence, final.sequence, *counts)
                    return None

                witness = inventory_witness(experiment.probe) if experiment is not None else None
                ordinary = tuple((plan, inventory_witness(plan.probe)) for plan in ordinary_plans
                                 if plan.probe.predicate == "ACTION_INVENTORY_DELTA")
                menu_measurement = None
                if (menu and receipt.outcome == "SUCCESS" and menu_before is not None
                        and menu_before.sequence == receipt.before_sequence
                        and (menu_after := next((f for f in menu_frames if f.sequence == receipt.sequence), None)) is not None
                        and (menu_before.self_id, menu_before.session_id) == (menu_after.self_id, menu_after.session_id)
                        and menu_after.native_probe is not None
                        and menu_after.native_probe.startswith(f"{ref.request_id}:after:")
                        and self.capability.motive_scope() is not None
                        and self.capability._frame_scopes(menu_before) == self.capability._frame_scopes(menu_after)
                            == {self.capability.motive_scope()[3]}):
                    menu_measurement = measured_menu(skill.operation, skill.target, menu_before, menu_after)
                attack_settled = None
                if (skill.operation == "ATTACK" and attack_before is not None
                        and attack_before.sequence == receipt.before_sequence):
                    attack_settled = next((f for f in attack_frames
                                           if f.sequence == receipt.sequence), None)
                state_effect = None
                if (editing and receipt.outcome == "SUCCESS" and edit_scope is not None
                        and self.capability.motive_scope() == edit_scope and edit_before is not None
                        and edit_before.sequence == receipt.before_sequence
                        and (edit_after := next((f for f in edit_frames if f.sequence == receipt.sequence), None)) is not None
                        and all((f.self_id, f.session_id) == edit_scope[:2]
                                and self.capability._frame_scopes(f) == {edit_scope[3]}
                                for f in (edit_before, edit_after))):
                    readback = edit_after.terrain_readback
                    cell = readback.key[2:]
                    transition = terrain_effect_offer(edit_before, skill.operation, skill.target, edit_scope[3], cell)
                    if (transition is not None and readback.key[:2] == edit_scope[3]
                            and transition[1] == readback.kind):
                        state_effect = ObservedEffect(edit_scope, cell, skill.operation, skill.target,
                            *transition, edit_before.sequence, edit_after.sequence, edit_after.observed_at,
                            effect_context(edit_before, cell))
                return Result(
                    ref, receipt.outcome, receipt.reason, issued,
                    dict(native_session=receipt.native_session, before=receipt.before_sequence,
                         ack=receipt.ack_sequence, stop=receipt.stop_sequence, after=receipt.sequence,
                         **direction_binding,
                         **({"sleeping": sleeping[0]} if observed is not None else {}),
                         **({"craft_quantities": [list(matched),list(after)]}
                            if skill.operation == "CRAFT" else {}),
                         **({"equipment_slots": list(after.slots), "equipment_before": list(matched.slots),
                             "equipment_proof": after.proof} if equipment else {}),
                         **({"menu_measurement": menu_measurement} if menu_measurement is not None else {}),
                         **({"hand_measurement": dict(
                             level=matched.level, epoch=matched.epoch, crop=matched.crop,
                             before=list((matched.seeds, matched.wheat)), after=list((after.seeds, after.wheat)),
                             transfer=asdict(matched.prepare), readback=asdict(after.readback.transfer),
                             witness=after.readback.witness, effect=after.readback.effect,
                         )} if skill.operation == "PREPARE_HAND" else {}),
                         **({"classification_quantities": [list(matched), list(after)]}
                            if skill.operation in {"EAT", "PLACE"} else {}),
                         **({"sow_classification": dict(
                             level=matched.level, epoch=matched.epoch, crop=matched.crop,
                             cell=list(matched.sow), before=[matched.seeds, matched.wheat],
                             after=[after.seeds, after.wheat], witness=after.readback.witness,
                             effect=after.readback.effect,
                         )} if skill.operation == "SOW" else {})),
                    settled_frame=(attack_settled if skill.operation == "ATTACK" else
                                   next((f for f in inspection_frames if f.sequence == receipt.sequence), None)),
                    terminal_observed=True, action_witness=witness, ordinary_verifications=ordinary,
                    attack_before=attack_before if attack_settled is not None else None,
                    state_effect=state_effect,
                    move_frames=matched_move_frames(move_before,
                        next((f for f in move_ends if f.sequence == receipt.sequence), None),
                        issued, p, reflex_epoch, before_sequence=receipt.before_sequence)
                        if skill.operation == "MOVE" else None,
                )
            if brace is not None:
                return Result(ref, "UNKNOWN", "NO_CORRELATED_DEFENSE")
            if skill.operation == "SWIM":
                return Result(ref, "UNKNOWN", "NO_CORRELATED_BREATHING")
            if menu:
                return Result(ref, "UNKNOWN", "NO_CORRELATED_MENU")
            if equipment:
                return Result(ref, "UNKNOWN", "NO_CORRELATED_EQUIPMENT")
            if farming:
                return Result(ref, "UNKNOWN", "NO_CORRELATED_AGRO")
            if looking:
                return Result(ref, "UNKNOWN", "NO_CORRELATED_LOOK")
            if gathering:
                return Result(ref, "UNKNOWN", "NO_CORRELATED_GATHER")
            if skill.operation == "DROP":
                return Result(ref, "UNKNOWN", "NO_CORRELATED_DROP")
            if adjacent:
                return Result(ref, "UNKNOWN", "NO_CORRELATED_STEP")
            if skill.operation == "SLEEP":
                return Result(ref, "UNKNOWN", "NO_CORRELATED_SLEEP")
            if skill.operation == "ATTACK":
                return Result(ref, "UNKNOWN", "NO_CORRELATED_HIT")
            if skill.operation in CREATE_OPERATIONS:
                return Result(ref, "UNKNOWN", "NO_CORRELATED_CREATION")
            if after is None or None in after or None in before:
                return Result(ref, "UNKNOWN", "MISSING_EVIDENCE")
            increased = after[0] > before[0]
            changed = {
                "EAT": lambda: increased and after[1] == before[1] - 1,
                "REST": lambda: increased and after[1] == 1,
                "BRACE": lambda: before[0] == 1 and after[0] == 0,
                "MOVE": lambda: before[0] == 0 and after[0] == 1,
            }[skill.operation]()
            return (
                Result(ref, "SUCCESS", "OBSERVED")
                if changed
                else Result(ref, "FAILED", "NO_EFFECT")
            )
        finally:
            unsubscribe()

    async def _walk_to(self, dest, ref, *, frontier=None, frontier_view=None, retreat_current=None):
        target = frontier if frontier is not None else dest.target
        tracking = frontier is None and dest.subject is not None
        p = self.capability.perception
        issued, epoch = p.sequence, p.body_epoch
        departure = p.body_frame
        move_before = None
        evidence = deque(maxlen=16)

        def observe(frame):
            nonlocal move_before
            if trace.active() and frame.native_probe == f"{ref.request_id}:part:0:before":
                move_before = frame
            if frame.percepts and frame.native_probe is not None:
                items = {m.type: m.value for m in frame.percepts if m.subject == "self"}
                cell = tuple(items.get("Position" + axis) for axis in "XYZ")
                evidence.append((frame.sequence, frame.native_probe, cell,
                                 frame.tracked_arrival, frame.frontier_arrival, frame))

        unsubscribe = p.subscribe_frames(observe)
        try:
            try:
                # WorldBody also checks its own admission deadline between segments.
                # This outer fence is only for a missing/late return, not permission to send.
                async with asyncio.timeout(MOVE_DESTINATION_LIMIT_SECONDS):
                    trace.emit("world.request", ref=ref, operation="MOVE", target=target,
                               sequence=issued, destination=dest)
                    if retreat_current is not None:
                        operate_retreat = getattr(self.world, "operate_retreat", None)
                        if not callable(operate_retreat) or not retreat_current():
                            return Result(ref, None, "STALE_BINDING", issued)
                        receipt = await operate_retreat(target, ref, retreat_current)
                    else:
                        receipt = await self.world.operate("MOVE", target, ref)
                    trace.emit("world.receipt", ref=ref, operation="MOVE", target=target,
                               receipt=receipt)
                    if isinstance(receipt, Receipt) and receipt.ref == ref and receipt.sequence is None:
                        reason = receipt.reason
                        if isinstance(receipt, MoveRouteRefusal) and reason in ROUTE_START_REFUSALS:
                            evidence = {"route_key": receipt.route_key} if valid_route_key(receipt.route_key) else None
                            return Result(ref, None, reason, issued, evidence)
                        if reason in ("HOLD", "STALE_TARGET", "BUSY", "STALE", "UNSUPPORTED",
                                      "STOPPING_BEFORE_START"):
                            return Result(ref, "UNKNOWN" if reason == "HOLD" else None, reason, issued)
                    if (
                        not isinstance(receipt, DestinationMoveReceipt) or receipt.ref != ref
                        or receipt.target != target or type(receipt.sequence) is not int
                        or receipt.sequence <= issued or type(receipt.segments) is not int
                        or not 1 <= receipt.segments <= MOVE_DESTINATION_MAX_SEGMENTS
                        or not receipt.native_session
                        or receipt.native_session != getattr(self.world, "native_session", None)
                        or (receipt.outcome, receipt.reason) not in MOVE_DESTINATION_RESULTS.values()
                        or receipt.cause is not None and receipt.cause not in MOVE_STOP_CAUSES | {"POSE_UNCONFIRMED"}
                        or tracking != isinstance(receipt, TrackedMoveReceipt)
                        or (frontier is not None) != isinstance(receipt, FrontierMoveReceipt)
                        or frontier is not None and (
                            receipt.segments != 1 or type(receipt.pose_confirmed) is not bool
                            or type(receipt.control_released) is not bool
                            or receipt.control_released and (receipt.pose_confirmed or receipt.outcome != "UNKNOWN"
                                or receipt.reason != "DESTINATION_UNCONFIRMED"
                                or receipt.cause != "POSE_UNCONFIRMED")
                            or (receipt.outcome == "SUCCESS" and not receipt.pose_confirmed)
                            or type(receipt.forward) not in (int, float)
                            or type(receipt.horizontal_distance) not in (int, float)
                            or not math.isfinite(receipt.forward) or not math.isfinite(receipt.horizontal_distance)
                            or not 0 <= receipt.horizontal_distance <= 60_000_000 * math.sqrt(2)
                            or abs(receipt.forward) > receipt.horizontal_distance + 1e-8
                        )
                    ):
                        return Result(ref, "UNKNOWN", "UNMATCHED_DESTINATION", issued)
                    await p.wait_through(receipt.sequence)
            except TimeoutError:
                return Result(ref, "UNKNOWN", "DESTINATION_UNCONFIRMED", issued)
            seen = next(((key, cell, tracked, pose, frame) for n, key, cell, tracked, pose, frame in evidence
                         if n == receipt.sequence), None)
            if seen is None or p.body_epoch != epoch or not p.body_available:
                return Result(ref, "UNKNOWN", "UNMATCHED_DESTINATION", issued)
            key, cell, observed_arrival, observed_frontier, terminal_frame = seen
            arrival = receipt.arrival if tracking else None
            current_reached = (
                type(arrival) is ApproachArrival and arrival.valid(receipt.sequence)
                and arrival.subject == dest.subject and observed_arrival == (target, arrival)
                and arrival.reached(cell, tracked_identity=dest.tracked_identity or any(
                    ref == f"{arrival.entity_id}:{arrival.born_seq}"
                    for _, ref in terminal_frame.attack_offers
                ))
            ) if tracking else frontier is None and dest.reached(cell) and observed_arrival is None
            if frontier is not None:
                progress = (
                    frontier_progress(
                        frontier_view.origin_xz, frontier_view.direction_xz, observed_frontier[1],
                        surface=surface_water(terminal_frame),
                    )
                    if observed_frontier is not None and observed_frontier[0] == frontier
                    and frontier_view is not None else None
                )
                current_reached = frontier_arrived(progress) and (
                    frontier_arrived((receipt.forward, receipt.horizontal_distance))
                    and abs(progress[0] - receipt.forward) <= 1e-8
                    and abs(progress[1] - receipt.horizontal_distance) <= 1e-8
                )
            segment = f"{ref.request_id}:part:{receipt.segments - 1}:"
            if not key.startswith(segment) or (
                receipt.outcome == "SUCCESS" and (
                    key != segment + "next" or not current_reached
                )
            ):
                return Result(ref, "UNKNOWN", "UNMATCHED_DESTINATION", issued)
            # Collection is a separate observed effect, never a substitute
            # for the position/stop evidence required for physical arrival.
            collection = receipt.collection if tracking else None
            observed_collection = terminal_frame.tracked_collection
            if collection is not None or observed_collection is not None:
                prior_drop = next((drop for drop in departure.observed_objects.drops
                                   if drop.key == (dest.subject.entity_id, dest.subject.born_seq)), None) if (
                    tracking and departure is not None and departure.observed_objects is not None) else None
                if (not tracking or dest.kind != "item" or key != segment + "next"
                        or type(collection) is not ItemCollection or not collection.valid(receipt.sequence)
                        or collection.subject != dest.subject
                        or observed_collection != (target, collection)
                        or collection.born_seq < max(1, p.body_since)
                        or prior_drop is not None and prior_drop.item is not None
                        and prior_drop.item != collection.item):
                    # A bad collection claim does not invalidate an otherwise
                    # independently proven physical MOVE terminal.
                    collection = None
            stopped_route = {}
            if (key == segment + "next" and receipt.outcome != "SUCCESS"
                    and receipt.cause != "POSE_UNCONFIRMED"
                    and (frontier is None or receipt.pose_confirmed)
                    and all(type(value) is int for value in cell)):
                obstruction = terminal_frame.route_obstruction
                if obstruction is not None and obstruction.sequence == receipt.sequence:
                    stopped_route = obstruction.view()
                else:
                    stopped_route = dict(cell=cell, reason=receipt.cause or receipt.reason,
                        observed_sequence=receipt.sequence, observed_at=terminal_frame.observed_at,
                        heading_xz=tuple(round(v*1000) for v in frontier_view.direction_xz)
                            if frontier is not None else None,
                        intended_destination=dest.cell if frontier is None else None)
            return Result(
                ref, receipt.outcome, receipt.reason, issued,
                dict(native_session=receipt.native_session, after=receipt.sequence, segments=receipt.segments)
                | (dict(destination=dest.cell) if frontier is None else (
                    dict(frontier=frontier, progress_blocks=receipt.forward, horizontal_blocks=receipt.horizontal_distance)
                    if receipt.pose_confirmed else dict(frontier=frontier, pose_confirmed=False,
                                                         raw_forward_blocks=receipt.forward,
                                                         raw_horizontal_blocks=receipt.horizontal_distance)
                ))
                | (dict(tracked_destination=arrival.cell) if tracking and receipt.outcome == "SUCCESS" else {})
                | (dict(collected_item=asdict(collection)) if collection is not None else {})
                | (dict(control_released=True) if frontier is not None and receipt.control_released else {})
                | (dict(move_stop_reason=receipt.cause) if receipt.cause is not None else {})
                | (dict(stopped_route=stopped_route) if stopped_route else {}),
                # Preserve the exact settled read privately across later
                # Perception frames. Continuity receives only ordinary evidence.
                settled_frame=terminal_frame if (
                    key == segment + "next" and receipt.cause != "POSE_UNCONFIRMED"
                    and (frontier is None or receipt.pose_confirmed)) else None,
                terminal_observed=True, collection=collection,
                move_frames=matched_move_frames(move_before, terminal_frame, issued, p, epoch)
                    if key == segment + "next" and receipt.cause != "POSE_UNCONFIRMED"
                    and (frontier is None or receipt.pose_confirmed) else None,
            )
        finally:
            unsubscribe()


@dataclass
class ReflexPause:
    """One exact response may temporarily take the escape's physical slot."""
    ref: Ref
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    resume: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass
class Run:
    ref: Ref
    detail: dict
    task: asyncio.Task | None = None
    action_started: bool = False
    intent_reading: bool = False
    speech: SpeechBinding | None = None
    entered: bool = False
    cancel_requested: bool = False
    short_dream_target: str | None = None
    sleep_dream_scope: SleepDreamScope | None = None
    question: RunningQuestion | None = None
    think_input_failure: str | None = None
    rebuild_expired_premise: tuple | None = None
    priority_interrupted: bool = False
    effect_ref: Ref | None = None
    effect_operation: str | None = None
    escape_child: object | None = None
    escape_before: dict | None = None
    reflex_pause: ReflexPause | None = None
    reflex_paused: bool = False
    escape_wait: asyncio.Event | None = None
    escape_waiting: bool = False

    @property
    def ending(self):
        return self.cancel_requested or self.priority_interrupted

    def reject_think_input(self, reason=None, rejection=None):
        self.rebuild_expired_premise = rejection if reason == THINK_REBUILD_DEADLINE else None
        self.think_input_failure = reason or (
            "CHAT_INPUT_BUDGET" if self.speech is not None else "THINK_INPUT_BUDGET"
        )


class Execution:
    def __init__(self, capability, cognition, action, continuity):
        self.capability = capability
        self.cognition = cognition
        self.action = action
        self.continuity = continuity
        self.pending = trace.PendingEvent() if trace.active() else asyncio.Event()
        self.defers = 0
        self.runs = {}
        self.recognition = asyncio.Lock()
        self.busy = {}
        self._observed_busy = {}
        self._observation_hint = False
        cognition.context.active = self.active
        cognition.context.stream_activities = self.stream_activities
        capability.move_intent_supported = callable(getattr(action.world, "resolve_move_intent", None))
        capability.operation_blocked = self.busy.__contains__
        cognition.context.blocked = self.selection_blocked

    def stream_activities(self):
        return tuple(sorted({
            run.effect_operation or run.detail["operation"]
            for run in self.runs.values() if run.action_started and not run.ending
            and run.detail["operation"] not in {"CHAT", "THINK"}
        }))

    def interrupt_live_talk(self, *, response_active=False):
        if (getattr(self.capability.perception, "interface_route", None) is None
                or not (response_active or self.capability.witnessed_danger())):
            return
        for run in tuple(self.runs.values()):
            if run.speech is not None and run.speech.talk is not None and not run.cancel_requested:
                # Preserve the existing single proof when a L2 stop is
                # already underway. Never turn a mere cancellation into a
                # new slot/physical authority. Delivered segments remain sent.
                if self.cognition.phase == "STOPPING" or run.task is None:
                    run.cancel_requested = True
                else:
                    self.cancel(run.ref.run_id)

    def notice_observation_opportunity(self):
        """Schema/Context report a meaningful edge; Runtime owns the actual wake."""
        self._observation_hint = True

    def observe_decision_opportunities(self, *, notify=True, refresh=False, require_hint=False):
        if self.cognition.stop.is_set():
            return
        hinted = notify and self._observation_hint
        if require_hint and not hinted:
            return
        if notify:
            self._observation_hint = False
        update = self.cognition.context.observe_body_opportunities(
            self.cognition.decision_choices, refresh=refresh, hinted=hinted,
            authority_held=getattr(self.action.world, "physical_authority_held", False) is True,
        )
        if update is not None:
            choices, opened = update
            self.cognition.note_decision_opportunity(choices)
            if opened and notify:
                self.pending.set()
            return choices

    def selection_blocked(self, operation):
        return self.selection_block_reason(operation) is not None

    @staticmethod
    def _yielded_to(run, ref):
        pause = run.reflex_pause
        return (ref is not None and run.reflex_paused and pause is not None
                and pause.ref == ref and not pause.resume.is_set())

    def selection_block_reason(self, operation, *, reflex_ref=None):
        p = getattr(self.capability, "perception", None) if operation == "CHAT" else None
        if (getattr(p, "interface_route", None) is not None
                and (not p.interface_ready or p.body_available and self.capability.witnessed_danger())):
            return "PRESENTATION_FOCUS_UNAVAILABLE"
        if operation == "CHAT" and any(r.speech is not None and r.speech.talk is not None
                                        for r in self.runs.values()):
            return "TALK_EPISODE_ACTIVE"
        if operation in self.busy:
            return "OPERATION_BUSY"
        # The Body's current, positively latched global authority hold is
        # not a failed attempt of each unrelated physical Skill. Leave
        # those motives intact; a real release/new body is a normal
        # opportunity edge. THINK and communication are not physical writes.
        if (getattr(self.action.world, "physical_authority_held", False) is True
                and operation in self.capability.operations and operation not in {"THINK", "CHAT"}):
            return "PHYSICAL_AUTHORITY_HELD"
        serialized = getattr(self.action.world, "serialized_operations", ())
        # The native owner cannot admit a second run during physical proof.
        # Only suppress competing body choices; resting remains interruptible
        # and ordinary cognition can continue through the same selection path.
        if operation in serialized and any(
            (run.action_started or run.intent_reading or run.detail.get("automatic_escape_scope") is not None)
            and run.detail["operation"] in serialized
            and run.detail["operation"] != "REST"
            and not self._yielded_to(run, reflex_ref)
            for run in self.runs.values()
        ):
            return "SERIALIZED_BODY_ACTIVE"
        return None

    def reflex_block_reason(self, operation, ref=None):
        """An acknowledged paused parent is not a second physical writer."""
        reason = self.selection_block_reason(operation, reflex_ref=ref)
        if reason is not None:
            return reason
        if any(run.detail["operation"] in self.capability.operations
               and run.detail["operation"] not in {"THINK", "CHAT"}
               and not self._yielded_to(run, ref) for run in self.runs.values()):
            return "PHYSICAL_RUN_PENDING"
        if getattr(self.action.world, "physical_authority_held", False) is True:
            return "PHYSICAL_AUTHORITY_HELD"
        return None

    def escape_serves_response(self, source):
        """Don't stop a still-current escape demonstrably gaining distance
        from this same observed danger. A different cue can compete.
        """
        p = self.capability.perception
        for run in self.runs.values():
            child, before = run.escape_child, run.escape_before
            if (child is None or before is None or run.effect_ref is None
                    or run.ending or run.reflex_pause is not None
                    or child.retreat_scope[1][:2] != source
                    or not self.capability.retreat_still_current(child)):
                continue
            appraisal = self.capability.exploration.appraisal
            if any(row.get("closing") == "APPROACHING"
                   for row in appraisal.view(f"{source[0]}:{source[1]}")):
                continue
            after = self._retreat_observation(p.body_frame, child.retreat_scope[1])
            if (after is not None and after["sequence"] > before["sequence"]
                    and type(after["distance"]) in (int, float)
                    and type(before["distance"]) in (int, float)
                    and after["distance"] > before["distance"]):
                return True
        return False

    async def preempt_for_reflex(self, operation, ref=None):
        """Request control retirement without cancelling its receive owner.

        For a Body with a cooperative MOVE interrupt, the physical coroutine
        owns STOP, readback and durable disposition until its actual terminal.
        A same-Body escape parent yields only at that boundary, not on the
        mere request. Legacy adapters retain their existing cancellation
        lifecycle; their declared authority remains the final gate.
        """
        world = self.action.world
        if getattr(world, "physical_authority_held", False) is True:
            return False
        runs = tuple(run for run in self.runs.values()
                     if run.detail["operation"] in self.capability.operations
                     and run.detail["operation"] not in {"THINK", "CHAT"})
        if any(run.reflex_pause is not None and run.reflex_pause.ref != ref for run in runs):
            # The old token remains bound until its parent actually resumes.
            # A new response may never borrow that released priority slot.
            return False
        interrupt = getattr(world, "interrupt_move", None)
        for run in runs:
            if not callable(interrupt):
                self.cancel(run.ref.run_id)
                continue
            if run.detail.get("automatic_escape_scope") is not None and ref is not None:
                if run.reflex_pause is None:
                    run.reflex_pause = ReflexPause(ref)
                    if run.escape_wait is not None:
                        run.escape_wait.set()  # No active writer to interrupt during requalification.
            else:
                # This ordinary parent has been interrupted, not its
                # transport task. Do not start a later child.
                run.priority_interrupted = True
            if run.effect_ref is not None and run.effect_operation == "MOVE":
                # An unaccepted request is not permission to cancel the
                # physical coroutine or fake a release. Wait its terminal.
                requested = interrupt(run.effect_ref)
                if ref is not None:
                    trace.emit("execution.reflex_handoff", ref=ref, phase="MOVE_INTERRUPT_REQUEST",
                               parent_run_id=run.ref.run_id, effect_run_id=run.effect_ref.run_id,
                               requested=requested, seq=self.capability.perception.body_sequence)
            elif run.effect_operation == "REST":
                rest = getattr(world, "interrupt_rest", None)
                if callable(rest):
                    rest()
        for run in runs:
            if run.task is None:
                continue
            pause = run.reflex_pause
            if pause is None:
                await asyncio.shield(asyncio.gather(run.task, return_exceptions=True))
            else:
                ready = asyncio.create_task(pause.ready.wait())
                try:
                    # A genuine HOLD/terminal can end the escape instead of
                    # acknowledging the pause. Neither is a release by itself.
                    await asyncio.wait((ready, run.task), return_when=asyncio.FIRST_COMPLETED)
                finally:
                    if not ready.done():
                        ready.cancel()
                    await asyncio.gather(ready, return_exceptions=True)
        return self.reflex_block_reason(operation, ref) is None

    def finish_reflex_pause(self, ref):
        for run in tuple(self.runs.values()):
            pause = run.reflex_pause
            if pause is not None and pause.ref == ref:
                pause.resume.set()

    async def _yield_escape_to_reflex(self, run):
        pause = run.reflex_pause
        if pause is None:
            return False
        # Handler is called only between physical children. An independently
        # confirmed control slot is mandatory even if the terminal outcome is
        # UNKNOWN. Never "unlock" a true WorldBody HOLD.
        read = getattr(self.action.world, "confirmed_available", None)
        p = self.capability.perception
        if (getattr(self.action.world, "physical_authority_held", False) is True
                or not callable(read) or not read("MOVE", p.self_id, p.session_id)):
            return False
        run.reflex_paused = True
        pause.ready.set()
        trace.emit("execution.reflex_handoff", ref=pause.ref, phase="ESCAPE_YIELDED",
                   parent_run_id=run.ref.run_id, seq=p.body_sequence)
        try:
            await pause.resume.wait()
        finally:
            run.reflex_paused = False
            if run.reflex_pause is pause:
                run.reflex_pause = None
        trace.emit("execution.reflex_handoff", ref=pause.ref, phase="ESCAPE_RESUME",
                   parent_run_id=run.ref.run_id, seq=p.body_sequence)
        return True

    async def _act_owned(self, run, skill, ref, **kwargs):
        """Bind the active child, not the parent's durable intention."""
        run.effect_ref, run.effect_operation = ref, skill.operation
        try:
            return await self.action.run(skill, ref, **kwargs)
        finally:
            run.effect_ref = run.effect_operation = None

    def active(self):
        return (
            {key: value for key, value in (
                dict(run.detail, short_dream_target=run.short_dream_target)
                if run.short_dream_target is not None else run.detail
            ).items() if key not in {"_experience_scope", "_subject_appraisal_context", "_subject_appraisal_before",
                                     "_subject_judgement_condition", "_combat_context", "_combat_scope"}}
            for run in self.runs.values()
        )

    def current_hunt(self, candidate):
        subject = candidate.hunt_subject
        if subject is None:
            return None
        current = next((row for row in self.capability.food_acquisition({candidate.goal_id})
                        if row.hunt_subject == subject and row.hunt_scope == candidate.hunt_scope
                        and row.observed_target_kind == candidate.observed_target_kind), None)
        return self.rebind_motive_refs(candidate, current)

    def rebind_motive_refs(self, selected, current, rows=None):
        """Retain only originally selected, still independently bound motives."""
        if current is None:
            return None
        if not selected.motive_refs:
            return replace(current, motive_refs=())
        if rows is None:
            rows = tuple(self.capability.candidates(goal_limit=None, all_motives=True))
        # Reuse the same exact execution-binding identity used in Context's
        # candidate aggregation. Never inherit a new or no-longer-valid motive.
        refs = tuple(ref for ref in selected.motive_refs if ref != current.goal_id
                     and any(row.goal_id == ref
                             and len(aggregate_candidates((current, row))) == 1
                             for row in rows))
        return replace(current, motive_refs=refs)

    @staticmethod
    def refreshable_move(candidate):
        # A heading-bearing read-only intent is still unqualified. Admit it
        # through the intent path; only a positive current Body grant can
        # become a refreshable physical MOVE.
        return (candidate.skill.operation == "MOVE" and candidate.move_intent is None
                and (candidate.frontier is not None or candidate.local_step is not None or candidate.approach is not None
                     or candidate.retreat_heading is not None or candidate.descent is not None)
                and candidate.inspection is None and not candidate.resuming
                and candidate.interruption_target is None)

    def current_move(self, candidate):
        """Rebind only the same ordinary intention, never a route chosen on its behalf."""
        if not self.refreshable_move(candidate):
            return None
        cap, p = self.capability, self.capability.perception
        basis = cap.decision_basis()
        rows = tuple(cap.candidates(goal_limit=None, all_motives=True, basis=basis))

        def rebind(row):
            return self.rebind_motive_refs(candidate, row, rows)

        def retreat_rows():
            # The selected-lane view differs only in its *ranking*: it keeps
            # a presently qualified tangent that a new outward offer would
            # hide. It still uses normal Goal and Capability qualification.
            if (not p.operation_ready("MOVE")
                    or not any(goal.goal_id == candidate.goal_id for goal in basis[0])):
                return ()
            confirmed_birth = candidate.retreat_scope is not None and candidate.retreat_scope[1][1] is not None
            return tuple(qualified for row in cap.retreat_candidates(selected=candidate)
                         if (confirmed_birth or row.skill.target == candidate.skill.target)
                         and (qualified := cap.qualify_candidate(row)) is not None)

        if candidate.descent is not None:
            current_rows = retreat_rows() if candidate.retreat_heading is not None else rows
            current = next((row for row in current_rows if row.descent is not None
                and (row.goal_id, row.action_motive, row.descent_scope, row.retreat_scope,
                     row.descent.cell, row.descent.drop_height) ==
                    (candidate.goal_id, candidate.action_motive, candidate.descent_scope, candidate.retreat_scope,
                     candidate.descent.cell, candidate.descent.drop_height)), None)
            return rebind(current)
        rows = tuple(row for row in rows if row.descent is None)
        if candidate.retreat_heading is not None:
            # Rebind the current physical lane only inside L1's selected
            # world-direction sector. A new orthogonal/ambiguous escape
            # direction or another danger incarnation needs normal L1.
            alternatives = tuple(row for row in retreat_rows()
                if row.descent is None and row.goal_id == candidate.goal_id
                and row.action_motive == candidate.action_motive
                and row.retreat_scope == candidate.retreat_scope
                and candidate.same_retreat_direction(row))
            current = next(iter(alternatives), None)
            if current is None:
                return None
            actual = rebind(current)
            # Keep the original heading through the second dispatch recheck.
            # retreat_vector/frontier remain the *current* physical direction
            # so the Body callback does not evaluate an outdated lane.
            return replace(actual, retreat_heading=candidate.retreat_heading)
        for row in rows:
            if (not self.refreshable_move(row) or row.goal_id != candidate.goal_id
                    or row.action_motive != candidate.action_motive
                    or row.observed_target_kind != candidate.observed_target_kind):
                continue
            if candidate.local_step is not None and row.local_step is not None:
                a, b = candidate.local_step, row.local_step
                if (a.scope, a.cell, a.local_destination) == (b.scope, b.cell, b.local_destination):
                    return rebind(row)
            if candidate.frontier is not None and row.frontier is not None:
                a, b = candidate.frontier, row.frontier
                if (a.scope, a.cell, a.heading) == (b.scope, b.cell, b.heading):
                    return rebind(row)
            if candidate.approach is not None and row.approach is not None:
                a, b = candidate.approach, row.approach
                if (a.body_epoch, a.place.subject, a.place.kind) == (b.body_epoch, b.place.subject, b.place.kind):
                    return rebind(row)
        return None

    @staticmethod
    def automatic_escape(candidate):
        return (candidate.skill.profile == "AUTOMATIC" and candidate.action_motive == RETREAT_MOTIVE
                and candidate.retreat_scope is not None and candidate.retreat_scope[1][1] is not None
                and candidate.retreat_scope[0][3] is not None and candidate.descent is None
                and candidate.experiment is None and candidate.inspection is None)

    def escape_waitable(self, candidate, *, initial=False):
        """Retain an intention only across an evidenced temporary Body gap.

        No physical authority follows. A fresh independently qualified choice
        is still mandatory; unknown control, a different body, or a proven
        closed route never authorizes a second writer.
        """
        cap, p, world = self.capability, self.capability.perception, self.action.world
        frame = p.body_frame
        release = getattr(world, "confirmed_available", None)
        scope = cap.retreat_scope()
        if (not self.automatic_escape(candidate) or frame is None or not p.body_available
                or frame.subject_scope != candidate.retreat_scope[0][3]
                or (p.self_id, p.session_id, p.body_epoch) != candidate.retreat_scope[0][:3]
                or cap.danger_clear() or not cap.witnessed_danger() or scope is None
                or scope[0] != candidate.retreat_scope[0]
                or initial and not cap.retreat_still_current(candidate)
                or p.get("AtShelter").state.value == 1 or p.get("BodyInWater").state.value == 1
                or getattr(world, "physical_authority_held", False) is True
                or not callable(release) or release("MOVE", p.self_id, p.session_id) is not True):
            return False
        # These observations specifically distinguish a pending qualification
        # from a definite route failure. Do not turn an empty/blocked view
        # on a settled ready Body into an indefinite retry.
        return (frame.native_probe is not None or p.get("Stationary").state.value != 1
                or not p.operation_ready("MOVE")
                or any(row.status == "UNKNOWN" for row in frame.move_intent_directions))

    def current_retreat_choice(self, candidate):
        """Requalify a selected escape without turning uncertainty into a grant."""
        if not self.automatic_escape(candidate):
            return None
        cap, p = self.capability, self.capability.perception
        if getattr(self.action.world, "physical_authority_held", False) is True:
            return None
        if candidate.move_intent is None:
            physical = self.current_move(candidate)
            if physical is not None:
                # An environmental change may now permit only a DIRECT
                # action (e.g. entering water). Do not reinterpret the
                # selected continuing escape as a different profile.
                return physical if self.automatic_escape(physical) else None
        current_scope = cap.retreat_scope()
        if (current_scope is None or current_scope[0] != candidate.retreat_scope[0]
                or not cap.retreat_still_current(candidate)
                or not p.operation_ready("MOVE")):
            return None
        episode = cap._move_intent_episode()
        if episode is None or episode[0] != candidate.retreat_scope[0]:
            return None
        if candidate.move_intent is not None:
            if not cap.move_intent_current_scope(candidate):
                return None
            # A positive grant may have replaced the speculative direction
            # while L1 was thinking. Prefer that independently qualified lane.
            choices = (*cap.retreat_candidates(selected=candidate), *cap.retreat_candidates())
        else:
            # A missing grant is only a read-only opportunity at the same
            # observed location. Do not revive a walk after knockback or
            # an unrelated relocation based on a remembered direction.
            if (candidate.frontier is None or candidate.frontier.cell != episode[1]
                    or current_scope != candidate.retreat_scope):
                return None
            choices = cap.retreat_candidates()
        for choice in choices:
            if (not self.automatic_escape(choice) or choice.goal_id != candidate.goal_id
                    or choice.retreat_scope != candidate.retreat_scope
                    or not candidate.same_retreat_direction(choice)
                    or not cap.retreat_still_current(choice)
                    or (candidate.move_intent is None and choice.move_intent is None)):
                continue
            qualified = cap.qualify_candidate(choice)
            if qualified is not None:
                return replace(qualified, retreat_heading=candidate.retreat_heading)
        return None

    def move_recheck_reason(self, candidate):
        """A diagnosed current constraint, not an assertion of route failure.

        Called only after a failed binding/availability recheck. If the
        current Body offer is intact but no admissible candidate matches,
        do not guess which downstream filter or desire retired it.
        """
        cap, p = self.capability, self.capability.perception
        if not p.body_available:
            return "BODY_UNAVAILABLE"
        if "MOVE" not in cap.operations:
            return "MOVE_OPERATION_UNAVAILABLE"
        if (reason := self.selection_block_reason(candidate.skill.operation)) is not None:
            return reason
        if candidate.retreat_scope is not None and not cap.retreat_still_current(candidate):
            return "RETREAT_SCOPE_CHANGED"
        if not p.operation_ready("MOVE"):
            return "MOVE_READINESS_UNCONFIRMED"
        if candidate.move_intent is not None:
            # The read-only intent is not a walking grant and must not be
            # diagnosed as missing one before its own qualification.
            return ("CURRENT_INTENT_NOT_ADMISSIBLE" if cap.move_intent_current_scope(candidate)
                    else "MOVE_INTENT_SCOPE_CHANGED")
        if walk_grant(p) is None:
            return "WALK_GRANT_UNAVAILABLE"
        frame = p.body_frame
        if candidate.approach is not None:
            if candidate.approach.body_epoch != p.body_epoch:
                return "APPROACH_BODY_CHANGED"
            walk = frame.walk if frame is not None else None
            if walk is None or not any(
                place is not None
                and place.subject == candidate.approach.place.subject
                and place.kind == candidate.approach.place.kind
                for place in (*walk.approaches, walk.destination)
            ):
                return "APPROACH_GRANT_MISSING"
            if cap.threat_active():
                return "APPROACH_DANGER_CURRENT"
        if candidate.frontier is not None:
            scope = cap.motive_scope()
            if scope is not None and candidate.frontier.scope != (*scope[:3], *scope[3]):
                return "FRONTIER_SCOPE_CHANGED"
            if frame is None or not any(
                view.direction_xz is not None
                and tuple(round(v * 1000) for v in view.direction_xz) == candidate.frontier.heading
                for view in frontier_views(frame.walk)
            ):
                return "FRONTIER_DIRECTION_UNOFFERED"
            position = tuple(p.get("Position" + axis) for axis in "XYZ")
            if all(row.frame is frame and type(row.state.value) is int for row in position):
                if tuple(row.state.value for row in position) != candidate.frontier.cell:
                    return "FRONTIER_ORIGIN_CHANGED"
        if candidate.skill.target.startswith("place:") and candidate.approach is None:
            if walk_destination(p, candidate.skill.target) is None:
                return "PLACE_GRANT_CHANGED"
        if candidate.skill.target.startswith("step:") and candidate.retreat_heading is None:
            if candidate.skill.target != adjacent_target(p):
                return "ADJACENT_GRANT_CHANGED"
        if candidate.goal_id not in cap.goals:
            return "GOAL_NOT_IN_STORE"
        return "CURRENT_INTENT_NOT_ADMISSIBLE"

    def _move_recheck_detail(self, candidate, *, input_sequence=None):
        p = self.capability.perception
        return dict(recheck_reason=self.move_recheck_reason(candidate),
                    recheck_target=candidate.skill.target,
                    recheck_goal=candidate.goal_id,
                    recheck_mode=("approach" if candidate.approach is not None else
                                  "retreat" if candidate.retreat_heading is not None else
                                  "frontier" if candidate.frontier is not None else
                                  "place" if candidate.skill.target.startswith("place:") else
                                  "step" if candidate.skill.target.startswith("step:") else "other"),
                    input_sequence=input_sequence, observed_sequence=p.body_sequence)

    @staticmethod
    def _retreat_observation(frame, subject):
        # A provisional ID can qualify the exact current directional grant
        # but cannot prove the same incarnation at a later observation.
        if frame is None or frame.body_change is not None or subject[1] is None:
            return None
        target = next((row for row in frame.nearby_subjects or ()
                       if (row.entity_id, row.born_seq, row.kind) == subject), None)
        health = next((row.value for row in frame.percepts
                       if row.type == "BodyHealth" and row.subject == "self"), None)
        return dict(sequence=frame.sequence, distance=target.distance if target is not None else None,
                    health=health)

    def available(self, candidate):
        if candidate.move_intent is not None:
            return self.capability.current_move_intent(candidate)
        if candidate.hunt_subject is not None:
            return self.current_hunt(candidate) is not None
        if self.refreshable_move(candidate):
            return self.current_move(candidate) is not None
        # Do not reject an identifier just because Goal strength changed during inference.
        if candidate.skill.skill_id == "IMAGINE":
            return self.cognition.context.current_imagine(candidate) is not None
        if candidate.question_opening is not None:
            return self.capability.current_question(candidate) is not None
        binding = candidate.speech
        if binding is not None:
            if binding.talk is not None and not self.capability.talk_available(binding):
                return False
            event = binding.speech.sequence
            if (
                binding.session_id != self.capability.perception.session_id
                or any(
                    r.speech is not None
                    and r.speech.session_id == binding.session_id
                    and r.speech.speech.sequence == event
                    for r in self.runs.values()
                )
                or any(
                    entry["session_id"] == binding.session_id
                    and entry["event_type"] == "RUN_ENDED"
                    and entry["payload"].get("speech_event") == event
                    and entry["payload"].get("chat_delivery_started", True)
                    for entry in reversed(self.continuity.history)
                )
            ):
                return False
        return any(
            current.skill == candidate.skill
            and current.goal_id == candidate.goal_id
            and current.speech == binding
            and current.question_opening == candidate.question_opening
            and current.inspection == candidate.inspection
            and current.approach == candidate.approach
            and (candidate.experiment is None or current.experiment == candidate.experiment)
            for current in self.capability.candidates(goal_limit=None, all_motives=True)
        )

    def cancel(self, run_id):
        run = self.runs.get(run_id)
        if run is None or run.task is None:
            return False
        # The spawned task writes exactly one terminal result, even if it has not started.
        if run.cancel_requested:
            return False
        run.cancel_requested = True
        if self.capability.finish_sleep_review(run.ref, observed_wake=False):
            self._cancel_invalid_sleep_dreams()
        if run.entered:
            run.task.cancel()
        return True

    def _cancel_invalid_sleep_dreams(self):
        for run in self.runs.values():
            scope = run.sleep_dream_scope
            if scope is not None and scope.invalid and not run.cancel_requested:
                if self.cognition.phase == "STOPPING" or run.task.cancelling():
                    # Do not interrupt a stop proof already in progress.
                    run.cancel_requested = True
                else:
                    self.cancel(run.ref.run_id)

    async def invalidate_body(self):
        """Invalidate in-flight decisions, then finish old runs before admitting a spawn."""
        p = self.capability.perception
        if p.interface_route is not None and p.interface_ready:
            self.capability.operations = frozenset({"CHAT"})
            # Independent viewers remain present after physical death.
            for key, goal in tuple(self.capability.goals.items()):
                if goal.speech is None or not self.capability.talk_available(goal.speech):
                    self.capability.goals.pop(key, None)
        else:
            self.capability.operations = frozenset()
            self.capability.goals.clear()
        self.capability.resume.clear()
        self.capability.failure_review.clear()
        self.pending.clear()
        for dispose in tuple(self.busy.values()):
            dispose()
        self.cognition.shutdown()
        runs = tuple(self.runs.values())
        for run in runs:
            if run.action_started:
                self.cancel(run.ref.run_id)
            else:
                # Do not interrupt an in-progress stop proof with a second cancellation.
                run.cancel_requested = True
        if runs:
            await asyncio.gather(*(run.task for run in runs))

    def _release_confirmed(self, *, only=None):
        # An observation or terminal edge is only an opportunity to read the current owner.
        # Neither the result nor the fact of termination proves a release.
        released = set()
        if not self.busy or self.cognition.stop.is_set():
            return released
        read = getattr(self.action.world, "confirmed_available", None)
        p = self.capability.perception
        if callable(read) and p.body_available:
            for operation, dispose in tuple(self.busy.items()):
                if ((only is None or only == operation)
                        and read(operation, p.self_id, p.session_id) is True
                        and getattr(self.action.world, "physical_authority_held", False) is not True):
                    dispose()
                    released.add(operation)
                    if operation == "EAT":
                        self.capability.refresh_target_need()
        return released

    def recheck_body_availability(self, ref, epoch):
        """Read current WorldBody availability on an independent terminal edge."""
        p = self.capability.perception
        if (
            self.cognition.stop.is_set() or not p.body_available
            or (ref.self_id, ref.session_id, epoch) != (p.self_id, p.session_id, p.body_epoch)
        ):
            return
        if self._release_confirmed():
            self.pending.set()

    def observe_busy_release(self, frame):
        """An accepted ordinary Body fact can positively end an external BUSY."""
        p = self.capability.perception
        if (
            not self._observed_busy or self.cognition.stop.is_set() or not p.body_available
            or frame is not p.body_frame or not frame.percepts or frame.body_change is not None
            or frame.speech or frame.damage is not None
        ):
            return
        scope = (p.self_id, p.session_id, p.body_epoch)
        serialized = getattr(self.action.world, "serialized_operations", ())
        released = set()
        for operation, (self_id, session_id, epoch, issued) in tuple(self._observed_busy.items()):
            if (self_id, session_id, epoch) != scope or frame.sequence <= issued:
                continue
            # Own physical runs keep their terminal boundary. The ordinary
            # readback only discovers an independent external BUSY release.
            if any(
                run.detail["operation"] == operation
                or (operation in serialized and run.detail["operation"] in serialized)
                for run in self.runs.values()
            ):
                continue
            released.update(self._release_confirmed(only=operation))
        if released:
            self.notice_observation_opportunity()

    def _watch_busy(self, operation, issued, *, observed_release=True):
        if operation in self.busy:
            return
        if callable(getattr(self.action.world, "confirmed_available", None)):
            # One key per denied operation. No queue, timer, or replay. Body
            # invalidation and shutdown discard these keys even on HOLD.
            p = self.capability.perception

            def dispose():
                self._observed_busy.pop(operation, None)
                self.busy.pop(operation, None)

            self.busy[operation] = dispose
            if observed_release:
                self._observed_busy[operation] = (p.self_id, p.session_id, p.body_epoch, issued)
            if self._release_confirmed():
                self.pending.set()
            return
        p = self.capability.perception
        epoch = p.body_epoch
        token = None

        def dispose():
            p.unsubscribe(token)
            self.busy.pop(operation, None)

        def check(observation):
            if (
                not self.cognition.stop.is_set()
                and p.body_available and p.body_epoch == epoch
                and observation.state.subject == operation
                and observation.state.value == 0
                and observation.frame is not None
                and observation.frame.sequence > issued
            ):
                dispose()
                self.pending.set()

        # The elapsed wait does not prove that the body released the operation.
        # Keep one bounded subscription per denied operation until positive
        # release, body invalidation or shutdown (as for native readback).
        token = p.subscribe(("BodyBusy",), check)
        self.busy[operation] = dispose
        # Register first, then read. UNKNOWN does not count as a release.
        check(p.get("BodyBusy", operation))

    def _record(self, ref, kind, detail, *, memory_scope=None):
        public = {key: value for key, value in detail.items() if key not in {
            "_experience_scope", "_subject_appraisal_context", "_subject_appraisal_before",
            "_subject_judgement_condition", "_combat_context", "_combat_scope",
        }}
        with (self.capability.memory.attributing(memory_scope) if memory_scope else nullcontext()):
            self.continuity.record(ref.session_id, kind, "Execution", public)

    def _experience_scope(self):
        cap = self.capability
        return attributed_scope(cap.perception, cap.motive_scope())

    def _combat_scope(self):
        cap, p = self.capability, self.capability.perception
        frame = p.body_frame
        if frame is None or frame.subject_scope is None or not p.body_available:
            return None
        scopes = cap._frame_scopes(frame)
        if scopes and scopes != {frame.subject_scope}:
            return None  # Conflicting World observations cannot establish experience scope.
        return attributed_scope(p, (p.self_id, p.session_id, p.body_epoch, frame.subject_scope))

    def _detail(self, ref, skill, goal_id, identifier):
        cap = self.capability
        detail = dict(
            run_id=ref.run_id,
            request_id=ref.request_id,
            skill_id=skill.skill_id,
            operation=skill.operation,
            version=skill.version,
            target=skill.target,
            goal_id=goal_id,
            identifier=identifier,
            before=cap.current(include_episode=True),
            before_sequence=cap.perception.sequence,
            _experience_scope=self._experience_scope(),
        )
        schema = getattr(cap, "exploration", None)
        if (schema is not None and skill.operation in ("MOVE", "ATTACK")
                and (skill.target.startswith("subject:") or skill.operation == "ATTACK")):
            witness = schema.appraisal.attempt_context(skill.target)
            if witness is not None:
                detail["_subject_appraisal_context"] = witness
                detail["_subject_judgement_condition"] = schema.appraisal.judgement_context(skill.target)
                rows = schema.appraisal.view(skill.target)
                if rows:
                    detail["_subject_appraisal_before"] = rows[0]
                if skill.operation == "ATTACK":
                    detail["_combat_context"] = schema.appraisal.combat_context(skill.target)
                    detail["_combat_scope"] = self._combat_scope()
        if goal_id.startswith("long_goal:CONDITION:"):
            provenance = cap.long_goal_provenance(goal_id)
            if provenance:
                detail["long_goal_selection"] = [dict(row) for row in provenance]
        return detail

    def _end(self, ref, detail, result):
        cap = self.capability
        if result.ref == ref and result.ordinary_verifications:
            verified, unresolved = [], []
            for plan, witness in result.ordinary_verifications:
                if plan.probe.scope != cap.motive_scope():
                    continue
                if witness is None or not result.terminal_observed:
                    # An ordinary action with unmeasured effect is still an
                    # experience, but not a consumed experiment or Knowledge.
                    unresolved.append(plan.question_id)
                    continue
                try:
                    update = cap.memory.verify_action_experiment(plan, ref, witness, reason=result.reason)
                except sqlite3.Error:
                    detail = dict(detail, hypothesis_verification_rejected=True)
                else:
                    if update is not None:
                        verified.append(update)
                        active = cap.goals.get(EXPERIMENT_GOAL)
                        if (active is not None and active.experiment is not None
                                and active.experiment.question_id == plan.question_id
                                and active.experiment.prediction.hypothesis_index == plan.prediction.hypothesis_index):
                            cap.finish_action_experiment(active.experiment)
            if verified:
                detail = dict(detail, ordinary_hypothesis_verification=verified)
            if unresolved:
                detail = dict(detail, ordinary_hypothesis_unresolved=list(dict.fromkeys(unresolved)))
        if result.evidence is not None:
            detail = dict(detail, native_evidence=result.evidence)
        if result.ref == ref and detail.get("operation") == "MOVE" and result.move_diagnostic is not None:
            detail = dict(detail, move_evaluation=result.move_diagnostic)
        if result.ref == ref and result.ordinary_outcome is not None:
            probe, witness = result.ordinary_outcome
            if (probe.scope == cap.motive_scope() and witness.scope == probe.scope
                    and probe.target == detail.get("bound_target", detail["target"])
                    and observed_outcome(probe, result, ref, probe.scope) == witness):
                detail = dict(detail, ordinary_observed_outcome=dict(
                    probe=asdict(probe), issued_sequence=witness.issued_sequence,
                    observed_sequence=witness.after_sequence,
                    observed_outcome="SUCCESS" if witness.observed_success else "FAILED",
                ))
        if "move_attempt" in detail:
            if result.outcome is None and result.reason in ROUTE_START_REFUSALS:
                route = (result.evidence or {}).get("route_key")
                if valid_route_key(route):
                    attempt = detail["move_attempt"]
                    frame = cap.perception.body_frame
                    refused_at = frame.observed_at if frame is not None else None
                    observed_at = attempt.get("observed_at")
                    timing = ({"refused_at": refused_at} if type(refused_at) is int
                              and type(observed_at) is int and observed_at <= refused_at else {})
                    detail = dict(detail, move_attempt={**attempt, "route_key": route, **timing})
                else:
                    # Missing exact START proof is not authority to identify a refused route.
                    detail = {k:v for k,v in detail.items() if k != "move_attempt"}
            elif (result.outcome, result.reason) != (None, "STALE_TARGET"):
                detail = {k: v for k, v in detail.items() if k != "move_attempt"}
        scope = self._experience_scope()
        schema = cap.exploration
        appraisal_context = detail.get("_subject_appraisal_context")
        if (result.ref == ref and appraisal_context is not None and schema is not None
                and appraisal_context[1] is not None
                and "automatic_last_child_reason" not in detail):
            # Durable experience describes the *before* appraisal and the
            # actual outcome; a MOVE can naturally change the route or remove
            # the subject from view. Do not retrospectively label that new
            # route as difficult. Only same current exact condition updates
            # the online estimate. The parent wrapper is not another attempt.
            physical_route = (result.evidence or {}).get("route_key")
            same_condition = appraisal_context == schema.appraisal.attempt_context(detail["target"])
            same_proof = not valid_route_key(physical_route) or physical_route == appraisal_context[-1]
            if (detail.get("operation") == "MOVE" and same_condition and same_proof
                    and (result.outcome != "FAILED" or move_evaluation(result)["physical_failure"])):
                schema.appraisal.note_attempt(detail["target"], result.reason,
                                              result.outcome, context=appraisal_context)
            before = detail.get("_subject_appraisal_before")
            if (before is not None and scope is not None and scope == detail.get("_experience_scope")
                    and result.outcome in {"FAILED", "SUCCESS"} and result.terminal_observed):
                # Confirmed before estimate with exact correlated action outcome.
                # It remains a historical interpretation, not a physical fact.
                detail = dict(detail, subject_appraisal=before)
                settled = result.settled_frame
                condition = detail.get("_subject_judgement_condition")
                op = detail.get("operation")
                after = (result.evidence or {}).get("after")
                if (op == "MOVE" and condition is not None and settled is not None
                        and type(after) is int and settled.sequence == after
                        and result.issued_sequence < after and settled.session_id == ref.session_id
                        and settled.self_id == ref.self_id
                        and settled.subject_scope == appraisal_context[1]
                        and (result.reason == "DESTINATION_ARRIVED" and result.outcome == "SUCCESS"
                             or result.outcome == "FAILED" and result.reason in
                             {"DESTINATION_BLOCKED", "DESTINATION_NO_PROGRESS"}
                             and move_evaluation(result)["physical_failure"])):
                    detail = dict(detail, subject_judgement=dict(
                        scope=scope.key, operation=op, subject=appraisal_context[3],
                        kind=appraisal_context[4][0], condition=condition,
                        route=physical_route if valid_route_key(physical_route) and same_proof else None,
                        observed_at=settled.observed_at, observed_sequence=after,
                        issued_sequence=result.issued_sequence))
        combat_scope = self._combat_scope() if detail.get("operation") == "ATTACK" else None
        combat_attribution = None
        # An independently observed ATTACK hit establishes contact, not
        # target health, a kill or comparative strength on its own. The
        # exact preflight and settled observations must support the bounded
        # combat estimate under the same body/World and own equipment.
        if (result.ref == ref and detail.get("operation") == "ATTACK" and schema is not None
                and "automatic_last_child_reason" not in detail
                and combat_scope is not None and combat_scope == detail.get("_combat_scope")
                and result.terminal_observed and (result.outcome, result.reason) == ("SUCCESS", "OBSERVED_HIT")
                and result.attack_before is not None and result.settled_frame is not None
                and type((result.evidence or {}).get("after")) is int
                and result.attack_before.native_probe == f"{ref.request_id}:before"):
            judgement = schema.appraisal.note_combat_hit(
                detail["target"], context=detail.get("_combat_context"),
                before_frame=result.attack_before, settled=result.settled_frame,
                issued_sequence=result.issued_sequence, observed_sequence=result.evidence["after"],
            )
            if judgement is not None:
                # The correlated exchange changed current appraisal after the
                # last Body frame. Update the existing motive, don't replay it.
                schema.refresh_combat_motive(cap.perception.body_frame)
                detail = dict(detail, combat_judgement=dict(judgement, scope=combat_scope.key))
                combat_attribution = combat_scope
        # A correlated successful sleep can retain a current local observation
        # of the place. Its geometry is not a future route or ownership grant.
        frame = cap.perception.body_frame
        geometry = frame.shelter_geometry if frame is not None else None
        if (detail.get("operation") == "SLEEP" and result.ref == ref
                and result.outcome == "SUCCESS" and result.reason == "OBSERVED_SLEEP"
                and result.terminal_observed and scope is not None
                and scope == detail.get("_experience_scope") and geometry is not None
                and cap.motive_scope() is not None and geometry.scope == cap.motive_scope()[3]
                and frame.body_change is None):
            bed = tuple(detail.get("before", {}).get(f"bed_{a}") for a in "xyz")
            if all(type(n) is int for n in bed) and max(
                    abs(a-b) for a,b in zip(bed,geometry.anchor,strict=True)) <= 2:
                detail = dict(detail, observed_living_space=geometry.view())
        if (result.ref == ref and result.terminal_observed and scope is not None
                and scope == detail.get("_experience_scope") and result.evidence is not None
                and (result.evidence.get("classification_quantities") is not None
                     or result.evidence.get("sow_classification") is not None)
                and result.outcome == "SUCCESS"):
            op = detail["operation"]
            reason, category, subject = {
                "EAT": ("OBSERVED_CONSUMPTION", "Food", detail["target"]),
                "PLACE": ("OBSERVED_PLACEMENT", "Material", placement_product(detail["target"])),
            }.get(op, (None, None, None))
            sow = result.evidence.get("sow_classification")
            if op == "SOW" and sow is not None and sow["crop"] in CROPS:
                reason, category, subject = "OBSERVED_SOW", "Material", CROPS[sow["crop"]]["seed"]
            if reason == result.reason and subject is not None:
                detail = dict(detail, classification_evidence=dict(
                    scope=scope.key, operation=op, category=category, subject=subject,
                    product=detail["target"], **({"crop": sow["crop"]} if op == "SOW" else {}),
                ))
        if (result.ref == ref and result.terminal_observed and scope is not None
                and scope == detail.get("_experience_scope") and result.outcome == "SUCCESS"
                and (detail["operation"], result.reason) in {
                    ("CRAFT", "OBSERVED_CRAFT"), ("TABLE_CRAFT", "OBSERVED_TABLE_CRAFT")
                } and measured_effect(detail["operation"], detail["target"], result.evidence) is not None):
            detail = dict(detail, material_evidence=dict(scope=scope.key,
                          operation=detail["operation"], target=detail["target"]))
        if (cap.question_enabled and result.ref == ref and result.terminal_observed
                and scope is not None and scope == detail.get("_experience_scope")
                and "automatic_last_child_reason" not in detail):
            observed = (result.state_effect.after_sequence if result.state_effect is not None
                        else (result.evidence or {}).get("after"))
            if type(observed) is int and 0 < observed <= cap.perception.body_sequence:
                cap.will.note_terminal(detail["goal_id"], detail["operation"], result.outcome,
                                       ref.run_id, observed, cap.long_goal_scope())
        self._record(
            ref,
            "RUN_ENDED",
            dict(
                detail,
                outcome=result.outcome,
                reason=result.reason,
                after=cap.current(include_episode=True),
                after_sequence=cap.perception.sequence,
            ),
            memory_scope=combat_attribution or (scope if scope == detail.get("_experience_scope") else None),
        )

    async def _hunt(self, run, selected, epoch):
        """One selection owns one observed subject and fresh, settled child effects."""
        ref = run.ref
        p = self.capability.perception
        last = None
        rechecked_unissued = False
        no_effect_episode = True
        run.detail["automatic_hunt_scope"] = selected.hunt_scope
        schema = self.capability.exploration
        appraisal = schema.appraisal if schema is not None else None
        subject = selected.hunt_subject
        combat_before = appraisal.combat_signature(subject) if appraisal is not None else None
        subject_before = appraisal.attempt_context(subject) if appraisal is not None else None

        def reassessment():
            # A changed risk estimate is a new judgment opportunity, not a
            # physical veto or a retreat command. Call only at a proven
            # boundary; never cancel an issued child on this basis.
            if (appraisal is None or p.body_epoch != epoch or run.ending
                    or self.cognition.stop.is_set()
                    or getattr(self.action.world, "physical_authority_held", False) is True):
                return False
            witness = appraisal.attempt_context(subject)
            if (subject_before is None or witness is None or subject_before[:4] != witness[:4]
                    or subject_before[4][0] != witness[4][0]):
                return False  # A different World/body/incarnation is not deteriorated evidence.
            after = appraisal.combat_signature(subject)
            if not appraisal.combat_deteriorated(combat_before, after):
                return False
            run.detail["combat_reappraisal"] = dict(before=combat_before, after=after,
                                                      observed_sequence=p.body_sequence)
            return True

        def terminal(reason, outcome=None):
            # A parent AUTOMATIC Run records the episode, not an extra hit,
            # kill, drop, arrival, or acquisition effect.
            if last is not None:
                run.detail["automatic_last_child_reason"] = last.reason
                run.detail["automatic_last_child_outcome"] = last.outcome
            if selected.skill.operation == "MOVE" and reason in {"STALE_BINDING", "STALE_TARGET",
                    "AUTOMATIC_SUBJECT_OR_MOTIVE_UNAVAILABLE", "AUTOMATIC_CHILD_ENDED"} | ROUTE_START_REFUSALS:
                trace.emit("world.move_denial", ref=ref, phase="AUTOMATIC_PARENT_TERMINAL",
                           reason=reason, child_run_id=last.ref.run_id if last is not None else None,
                           seq=p.body_sequence)
            return Result(ref, outcome, reason, evidence=last.evidence if last is not None
                          and outcome is None and reason in ROUTE_START_REFUSALS else None)

        # Each successful hit or actual arrival may justify another fresh
        # operation, never a replay of the same request. Bound a single Run.
        for _ in range(16):
            if run.ending or self.cognition.stop.is_set() or p.body_epoch != epoch:
                return terminal("AUTOMATIC_STOPPED")
            current = self.current_hunt(selected)
            if current is None:
                return terminal("AUTOMATIC_SUBJECT_OR_MOTIVE_UNAVAILABLE") if last else terminal("STALE_BINDING")
            skill = current.skill
            if last is not None and (last.reason == "DESTINATION_ARRIVED" and skill.operation == "MOVE"
                    and current.approach.place.cell == last.evidence.get("tracked_destination")):
                # Arrival without a new attack offer or a changed observed
                # destination is not a reason to reissue the same movement.
                return terminal("AUTOMATIC_NO_FURTHER_APPROACH")
            if active_target(self.active(), skill, exclude_run_id=ref.run_id):
                return Result(ref, None, "TARGET_INVALID_OR_DUPLICATE")
            child_ref = self._ref()
            detail = self._detail(child_ref, skill, selected.goal_id, "AUTOMATIC")
            detail["parent_run_id"] = ref.run_id
            self._record(child_ref, "RUN_STARTED", detail)
            run.detail["bound_target"] = skill.target
            attempt = (subject_move_witness(self.capability, skill.target)
                       if skill.operation == "MOVE" and skill.target.startswith("subject:") else None)
            if attempt is not None:
                detail["move_attempt"] = attempt
            run.action_started = True
            # The selected automatic parent authorizes only this matched
            # child. Capture its actual current purpose and retain once.
            child_strategy = self.capability.move_strategy(current)
            child_result = Result(child_ref, "UNKNOWN", "CANCELLED_AFTER_DISPATCH")
            try:
                child_result = await self._act_owned(run, skill, child_ref)
            except asyncio.CancelledError:
                raise
            except Exception:
                child_result = Result(child_ref, "UNKNOWN", "ACTION_ERROR")
                raise
            finally:
                assessment = self.capability.purpose_assessment(child_strategy, child_result, candidate=current)
                progress = assessment.progress
                if assessment.coverage_revision_gain is not None:
                    detail["coverage_revision_gain"] = assessment.coverage_revision_gain
                if progress:
                    detail["purpose_progress"] = list(progress)
                    detail["motive_refs"] = list(current.motive_refs)
                self._end(child_ref, detail, child_result)
                self.capability.completed_move(child_strategy, child_result, candidate=current, assessment=assessment)
                run.detail["automatic_last_child_reason"] = child_result.reason
                run.detail["automatic_last_child_outcome"] = child_result.outcome
            last = child_result
            no_effect_episode &= (last.outcome is None and last.reason in {"STALE_BINDING", "STALE_TARGET"} | ROUTE_START_REFUSALS)
            if last.reason == "BUSY":
                self._watch_busy(skill.operation, last.issued_sequence)
            if (last.outcome is None and last.reason in {"STALE_BINDING", "STALE_TARGET"}
                    and reassessment()):
                return terminal("AUTOMATIC_REAPPRAISAL")
            if (last.outcome is None and last.reason in {"STALE_BINDING", "STALE_TARGET"}
                    and not rechecked_unissued and not self.cognition.stop.is_set() and not run.ending
                    and getattr(self.action.world, "physical_authority_held", False) is not True):
                replacement = self.current_hunt(selected)
                # A definite unissued step can legitimately become a
                # different step towards the same selected animal (e.g.
                # it left hit range while the Body was pacing). Never
                # replay an attempted, unknown or unchanged physical step.
                refused_at = (last.evidence or {}).get("attack_refused_sequence")
                # A different qualified child, or positively lost-then-renewed
                # ATTACK qualification, is new work. A sequence change alone
                # cannot reopen the same failed hit.
                if replacement is not None and (
                    replacement.skill.operation != skill.operation or (
                        current.approach is not None and replacement.approach is not None
                        and current.approach.place.cell != replacement.approach.place.cell
                    ) or (skill.operation == "ATTACK" and type(refused_at) is int
                          and p.body_sequence > refused_at and attack_available(p, skill.target))
                ):
                    rechecked_unissued = True
                    continue
            if (last.outcome, last.reason) not in {
                ("SUCCESS", "OBSERVED_HIT"), ("SUCCESS", "DESTINATION_ARRIVED")
            } or last.evidence is None or last.evidence.get("after", -1) <= last.issued_sequence:
                if last.reason in {"HOLD", "BUSY"}:
                    return terminal(last.reason, last.outcome)
                if (no_effect_episode and last.reason in {"STALE_TARGET"} | ROUTE_START_REFUSALS and attempt is not None
                        and selected.skill.operation == "MOVE"):
                    # The complete parent episode is positively unissued.
                    # Do not hide its child's no-effect reason from Context;
                    # the very same new observation rule can renew this MOVE.
                    run.detail["move_attempt"] = attempt
                    return terminal(last.reason)
                return terminal("AUTOMATIC_CHILD_ENDED", last.outcome if last.outcome != "SUCCESS" else "UNKNOWN")
            if run.ending or self.cognition.stop.is_set():
                return terminal("AUTOMATIC_STOPPED")
            if last.terminal_observed and reassessment():
                return terminal("AUTOMATIC_REAPPRAISAL")
            rechecked_unissued = False
        return terminal("AUTOMATIC_ACTION_LIMIT")

    async def _escape(self, run, selected, epoch):
        """One retreat intention owns bounded, separately attested MOVE children."""
        cap, p = self.capability, self.capability.perception
        scope, initial_subject = selected.retreat_scope
        ref = run.ref
        run.detail["automatic_escape_scope"] = selected.retreat_scope
        last = None
        current = selected
        visited = set()
        # The original incarnation belongs to the first physical choice.
        # Subsequent children execute the same parent purpose against the
        # currently witnessed dangers. A new nearest subject isn't success.
        avoid_heading = None
        initial_water = p.get("BodyInWater").state.value
        stance_pending = False
        has_physical_child = False
        initial_waiting = run.escape_waiting

        def stopped():
            return (run.ending or self.cognition.stop.is_set()
                    or epoch != p.body_epoch or not p.body_available
                    or p.body_frame is None or p.body_frame.subject_scope not in (None, scope[3]))

        def changed_context():
            return (p.get("AtShelter").state.value == 1
                    or (initial_water != 1 and p.get("BodyInWater").frame is p.body_frame
                        and p.get("BodyInWater").state.value == 1))

        def terminal(reason, outcome=None):
            # A parent is an episode, not a second physical arrival.
            if last is not None:
                run.detail["automatic_last_child_reason"] = last.reason
                run.detail["automatic_last_child_outcome"] = last.outcome
            return Result(ref, outcome, reason)

        def distance_change(before, after):
            # Compare the same independently observed incarnation, never
            # two unrelated nearest subjects or an inferred MOVE arrival.
            if (before is None or after is None or after["sequence"] <= before["sequence"]
                    or not all(type(v) in (int, float)
                               for v in (before["distance"], after["distance"]))):
                return None
            return after["distance"] - before["distance"]

        def deteriorated(before, after):
            delta = distance_change(before, after)
            # A real loss of health without a gain in distance warrants a
            # different L1 purpose, rather than committing to a failing one.
            return (delta is not None and delta <= 0
                    and all(type(v) in (int, float) for v in (before["health"], after["health"]))
                    and after["health"] < before["health"])

        def current_choice(candidate):
            return (self.automatic_escape(candidate) and candidate.retreat_scope[0] == scope
                    and candidate.goal_id == selected.goal_id and cap.retreat_still_current(candidate))

        async def wait_fresh(after_sequence, *, ordinary=False, deadline=None):
            """Wait for actual current Body evidence within the existing wait bound."""
            def positive(frame):
                return (frame is not None and p.body_frame is frame and frame.sequence > after_sequence
                        and (not ordinary or frame.native_probe is None))
            fresh = asyncio.Event()
            def observed(frame):
                if positive(frame) or stopped() or changed_context() or cap.danger_clear():
                    fresh.set()
            unsubscribe = p.subscribe_frames(observed)
            wait_frame = wait_stop = None
            run.escape_wait = fresh
            try:
                if run.reflex_pause is not None:
                    return False
                if positive(p.body_frame):
                    return True
                wait_frame = asyncio.create_task(fresh.wait())
                wait_stop = asyncio.create_task(self.cognition.stop.wait())
                timeout = 2 if deadline is None else max(0., deadline - asyncio.get_running_loop().time())
                done, _ = await asyncio.wait((wait_frame, wait_stop), timeout=timeout,
                                             return_when=asyncio.FIRST_COMPLETED)
                return wait_frame in done and positive(p.body_frame)
            finally:
                run.escape_wait = None
                unsubscribe()
                for task in (wait_frame, wait_stop):
                    if task is not None and not task.done():
                        task.cancel()
                await asyncio.gather(*(t for t in (wait_frame, wait_stop) if t is not None),
                                     return_exceptions=True)

        def rebind(rebind_parent):
            nonlocal avoid_heading, initial_waiting
            if not rebind_parent:
                physical = self.current_retreat_choice(selected)
                if (physical is not None and not
                        (stance_pending and physical.move_intent is not None
                         and physical.move_intent.reason == "STANCE")):
                    return physical, None
                # Initial choice must retain the original danger and direction.
                # Only after an observed temporary loss can a separately
                # qualified *new* grant replace a moved Body's old token.
                release = getattr(self.action.world, "confirmed_available", None)
                if (initial_waiting and callable(release)
                        and release("MOVE", p.self_id, p.session_id) is True
                        and cap.retreat_still_current(selected)):
                    rows = (cap.qualify_candidate(c) for c in cap.retreat_candidates(selected=selected)
                            if c.move_intent is None and current_choice(c)
                            and selected.same_retreat_direction(c))
                    physical = next((c for c in rows if c is not None), None)
                    if physical is not None:
                        return physical, None
                if not self.escape_waitable(selected, initial=True):
                    return None, "AUTOMATIC_ESCAPE_NO_ROUTE"
                initial_waiting = True
                return None, None
            sample = p.body_frame
            if (avoid_heading is not None and sample is not None
                    and sample.subject_scope == scope[3]
                    and sample.nearby_subjects_complete is True
                    and sample.nearby_subjects is not None
                    and not any((r.entity_id, r.born_seq, r.kind) == avoid_heading.retreat_scope[1]
                                for r in sample.nearby_subjects)):
                avoid_heading = None
            rows = (cap.qualify_candidate(c) for c in cap.retreat_candidates()
                    if current_choice(c) and c.move_intent is None)
            qualified = tuple(c for c in rows if c is not None)
            cell = (tuple(math.floor(v) for v in sample.subject_origin)
                    if sample is not None and sample.subject_origin is not None else None)

            def alternative(c):
                return ((cell, c.retreat_heading) not in visited
                        and (avoid_heading is None or not avoid_heading.same_retreat_direction(c)))

            choice = next((c for c in qualified if alternative(c)), None)
            if choice is None:
                probes = (cap.qualify_candidate(c) for c in cap.retreat_candidates()
                          if c.move_intent is not None and current_choice(c)
                          and not (stance_pending and c.move_intent.reason == "STANCE"))
                choice = next((c for c in probes if c is not None and alternative(c)), None)
            if choice is None and avoid_heading is not None:
                return None, "AUTOMATIC_REAPPRAISAL"
            if choice is None and qualified:
                return None, "AUTOMATIC_ESCAPE_NO_PROGRESS"
            return choice, None

        for index in range(16):
            if stopped():
                return terminal("AUTOMATIC_STOPPED")
            if getattr(self.action.world, "physical_authority_held", False) is True:
                return terminal("HOLD", "UNKNOWN")
            # A read-only stance refusal is not passage or a completed fight/
            # flight turn. The initial selected danger remains the first
            # physical child's anchor until an actual physical child begins.
            rebind_parent = bool(index) and (has_physical_child or not stance_pending)
            if run.reflex_pause is not None:
                before_pause = p.body_sequence
                if not await self._yield_escape_to_reflex(run):
                    return terminal("HOLD", "UNKNOWN") if getattr(
                        self.action.world, "physical_authority_held", False) is True else terminal(
                        "AUTOMATIC_ESCAPE_CONTEXT_CHANGED")
                if getattr(self.action.world, "physical_authority_held", False) is True:
                    return terminal("HOLD", "UNKNOWN")
                if stopped():
                    return terminal("AUTOMATIC_STOPPED")
                fresh = await wait_fresh(before_pause, ordinary=True)
                if run.reflex_pause is not None:
                    continue
                if not fresh or stopped():
                    return terminal("AUTOMATIC_STOPPED" if stopped() else "AUTOMATIC_ESCAPE_CONTEXT_CHANGED")
                rebind_parent = True
            if cap.danger_clear():
                return terminal("AUTOMATIC_ESCAPE_CLEAR")
            current_scope = cap.retreat_scope()
            if (changed_context() or not cap.witnessed_danger() or current_scope is None
                    or current_scope[0] != scope
                    or (not rebind_parent and not any((r.entity_id, r.born_seq, r.kind) == initial_subject
                                              for r in cap.exploration.danger_subjects))):
                # Unknown, shelter/water changes or a new body context need
                # a decision, not another physical attempt. The first child
                # still requires the original selected observed incarnation.
                return terminal("AUTOMATIC_ESCAPE_CONTEXT_CHANGED")
            current, reason = rebind(rebind_parent)
            # The parent may outlive a temporary loss of the *current*
            # grant, but only inside the existing short observation window.
            # No blind retries of a direction or repeated L1 calls.
            deadline = asyncio.get_running_loop().time() + 2
            while current is None or not p.operation_ready("MOVE"):
                if reason is not None:
                    return terminal(reason)
                if run.reflex_pause is not None:
                    break
                if not self.escape_waitable(selected, initial=not rebind_parent):
                    return terminal("AUTOMATIC_ESCAPE_NO_ROUTE")
                if not await wait_fresh(p.body_sequence, ordinary=True, deadline=deadline):
                    if run.reflex_pause is not None:
                        break
                    if getattr(self.action.world, "physical_authority_held", False) is True:
                        return terminal("HOLD", "UNKNOWN")
                    return terminal("AUTOMATIC_STOPPED" if stopped() else "AUTOMATIC_ESCAPE_NO_ROUTE")
                if stopped():
                    return terminal("AUTOMATIC_STOPPED")
                if getattr(self.action.world, "physical_authority_held", False) is True:
                    return terminal("HOLD", "UNKNOWN")
                if cap.danger_clear():
                    return terminal("AUTOMATIC_ESCAPE_CLEAR")
                if changed_context() or not cap.witnessed_danger():
                    return terminal("AUTOMATIC_ESCAPE_CONTEXT_CHANGED")
                current, reason = rebind(rebind_parent)
            if run.reflex_pause is not None:
                continue
            stance_pending = False
            if active_target(self.active(), current.skill, exclude_run_id=ref.run_id):
                return terminal("TARGET_INVALID_OR_DUPLICATE")
            child_ref = self._ref()
            detail = self._detail(child_ref, replace(current.skill, profile="DIRECT"),
                                  selected.goal_id, "AUTOMATIC")
            detail["parent_run_id"] = ref.run_id
            self._record(child_ref, "RUN_STARTED", detail)
            child_result = Result(child_ref, None, "STALE_BINDING")
            strategy = None
            before = after = None
            key = None
            subject = current.retreat_scope[1]
            try:
                if current.move_intent is not None:
                    if not cap.admit_move_intent(current):
                        child_result = Result(child_ref, None, "MOVE_INTENT_STALE")
                        return terminal(child_result.reason)
                    run.intent_reading = True
                    try:
                        rebound = await self.action.resolve_move_intent(current, child_ref, current=lambda: (
                            not stopped() and not changed_context() and run.reflex_pause is None
                            and cap.move_intent_current_scope(current)))
                    finally:
                        run.intent_reading = False
                    if isinstance(rebound, Result):
                        child_result = rebound
                        cap.finish_move_intent(current, rebound.reason)
                        if rebound.reason == "BUSY":
                            self._watch_busy("MOVE", rebound.issued_sequence)
                        if run.reflex_pause is None:
                            if (rebound.reason == "MOVE_INTENT_STANCE" and rebound.outcome is None
                                    and self.escape_waitable(selected)):
                                stance_pending = True  # This read definitely sent no effect.
                                initial_waiting = True
                            else:
                                return terminal(rebound.reason, rebound.outcome)
                    else:
                        current = rebound
                        detail["bound_target"] = current.skill.target
                if run.reflex_pause is None and not stance_pending:
                    if stopped() or cap.pause_before_dispatch(current):
                        return terminal("AUTOMATIC_STOPPED")
                    if changed_context():
                        return terminal("AUTOMATIC_ESCAPE_CONTEXT_CHANGED")
                    current = self.current_move(current) if self.refreshable_move(current) else current
                    if current is None or not cap.retreat_still_current(current):
                        return terminal("STALE_BINDING")
                    frame = p.body_frame
                    origin = frame.subject_origin if frame is not None else None
                    if origin is None:
                        return terminal("AUTOMATIC_ESCAPE_CONTEXT_CHANGED")
                    key = (tuple(math.floor(v) for v in origin), current.retreat_heading)
                    if key in visited:
                        return terminal("AUTOMATIC_ESCAPE_NO_PROGRESS")
                    visited.add(key)
                    before = self._retreat_observation(frame, subject)
                    strategy = cap.move_strategy(current)
                    detail["target"] = current.skill.target
                    run.detail["bound_target"] = current.skill.target
                    run.action_started = True
                    has_physical_child = True
                    run.escape_child, run.escape_before = current, before
                    child_result = Result(child_ref, "UNKNOWN", "CANCELLED_AFTER_DISPATCH")
                    child_result = await self._act_owned(run, replace(current.skill, profile="DIRECT"),
                        child_ref, retreat=True,
                        inspection_current=lambda: (not stopped() and not changed_context()
                                                    and run.reflex_pause is None
                                                    and cap.retreat_still_current(current)))
            except asyncio.CancelledError:
                raise
            except Exception:
                child_result = Result(child_ref, "UNKNOWN", "ACTION_ERROR")
                raise
            finally:
                run.escape_child = run.escape_before = None
                if current is not None:
                    after_frame = child_result.settled_frame or cap.frontier_terminal(child_result)
                    after = self._retreat_observation(after_frame, subject)
                    if (before is not None and after is not None and child_result.terminal_observed
                            and after["sequence"] > before["sequence"]
                            and not stopped() and after_frame.subject_scope == scope[3]):
                        detail["retreat_observation"] = dict(subject=list(subject), before=before, after=after)
                    assessment = cap.purpose_assessment(strategy, child_result, candidate=current)
                    progress = assessment.progress
                    if assessment.coverage_revision_gain is not None:
                        detail["coverage_revision_gain"] = assessment.coverage_revision_gain
                    if progress:
                        detail["purpose_progress"] = list(progress)
                        detail["motive_refs"] = list(current.motive_refs)
                    cap.completed_move(strategy, child_result, candidate=current, assessment=assessment)
                    cap.completed_frontier(current, child_result, strategy=strategy, assessment=assessment)
                self._end(child_ref, detail, child_result)
            last = child_result
            if last.reason == "BUSY":
                self._watch_busy("MOVE", last.issued_sequence)
            if last.reason in {"HOLD", "BUSY"}:
                return terminal(last.reason, last.outcome)
            if run.reflex_pause is not None:
                # A cooperatively interrupted effect is not a failed route.
                # Never synthesize physical receipt evidence, and never use
                # its previous grant again. Next iteration first yields the
                # now-proven control slot, then rebinds from a fresh frame.
                if stopped() or getattr(self.action.world, "physical_authority_held", False) is True:
                    return terminal("HOLD", "UNKNOWN") if getattr(
                        self.action.world, "physical_authority_held", False) is True else terminal("AUTOMATIC_STOPPED")
                if key is not None:
                    visited.discard(key)
                continue
            if stance_pending:
                continue  # Requalify, do not repeat a stance-unknown speculative read.
            evidence = last.evidence or {}
            settled = last.settled_frame or cap.frontier_terminal(last)
            settled_progress = last.terminal_observed and (last.outcome, last.reason) in {
                ("SUCCESS", "DESTINATION_ARRIVED"), ("SUCCESS", "OBSERVED_ARRIVAL"),
                ("SUCCESS", "OBSERVED_PROGRESS"), ("FAILED", "DESTINATION_BLOCKED"),
                ("FAILED", "DESTINATION_NO_PROGRESS"),
            }
            # A release without pose proves only that the old writer is gone.
            # Raw displacement is not movement evidence and cannot authorize
            # another child. Demand an independent new ordinary Body frame.
            released_unknown = (last.terminal_observed and last.outcome == "UNKNOWN"
                and last.reason == "DESTINATION_UNCONFIRMED"
                and evidence.get("move_stop_reason") == "POSE_UNCONFIRMED"
                and evidence.get("pose_confirmed") is False
                and evidence.get("control_released") is True
                and type(evidence.get("after")) is int
                and evidence["after"] > last.issued_sequence)
            if not settled_progress and not released_unknown:
                return terminal("AUTOMATIC_CHILD_ENDED", last.outcome if last.outcome != "SUCCESS" else "UNKNOWN")
            if stopped():
                return terminal("AUTOMATIC_STOPPED")
            if getattr(self.action.world, "physical_authority_held", False) is True:
                return terminal("HOLD", "UNKNOWN")
            if settled_progress and cap.danger_clear():
                return terminal("AUTOMATIC_ESCAPE_CLEAR")
            if settled_progress:
                if deteriorated(before, after):
                    return terminal("AUTOMATIC_REAPPRAISAL")
                delta = distance_change(before, after)
                avoid_heading = current if delta is not None and delta < -1e-3 else None
            if settled_progress and (
                    settled is None or settled.subject_origin is None
                    or settled.sequence <= last.issued_sequence
                    or settled.subject_scope != scope[3]
                    or math.dist(origin, settled.subject_origin) <= 1e-3):
                return terminal("AUTOMATIC_ESCAPE_NO_PROGRESS")
            # A settled frontier frame intentionally has no walking grant.
            # On a released-but-unlocated stop, the receipt frame is not a
            # pose either. In both cases wait for one new ordinary sample,
            # not for favorable conditions or a new physical request.
            after_sequence = settled.sequence if settled_progress else evidence["after"]
            deadline = asyncio.get_running_loop().time() + 2
            if not await wait_fresh(after_sequence, ordinary=True, deadline=deadline):
                if run.reflex_pause is not None:
                    continue
                return terminal("AUTOMATIC_STOPPED" if stopped() else "AUTOMATIC_ESCAPE_CONTEXT_CHANGED")
            if stopped():
                return terminal("AUTOMATIC_STOPPED")
            if getattr(self.action.world, "physical_authority_held", False) is True:
                return terminal("HOLD", "UNKNOWN")
            if released_unknown:
                frame = p.body_frame
                def located(sample):
                    return (sample is not None and sample.sequence > after_sequence
                            and sample.subject_scope == scope[3] and sample.subject_origin is not None
                            and math.dist(origin, sample.subject_origin) > 1e-3)
                while not located(frame) and self.escape_waitable(selected):
                    if not await wait_fresh(p.body_sequence, ordinary=True, deadline=deadline):
                        break
                    if stopped() or changed_context():
                        return terminal("AUTOMATIC_STOPPED" if stopped() else "AUTOMATIC_ESCAPE_CONTEXT_CHANGED")
                    frame = p.body_frame
                if run.reflex_pause is not None:
                    continue
                if getattr(self.action.world, "physical_authority_held", False) is True:
                    return terminal("HOLD", "UNKNOWN")
                if cap.danger_clear():
                    return terminal("AUTOMATIC_ESCAPE_CLEAR")
                if not located(frame):
                    return terminal("AUTOMATIC_CHILD_ENDED", "UNKNOWN")
                # Use the new location only to choose current future work.
                # The earlier child remains UNKNOWN; no retroactive arrival.
                after = self._retreat_observation(frame, subject)
            if cap.danger_clear():
                return terminal("AUTOMATIC_ESCAPE_CLEAR")
            if released_unknown:
                if deteriorated(before, after):
                    return terminal("AUTOMATIC_REAPPRAISAL")
                delta = distance_change(before, after)
                avoid_heading = current if delta is not None and delta < -1e-3 else None
        return terminal("AUTOMATIC_ACTION_LIMIT")

    def _terminal_choice_keys(self, previous):
        """The real fitted menu, not every prefilter binding or a new sequence."""
        choices = self.cognition.context.presentable()
        alternatives = tuple(c for c in choices if not (
            c.goal_id == previous.goal_id and (
                (c.question_opening, c.missing_target) == (previous.question_opening, previous.missing_target)
                if previous.question_opening is not None and c.question_opening is not None
                else c.same_retry_target(previous)
            )
        ))
        # A Question opening is the existing observation/NeedEpisode identity,
        # not the latest perception sequence or a change in priority.
        return {(key, c.question_opening) for key, c in zip(
            self.cognition.decision_choices(alternatives), alternatives, strict=True,
        )}

    async def _execute(self, run, candidate):
        run.entered = True
        ref, skill = run.ref, candidate.skill
        epoch = self.capability.perception.body_epoch
        result = Result(ref, None, "CANCELLED")
        child = strategy = retreat_before = effect_motive = None
        try:
            if run.ending or self.cognition.stop.is_set():
                return
            if run.speech is not None:
                if run.speech.talk is not None:
                    result = await self._execute_talk(run, candidate, epoch)
                    return
                async with self.recognition:
                    reply = await self.cognition.reply(
                        run.speech, ref, candidate=candidate, on_unfit=run.reject_think_input,
                    )
                    if self.cognition.stop.is_set() or run.cancel_requested:
                        return
                    if reply is None:
                        result = (
                            Result(ref, None, run.think_input_failure) if run.think_input_failure
                            else Result(ref, "FAILED", "NO_CHAT_REPLY")
                        )
                        return
                    if reply.source.ref != ref or reply.source.binding != run.speech:
                        result = Result(ref, "UNKNOWN", "UNMATCHED_THINK")
                        return
                    self._apply_understanding(run, reply)
                    self._apply_dialogue_claim(run, reply)
                # Cognitive delivery is complete; the still-active Run owns its receipt.
                # The WorldBody adapter owns transport ordering for independent sends.
                if self.cognition.stop.is_set() or run.cancel_requested:
                    return
                def dispatch_chat():
                    run.action_started = True
                    run.detail["chat_delivery_started"] = True

                result = await self.action.communicate(
                    run.speech, reply.text, ref, on_dispatch=dispatch_chat,
                    expression=reply.shared_utterance.expression if reply.shared_utterance else None,
                )
                # Only an independently matched successful Body receipt may
                # create a self-authored dialogue history entry. A generated
                # reply, rejected dispatch, timeout or unmatched receipt cannot.
                speech = run.speech.speech
                disclosed = self.cognition.context.disclosure
                if (disclosed is not None and result.outcome == "SUCCESS"
                        and result.reason in ("CHAT_SENT", "CHAT_PLAYED")
                        and isinstance(speech, Speech) and speech.speaker is not None and speech.route is not None):
                    payload = dict(target=speech.speaker, route=speech.route, speech_sequence=speech.sequence,
                                   text=reply.text, request_id=ref.request_id)
                    if disclosed.relationship_scope == speech.route:
                        payload["relationship"] = True
                    self.continuity.record(ref.session_id, "SPEECH_SENT", "Execution", payload)
                return
            if candidate.question_opening is not None:
                async with self.recognition:
                    result = await self._question(run, candidate)
                return
            if skill.skill_id == "IMAGINE":
                async with self.recognition:
                    result = await self._imagine(run, candidate)
                return
            if skill.skill_id == "DREAM":
                async with self.recognition:
                    result = await self._dream(run, candidate)
                return
            if candidate.hunt_subject is not None:
                result = await self._hunt(run, candidate, epoch)
                return
            if self.automatic_escape(candidate):
                result = await self._escape(run, candidate, epoch)
                return
            if skill.profile == "ROUTINE":
                async with self.recognition:
                    pick_ref = self._ref()
                    pick_detail = self._detail(
                        pick_ref,
                        replace(skill, skill_id="PICK", profile="SELECT"),
                        candidate.goal_id,
                        "PICK",
                    )
                    pick_detail["parent_run_id"] = ref.run_id
                    self._record(pick_ref, "RUN_STARTED", pick_detail)
                    picked = None
                    pick_reason = "NO_TARGET_SELECTED"
                    try:
                        picked = await self.cognition.decide(pick=candidate)
                    except asyncio.CancelledError:
                        pick_reason = "CANCELLED"
                        raise
                    except Exception:
                        pick_reason = "SELECT_ERROR"
                        raise
                    finally:
                        selected = picked is not None and picked[1] is not None
                        if selected:
                            pick_detail["selected_target"] = picked[1].skill.target
                        elif picked is not None:
                            # A valid explicit DEFER is a decision, not a rejected binding.
                            pick_reason = "PICK_DEFERRED"
                        self._end(
                            pick_ref,
                            pick_detail,
                            Result(
                                pick_ref,
                                "SUCCESS" if selected else None,
                                "SELECTED_TARGET" if selected else pick_reason,
                            ),
                        )
                    if picked is not None:
                        self.cognition.latest["run_id"] = pick_ref.run_id
                        trace.emit("execution.pick", decision_id=self.cognition.latest.get("decision_id"),
                                   ref=pick_ref, parent_run_id=ref.run_id,
                                   selected_target=picked[1].skill.target if picked[1] else None)
                    if picked is None or picked[1] is None:
                        result = Result(ref, None, pick_reason)
                        return
                    choice_id, concrete = picked
                    skill = concrete.skill
                    if skill not in self.capability.foods() or active_target(
                        self.active(), skill, exclude_run_id=ref.run_id
                    ):
                        result = Result(ref, None, "TARGET_INVALID_OR_DUPLICATE")
                        return
                    child_ref = self._ref()
                    child = self._detail(child_ref, skill, candidate.goal_id, choice_id)
                    child["parent_run_id"] = ref.run_id
                    run.detail["bound_target"] = skill.target
                    self._record(child_ref, "RUN_STARTED", child)
                    self.cognition.latest["applied_run_id"] = child_ref.run_id
                    trace.emit("execution.apply", decision_id=self.cognition.latest.get("decision_id"),
                               ref=child_ref, skill=skill.skill_id, operation=skill.operation,
                               target=skill.target, parent_run_id=ref.run_id)
            else:
                child_ref = ref
            if self.cognition.stop.is_set() or run.ending:
                return
            if candidate.move_intent is not None:
                if not self.capability.admit_move_intent(candidate):
                    result = Result(ref, None, "MOVE_INTENT_STALE")
                    return
                run.intent_reading = True
                try:
                    rebound = await self.action.resolve_move_intent(candidate, ref, current=lambda: (
                        not self.cognition.stop.is_set() and not run.ending
                        and self.capability.move_intent_current_scope(candidate)
                    ))
                finally:
                    run.intent_reading = False
                if isinstance(rebound, Result):
                    result = rebound
                    self.capability.finish_move_intent(candidate, result.reason)
                    if result.reason == "BUSY":
                        self._watch_busy(skill.operation, result.issued_sequence)
                    return
                candidate = self.rebind_motive_refs(candidate, rebound,
                    tuple(self.capability.candidates(goal_limit=None, all_motives=True)))
                skill = candidate.skill
                run.detail["bound_target"] = skill.target
            if self.capability.pause_before_dispatch(candidate):
                result = Result(ref, None, "THREAT_PAUSED_BEFORE_DISPATCH")
                return
            if self.refreshable_move(candidate):
                rebound = self.current_move(candidate)
                if (rebound is None or candidate.action_motive == RETREAT_MOTIVE
                        and self.cognition.context.blocked(skill.operation)):
                    recheck = self._move_recheck_detail(candidate)
                    recheck["selected_sequence"] = run.detail.get("before_sequence")
                    run.detail["move_recheck"] = recheck
                    trace.emit("world.move_denial", ref=ref, phase="EXECUTION_REBIND",
                               reason="NO_CURRENT_REBOUND", seq=self.capability.perception.body_sequence,
                               **recheck)
                    result = Result(ref, None, "STALE_BINDING")
                    return
                candidate, skill = rebound, rebound.skill
                run.detail["bound_target"] = skill.target
            if candidate.goal_id == COMBAT_GOAL and skill.operation == "ATTACK" and (
                skill not in self.capability.defensive_attacks()
            ):
                result = Result(ref, None, "STALE_BINDING")
                return
            if candidate.approach is not None and (
                self.capability.threat_active()
                or candidate.approach != approach_opening(self.capability.perception, candidate.skill.target,
                                                           self.capability.danger_override())
            ):
                recheck = self._move_recheck_detail(candidate)
                recheck["recheck_reason"] = ("APPROACH_DANGER_CURRENT" if self.capability.threat_active()
                                              else "APPROACH_BINDING_CHANGED")
                run.detail["move_recheck"] = recheck
                trace.emit("world.move_denial", ref=ref, phase="EXECUTION_REBIND",
                           reason="APPROACH_OR_THREAT_CHANGED", seq=self.capability.perception.body_sequence,
                           **recheck)
                result = Result(ref, None, "STALE_BINDING")
                return
            if candidate.frontier is not None:
                # Keep L1's same goal and direction, but associate the
                # run with the actual current route evidence at dispatch.
                area = self.capability.area
                current = next((attempt for attempt in area.move_attempts(self.capability.perception.body_frame)
                                if (attempt.scope, attempt.cell, attempt.heading) == (
                                    candidate.frontier.scope, candidate.frontier.cell, candidate.frontier.heading
                                )), None) if area is not None else None
                if current is None or (
                    current.scope, current.cell, current.heading
                ) != (candidate.frontier.scope, candidate.frontier.cell, candidate.frontier.heading):
                    recheck = self._move_recheck_detail(candidate)
                    recheck["recheck_reason"] = "FRONTIER_ATTEMPT_CHANGED"
                    run.detail["move_recheck"] = recheck
                    trace.emit("world.move_denial", ref=ref, phase="EXECUTION_REBIND",
                               reason="FRONTIER_ATTEMPT_CHANGED", seq=self.capability.perception.body_sequence,
                               **recheck)
                    result = Result(ref, None, "STALE_BINDING")
                    return
                candidate = replace(candidate, frontier=current,
                                    frontier_revisit=area.visited(current) or not area.expected_gain(current))
            strategy = self.capability.move_strategy(candidate)
            if skill.operation in {"DIG", "PLACE"}:
                effect_motive = self.capability.effect_motive(candidate)
            if skill.operation == "MOVE" and skill.target.startswith("subject:"):
                witness = subject_move_witness(self.capability, skill.target)
                if witness is not None:
                    run.detail["move_attempt"] = witness
            run.action_started = True
            if candidate.retreat_scope is not None:
                retreat_before = self._retreat_observation(
                    self.capability.perception.body_frame, candidate.retreat_scope[1])
            if skill.operation == "SLEEP":
                self.capability.begin_sleep_review(ref, skill.target)
            retreat = candidate.action_motive == RETREAT_MOTIVE
            if candidate.inspection is None and not retreat:
                result = await self._act_owned(run, skill, child_ref, **(
                    {'experiment': candidate.experiment} if candidate.experiment is not None else {}))
            else:
                def inspection_current():
                    return (
                        not self.cognition.stop.is_set() and not run.ending
                        and (self.capability.retreat_still_current(candidate)
                             if retreat and candidate.retreat_heading is not None
                             else self.available(candidate))
                    )

                result = await self._act_owned(run, skill, child_ref, inspection_current=inspection_current, retreat=retreat)
            if run.cancel_requested and not (
                result.terminal_observed
                or (result.outcome == "UNKNOWN" and result.reason == "EFFECT_AUTHORITY_RELEASED")
                or (result.outcome is None and result.reason in {"STOPPING_BEFORE_START", "STALE_TARGET"} | ROUTE_START_REFUSALS)
            ):
                # A concurrent cancellation cannot erase an independently
                # corroborated terminal or the Body's positive no-effect refusal.
                # Uncorroborated attempted effects stay unknown.
                result = Result(ref, "UNKNOWN", "CANCELLED_AFTER_DISPATCH")
            if result.reason == "BUSY":
                self._watch_busy(skill.operation, result.issued_sequence)
            if result.reason == "HOLD" and skill.operation in (CREATE_OPERATIONS | EQUIPMENT_OPERATIONS | MENU_OPERATIONS):
                family = (CREATE_OPERATIONS if skill.operation in CREATE_OPERATIONS else
                          EQUIPMENT_OPERATIONS if skill.operation in EQUIPMENT_OPERATIONS else MENU_OPERATIONS)
                for operation in family:
                    self._watch_busy(operation, result.issued_sequence, observed_release=False)
        except asyncio.CancelledError:
            if run.action_started:
                reason = "AUTOMATIC_CHILD_UNCONFIRMED" if candidate.hunt_subject is not None else "CANCELLED_AFTER_DISPATCH"
                result = Result(ref, "UNKNOWN", reason)
        except Exception:
            reason = "AUTOMATIC_CHILD_ERROR" if candidate.hunt_subject is not None else "ACTION_ERROR"
            result = Result(ref, "UNKNOWN", reason)
            raise
        finally:
            if skill.operation == "SLEEP" and self.capability.finish_sleep_review(
                ref, observed_wake=(result.outcome, result.reason) == ("SUCCESS", "OBSERVED_SLEEP"),
            ):
                self._cancel_invalid_sleep_dreams()
            if child is not None:
                self._end(child_ref, child, result)
            if run.speech is not None:
                run.detail.setdefault("chat_delivery_started", False)
                decline = getattr(self.action.world, "decline_chat", None)
                if not run.detail["chat_delivery_started"] and callable(decline):
                    # The Body synchronously retires input authority and owns
                    # any wire completion. Mandatory Run cleanup must never
                    # await a renderer or be cancelled again during retirement.
                    try:
                        retired = decline(run.speech)
                    except Exception:
                        run.detail["chat_retirement_error"] = True
                    else:
                        if retired:
                            goal = self.capability.goals.get(candidate.goal_id)
                            if goal is not None and goal.speech == run.speech:
                                self.capability.goals.pop(candidate.goal_id)
            if (
                candidate.inspection is not None and result.terminal_observed
                and (result.outcome, result.reason) in {
                    ("SUCCESS", "OBSERVED_ARRIVAL"), ("SUCCESS", "OBSERVED_PROGRESS")
                }
                and epoch == self.capability.perception.body_epoch
            ):
                plan = candidate.inspection
                try:
                    verification = self.capability.memory.verify_inspection(
                        plan.question_id, plan.anchor, ref, result.settled_frame,
                        issued=result.issued_sequence, body_epoch=epoch,
                    )
                except sqlite3.Error:
                    run.detail["hypothesis_verification_rejected"] = True
                else:
                    if verification is not None:
                        run.detail["hypothesis_verification"] = verification
            if (candidate.experiment is not None and run.action_started
                    and (result.outcome in {"SUCCESS", "FAILED", "UNKNOWN"} and result.reason != "BUSY"
                         or result.reason == "PICKUP_UNCONFIRMED" and result.issued_sequence >= 0)):
                try:
                    witness = result.action_witness if result.ref == ref and result.terminal_observed else None
                    plan = candidate.experiment
                    probe = plan.probe
                    if probe.predicate == "ACTION_OBSERVED_OUTCOME":
                        # Action rechecked the exact current outcome probe and
                        # executed this Skill, not its earlier issued alias.
                        witness = observed_outcome(probe, result, ref, self.capability.motive_scope())
                        if witness is not None:
                            plan = replace(plan, prediction=replace(plan.prediction,
                                probe=replace(probe, target=skill.target)))
                    verification = self.capability.memory.verify_action_experiment(
                        plan, ref, witness, reason=result.reason,
                    )
                except sqlite3.Error:
                    run.detail["hypothesis_verification_rejected"] = True
                else:
                    if verification is not None:
                        run.detail["hypothesis_verification"] = verification
                self.capability.finish_action_experiment(candidate.experiment)
            # An unstarted or otherwise quiet terminal can free a real
            # ordinary choice without a new observation. Compare the fitted
            # menu while this Run still owns its slot, then after all normal
            # completion and positive readback handling. Do not replay it.
            think_attempted = run.detail.get("think_admitted", False) or result.outcome == "SUCCESS"
            cognitive_unstarted = (
                candidate.question_opening is not None or skill.skill_id == "IMAGINE"
            ) and not think_attempted
            quiet_terminal = (
                cognitive_unstarted or result.reason in {
                    "BUSY", "DREAM_NOT_STARTED", "PICK_DEFERRED", "THINK_INPUT_BUDGET",
                    "CHAT_INPUT_BUDGET", THINK_PRE_DISPATCH_TIMEOUT, THINK_REBUILD_DEADLINE,
                } or run.speech is not None and not run.detail.get("chat_delivery_started", False)
            )
            p = self.capability.perception
            terminal_scope = self.capability.motive_scope()
            prior_choices = self._terminal_choice_keys(candidate) if (
                quiet_terminal and not self.cognition.stop.is_set() and epoch == p.body_epoch
                and p.body_available
            ) else None
            # Movement arrival is a physical terminal, never proof of safety.
            # Record only observed distance to the same danger incarnation
            # and health; Threat itself remains driven by current perception.
            if (retreat_before is not None and result.terminal_observed
                    and result.ref == ref and epoch == p.body_epoch and p.body_available
                    and candidate.retreat_scope is not None
                    and candidate.retreat_scope[0] == terminal_scope):
                terminal = self.capability.frontier_terminal(result)
                after = self._retreat_observation(terminal, candidate.retreat_scope[1])
                if after is not None and after["sequence"] > retreat_before["sequence"]:
                    run.detail["retreat_observation"] = {
                        "subject": list(candidate.retreat_scope[1]),
                        "before": retreat_before, "after": after,
                    }
            assessment = self.capability.purpose_assessment(strategy, result, candidate=candidate)
            progress = assessment.progress
            if assessment.coverage_revision_gain is not None:
                run.detail["coverage_revision_gain"] = assessment.coverage_revision_gain
            if progress:
                run.detail["purpose_progress"] = list(progress)
                run.detail["motive_refs"] = list(candidate.motive_refs)
            if effect_motive is not None and result.state_effect is not None and result.ref == child_ref:
                effect = result.state_effect
                run.detail["observed_state_effect"] = dict(cell=list(effect.cell),
                    before=effect.before, after=effect.after, scope=list(effect.scope[3]),
                    before_sequence=effect.before_sequence, after_sequence=effect.after_sequence)
                if (pattern := self.capability.completed_effect(candidate, result, effect_motive)) is not None:
                    run.detail["effect_reversal_review"] = pattern.view()
            elif (result.terminal_observed and result.outcome == "SUCCESS" and epoch == p.body_epoch
                    and terminal_scope is not None and measured_effect(skill.operation, skill.target,
                        result.evidence, result.ref.request_id) is not None):
                # Independent measured conversion/transfer/use or equipment
                # change for another actual purpose can be legitimate use of
                # the edited location. Mere LOOK or an unrelated observation
                # is not such evidence.
                self.capability.failure_review.effect_progress(terminal_scope, candidate.goal_id,
                    Schema._work_position(p.body_frame) if p.body_frame is not None else None)
            self._end(
                ref,
                run.detail,
                result,
            )
            self.runs.pop(ref.run_id)
            if epoch == self.capability.perception.body_epoch:
                if self.capability.exploration is not None:
                    self.capability.exploration.completed_equipment(
                        self.capability.perception, self.capability.operations, skill, result)
                self.capability.completed_menu(skill, result)
                self.capability.completed_home_placement(skill, result)
                self.capability.completed_construction(candidate, result)
                self.capability.completed_long_goal(candidate, result)
            self.capability.completed_move(strategy, result, candidate=candidate, assessment=assessment)
            self.capability.completed_approach(candidate, result)
            self.capability.completed_frontier(candidate, result, strategy=strategy, assessment=assessment)
            idle = self.capability.idle_view
            if idle is not None and result.outcome == "SUCCESS" and skill.operation != "LOOK":
                idle.progress()
            if (skill.operation == "LOOK" and result.outcome == "SUCCESS"
                    and result.reason == LOOK_REASON and result.evidence is not None
                    and self.capability.exploration is not None):
                self.capability.exploration.observe_completed_look(
                    self.capability.perception, ref, result.evidence.get("after"),
                    self.capability.goals.get(CURIOSITY_GOAL),
                )
            chat_attempted = run.detail.get("chat_delivery_started", False)
            if run.speech is not None:
                goal = self.capability.goals.get(candidate.goal_id)
                if (chat_attempted or run.detail.get("talk_source_consumed")) and goal is not None and goal.speech == run.speech:
                    self.capability.goals.pop(candidate.goal_id)
            if think_attempted:
                if skill.skill_id == "IMAGINE":
                    self.capability.finish_imagine(candidate)
                self.capability.finish_question(candidate, run.question)
            # issued_sequence records the pre-request frame, even for a
            # definitive Body refusal. Only a settled or uncertain effect may
            # retire a physical opening; a clear no-effect refusal cannot.
            physical_attempted = run.action_started and (
                result.outcome in {"SUCCESS", "FAILED", "UNKNOWN"} and result.reason != "BUSY"
            )
            if physical_attempted:
                self.capability.finish_inspection(candidate.inspection)
                if candidate.resuming and self.capability.resume.pending == candidate.interruption_target:
                    self.capability.resume.consume()
            if result.reason != "BUSY":
                input_unfit = result.reason in {"THINK_INPUT_BUDGET", "CHAT_INPUT_BUDGET"}
                alternative_after_unsubmitted = input_unfit or result.reason == THINK_PRE_DISPATCH_TIMEOUT
                if (
                    result.reason == THINK_REBUILD_DEADLINE and run.rebuild_expired_premise is not None
                    and not self.cognition.stop.is_set() and epoch == self.capability.perception.body_epoch
                    and self.capability.perception.body_available
                    and self.cognition.context.presentable(retry_from=candidate)
                ):
                    # The full request was proven unsent; its compact replacement
                    # ran out of time. No capacity claim or automatic retry of
                    # the same premise. Preserve a normal alternative selection.
                    self.cognition.context.reject_adapter_input(candidate, run.rebuild_expired_premise)
                    alternative_after_unsubmitted = True
                input_unsubmitted = alternative_after_unsubmitted or result.reason == THINK_REBUILD_DEADLINE
                released = (
                    self._release_confirmed() if epoch == self.capability.perception.body_epoch
                    else set()
                )
                if (
                    candidate.goal_id == RECOVERY_GOAL and result.outcome == "SUCCESS"
                    and result.reason == "RESTED_NO_RECOVERY"
                ):
                    # A completed pause can leave the recovery need unsatisfied.
                    # Recheck its existing alternative from actual inventory,
                    # not from the mere failure to heal; keep its episode intact.
                    self.capability.refresh_target_need()
                if (result.reason not in {"DREAM_NOT_STARTED", "PICK_DEFERRED"} and not cognitive_unstarted
                        and not input_unsubmitted and (run.speech is None or chat_attempted
                                                          or run.detail.get("talk_source_consumed"))):
                    # The terminal result can free an area binding without
                    # a new body frame. Cache it before the existing wake so
                    # the next unchanged frame cannot offer it a second time.
                    self.capability.refresh_area()
                    self.pending.set()
                elif (
                    alternative_after_unsubmitted and not self.cognition.stop.is_set()
                    and epoch == self.capability.perception.body_epoch
                    and self.capability.perception.body_available
                    and self.cognition.context.presentable()
                ):
                    # Context excludes the rejected input. Expose an
                    # alternative or an input that materially changed during
                    # preparation, never re-submit the same old request.
                    self.pending.set()
                elif released and any(
                    c.skill.operation in released for c in self.cognition.context.presentable()
                ):
                    # A different operation's positive readback is an independent
                    # wake even if this Think/Chat never reached its backend.
                    self.pending.set()
            if (prior_choices is not None and not self.cognition.stop.is_set()
                    and epoch == p.body_epoch and p.body_available
                    and terminal_scope == self.capability.motive_scope()
                    and self._terminal_choice_keys(candidate) - prior_choices):
                # A genuine alternative became selectable through retirement;
                # a failed opening, unchanged DEFER, or unreleased Body gate
                # is not in itself an authorization to reopen recognition.
                self.pending.set()
            # A matched terminal may change an option without changing the
            # observed Body fields, e.g. a recorded no-effect refusal. Seed
            # the next observation's baseline; terminal wake policy is above.
            self.observe_decision_opportunities(notify=False, refresh=True)

    async def _execute_talk(self, run, candidate, epoch):
        """One L1, one Body lease and finite sequential L2/segment terminals."""
        ref, binding = run.ref, run.speech
        world = self.action.world
        p = self.capability.perception
        if not world.begin_talk(binding, ref):
            return Result(ref, "FAILED", "TALK_SOURCE_UNAVAILABLE")
        run.detail["talk_source_consumed"] = True
        run.detail["talk_segments"] = []
        # The execution owner binds optional meanings to an actual accepted
        # viewer source and selected route. The model supplies no IDs/authority.
        source_event=accepted_dialogue_input(binding,self.continuity.history)
        disclosed=self.cognition.context.disclosure
        recent=None
        if (source_event is not None and disclosed is not None
                and disclosed.self_id == ref.self_id and disclosed.relationship_scope == binding.speech.route
                and source_event["payload"].get("relationship") is True):
            recent=dict(input_event_id=source_event["event_id"],speech_sequence=binding.speech.sequence,
                        route=binding.speech.route,speaker=binding.speech.speaker,
                        topic=binding.talk.topic.view(),audience=list(binding.talk.audience.actors),
                        body_epoch=epoch,heard=None,replies=[])
            run.detail["dialogue_recent"]=recent
        prior = ()
        recalled = None
        limit = world.talk_max_segments
        started_available = p.body_available

        def current():
            return (not run.cancel_requested and not self.cognition.stop.is_set()
                    and p.body_epoch == epoch and p.body_available == started_available
                    and p.presentation_current(epoch) and world.talk_current(binding, ref))

        def interrupted():
            # No keyword asserts danger or urgency. A materially stronger,
            # independently arrived current Goal can break this ordinary intent.
            if p.body_available and self.capability.witnessed_danger():
                return True
            opening = (binding.speech.sequence if p.interface_route is not None
                       else run.detail["before_sequence"])
            return any(goal.sequence > opening and goal.strength > candidate.score + 0.15
                       and goal.speech is not None and goal.speech.talk is not None
                       and self.capability.talk_available(goal.speech)
                       for goal in self.capability.goals.values())

        try:
            for ordinal in range(1, limit + 1):
                if not current() or interrupted():
                    return Result(ref, "SUCCESS" if prior else None, "TALK_INTERRUPTED")
                request = ref if ordinal == 1 else self._ref(run_id=ref.run_id)
                async with self.recognition:
                    if not current() or interrupted():
                        return Result(ref, "SUCCESS" if prior else None, "TALK_INTERRUPTED")
                    if ordinal == 1:
                        try:
                            recalled = await self.cognition.context.retrieve_related_talk_async(binding)
                        except ValueError:
                            return Result(ref, "FAILED", "TALK_RECALL_UNAVAILABLE")
                        if not current() or interrupted():
                            return Result(ref, "SUCCESS" if prior else None, "TALK_INTERRUPTED")
                        if recalled is not None:
                            run.detail["talk_recall"] = {"kind":recalled.kind,
                                "records":len(recalled.observations)+len(recalled.facts)}
                    reply = await self.cognition.reply(
                        binding, request, candidate=candidate, on_unfit=run.reject_think_input,
                        talk_prior=prior, talk_remaining=limit - ordinal + 1, talk_recall=recalled,
                    )
                    if not current() or interrupted():
                        return Result(ref, "SUCCESS" if prior else None, "TALK_INTERRUPTED")
                    if reply is None:
                        return Result(ref, None if run.think_input_failure else "FAILED",
                                      run.think_input_failure or "NO_TALK_REPLY")
                    if reply.source.ref != request or reply.source.binding != binding:
                        return Result(ref, "UNKNOWN", "UNMATCHED_THINK")
                    if reply.talk_next == "RECALL":
                        # The selected-topic retrieval already ran before
                        # generation. Do not grant a second inference/lookup.
                        return Result(ref, "FAILED", "INVALID_TALK_RECALL")
                    self._apply_understanding(run, reply)
                    if ordinal == 1:
                        self._apply_dialogue_claim(run, reply, expected_ref=request)
                        if recent is not None:
                            recent["heard"]=reply.recent_heard
                if reply.talk_next == "WAIT":
                    return Result(ref, "SUCCESS" if prior else None, "TALK_WAIT")
                # A verified current viewer claim can survive a rejected
                # utterance. It grants no delivery or continuation authority.
                if reply.shared_utterance is None or not reply.text:
                    return Result(ref, "FAILED", "NO_TALK_REPLY")
                if not current() or interrupted():
                    return Result(ref, "SUCCESS" if prior else None, "TALK_INTERRUPTED")
                if reply.text in prior:
                    return Result(ref, "SUCCESS" if prior else None, "TALK_REPETITION")
                child = self._ref(run_id=ref.run_id)
                row = {"ordinal": ordinal, "request_id": child.request_id, "outcome": "UNKNOWN"}
                run.detail["talk_segments"].append(row)

                def dispatch():
                    run.action_started = True
                    run.detail["chat_delivery_started"] = True

                result = await self.action.communicate(
                    binding, reply.text, child, on_dispatch=dispatch,
                    expression=reply.shared_utterance.expression if reply.shared_utterance else None,
                    talk_parent=ref, ordinal=ordinal,
                )
                row.update(outcome=result.outcome, reason=result.reason)
                if result.outcome != "SUCCESS" or result.reason not in ("CHAT_SENT", "CHAT_PLAYED"):
                    return Result(ref, result.outcome, result.reason)
                # Record actual Body acceptance, not generation or audio proof.
                audience = binding.talk.audience
                speech = binding.speech
                actor = audience.actors[0] if audience.kind == "INDIVIDUAL" else "talk:" + audience.kind
                payload = dict(target=actor, route=speech.route, speech_sequence=speech.sequence,
                               text=reply.text, request_id=child.request_id,
                               talk_episode=ref.run_id, segment_index=ordinal,
                               audience_kind=audience.kind, audience_members=list(audience.actors))
                disclosed = self.cognition.context.disclosure
                if (isinstance(speech, Speech) and speech.speaker == actor
                        and disclosed is not None and disclosed.relationship_scope == speech.route):
                    payload["relationship"] = True
                self.continuity.record(ref.session_id, "SPEECH_SENT", "Execution", payload)
                if recent is not None and reply.recent_replied is not None:
                    recent["replies"].append({"request_id":child.request_id,"note":reply.recent_replied})
                prior += (reply.text,)
                if reply.talk_next == "END":
                    return Result(ref, "SUCCESS", "TALK_ENDED")
            return Result(ref, "SUCCESS" if prior else None, "TALK_BUDGET")
        finally:
            world.end_talk(binding, ref)
            # Each offer of this consumed source is no longer an authority.
            for key, goal in tuple(self.capability.goals.items()):
                if goal.speech is not None and goal.speech.talk is not None and not self.capability.talk_available(goal.speech):
                    self.capability.goals.pop(key, None)

    async def _dream(self, run, candidate):
        ref = run.ref
        if self.cognition.stop.is_set() or run.cancel_requested:
            return Result(ref, None, "CANCELLED")

        cap = self.capability
        sleeping = candidate.skill.meter == "Sleeping"
        scope = cap.current_sleep_review() if sleeping else None
        if sleeping and (
            scope is None or candidate.skill.target != f"sleep:{scope.opening_sequence}"
        ):
            return Result(ref, None, "DREAM_NOT_STARTED")
        run.sleep_dream_scope = scope

        def started():
            if run.cancel_requested:
                return False
            if scope is not None:
                physical = self.runs.get(scope.ref.run_id)
                if (
                    cap.current_sleep_review() is not scope or physical is None
                    or physical.cancel_requested or not physical.action_started
                ):
                    return False
                physical.short_dream_target = candidate.skill.target
            else:
                for rest in self.runs.values():
                    if rest.action_started and rest.detail["operation"] == "REST":
                        rest.short_dream_target = candidate.skill.target
                        break
            run.detail["dream_started"] = True
            return True

        p = cap.perception

        def revalidate(frame):
            if cap.sleep_review is not scope:
                # After a healthy wake and physical settlement, the active
                # review still observes danger/loss until this request ends.
                scope.observe(p, frame)
            self._cancel_invalid_sleep_dreams()

        unsubscribe = p.subscribe_frames(revalidate) if scope is not None else None
        try:
            reply = await self.cognition.dream(candidate, ref, started, on_unfit=run.reject_think_input)
        finally:
            if unsubscribe is not None:
                unsubscribe()
        if self.cognition.stop.is_set() or run.cancel_requested or (
            scope is not None and (scope.invalid or scope.body_epoch != p.body_epoch or not p.body_available)
        ):
            return Result(ref, None, "CANCELLED")
        if not run.detail.get("dream_started"):
            current = cap.dream()
            if run.think_input_failure and current is not None and current.skill == candidate.skill:
                return Result(ref, None, run.think_input_failure)
            return Result(ref, None, "DREAM_NOT_STARTED")
        if reply is None:
            return Result(ref, "FAILED", "NO_DREAM_RESULT")
        source = reply.source
        mode = "sleep" if sleeping else "rest"
        if source.ref != ref or candidate.skill.target != f"{mode}:{source.opening_sequence}":
            return Result(ref, "UNKNOWN", "UNMATCHED_THINK")
        state = self.cognition.context.state
        store = state.understanding
        experience_refs = dict(source.experience_refs)
        evaluated = reply.evaluated_experience_refs
        if (type(evaluated) is not tuple or not all(type(alias) is str for alias in evaluated)
                or len(evaluated) != len(experience_refs) or set(evaluated) != set(experience_refs)
                or len(experience_refs) != len(source.experience_refs)):
            return Result(ref, "FAILED", "DREAM_REJECTED")
        # Only the actual submitted envelope's typed evidence can be marked
        # reviewed. Preserve direct original source references in the resulting
        # Understanding; these are historical, not current action authority.
        experiences = tuple(experience_refs[alias] for alias in evaluated)
        provenance = dict(session_id=ref.session_id, run_id=ref.run_id, request_id=ref.request_id,
                          opening_sequence=source.opening_sequence, input_sequence=source.input_sequence)
        if experiences:
            provenance["experience_ids"] = [item.record_id for item in experiences]
        prior_entries, prior_revision = store.entries, store.revision
        try:
            changes = store.apply_dream(
                source.revision, source.presented_ids, reply.evaluated_ids, reply.changes, provenance,
            )
            if experiences and not cap.memory.review_dream_experiences(
                    experiences, p.session_id, state.dream_review_generation):
                raise ValueError("DREAM evidence no longer eligible")
        except (ValueError, sqlite3.Error):
            # A failed evidence update cannot leave an unbound new understanding.
            store.entries, store.revision = prior_entries, prior_revision
            return Result(ref, "FAILED", "DREAM_REJECTED")
        run.detail["dream_evaluated_ids"] = sorted(reply.evaluated_ids)
        if experiences:
            run.detail["dream_reviewed_experience_ids"] = provenance["experience_ids"]
        if changes:
            run.detail["understanding_changes"] = changes
        return Result(ref, "SUCCESS", "DREAM_REVIEWED" if changes else "DREAM_UNCHANGED")

    async def _question(self, run, candidate):
        ref = run.ref
        if self.cognition.stop.is_set() or run.cancel_requested:
            return Result(ref, None, "CANCELLED")
        reply = await self.cognition.question(
            candidate, ref, on_admit=lambda: run.detail.update(think_admitted=True),
            binding=run.question, on_unfit=run.reject_think_input,
        )
        if self.cognition.stop.is_set() or run.cancel_requested:
            return Result(ref, None, "CANCELLED")
        cap = self.capability
        binding = run.question
        goal = cap.bound_question_goal(candidate, binding)
        historical_reason = None
        if goal is None:
            reason = cap.question_invalidation(binding) if binding is not None else None
            if (binding is None or binding.hard_revoked or (reason or "").startswith("HARD_")
                    or not run.detail.get("think_admitted")):
                return Result(ref, None, "STALE_QUESTION")
            historical_reason = binding.historical_reason or reason
            if historical_reason is None:
                return Result(ref, None, "STALE_QUESTION")
            goal = binding.goal
        if reply is None:
            if run.think_input_failure and not run.detail.get("think_admitted"):
                return Result(ref, None, run.think_input_failure)
            return Result(ref, "FAILED", "NO_QUESTION_RESULT")
        source = reply.source
        goal = goal if candidate.goal_id in INTRINSIC_QUESTION_GOALS else None
        if (
            source.ref != ref or source.goal_id != candidate.goal_id
            or source.opening_sequence != candidate.question_opening
            or not source.opening_sequence <= source.input_sequence <= cap.perception.body_sequence
            or source.depth is not candidate.question_depth
            or source.missing_target != candidate.missing_target
            or len(reply.hypotheses) > source.depth.max_hypotheses
            or source.observed_nearby_kind != (goal.observed_kind if goal else None)
            or source.observed_environment != (goal.observed_feature if goal else None)
            or source.observed_block != (goal.observed_block if goal else None)
            or source.observed_change != (goal.observed_change if goal else None)
            or source.observed_look != (goal.observed_look if goal else None)
            or source.review != (goal.review if goal else None)
        ):
            return Result(ref, "UNKNOWN", "UNMATCHED_THINK")
        try:
            if historical_reason is not None:
                # The admitted source is valid history, but no current action,
                # verification or standing knowledge may be created from it.
                plain = replace(reply, check=None, block_prediction=None, body_prediction=None,
                                action_prediction=None, next_goal=None, changes=(), delta_status="NONE",
                                knowledge_id=None, material_proposal=None, classification_status="NONE")
                run.detail["question_id"] = cap.memory.register_question(
                    plain, historical_reason=historical_reason,
                    **({"deferred_prediction": reply.action_prediction} if reply.action_prediction is not None else {}),
                )
            else:
                run.detail["question_id"] = cap.memory.register_question(reply)
        except (sqlite3.Error, ValueError):
            return Result(ref, "FAILED", "QUESTION_REGISTRATION_REJECTED")
        run.detail["question_goal"] = source.goal_id
        if historical_reason is not None:
            run.detail["historical_context"] = historical_reason
            return Result(ref, "SUCCESS", "QUESTION_HISTORICAL")
        self._apply_question_understanding(run, reply)
        run.detail["classification_update"] = reply.classification_status
        if reply.classification_status == "PROPOSED":
            try:
                update = self.capability.memory.accept_material_classification(
                    source.material_offer, reply.material_proposal, self._experience_scope(),
                    mode=reply.classification_mode,
                )
            except sqlite3.Error:
                update = "REJECTED"
            run.detail["classification_update"] = update
        if reply.long_goal is not None:
            # The admitted prompt may be valid historical evidence but must
            # not stimulate Goals under a different currently observed scope.
            run.detail["long_goal_status"] = (
                "OFFERED" if source.long_goal_scope is not None
                and source.long_goal_scope == cap.long_goal_scope()
                and self.capability.offer_long_goal(reply) else "STALE_OR_INAPPLICABLE"
            )
        elif reply.next_goal is not None:
            run.detail["next_goal_status"] = (
                "OFFERED" if self.capability.offer_requirement(reply) else "STALE_OR_INAPPLICABLE"
            )
        elif reply.action_prediction is not None:
            run.detail["experiment_status"] = (
                "OFFERED" if self.capability.offer_action_experiment(reply) else "STALE_OR_INAPPLICABLE"
            )
        elif self.capability.offer_inspection(reply):
            run.detail["inspection_offered"] = True
        if source.will_plan_ids or isinstance(source.review, FailureEvidence):
            cap.acknowledge_will_review(source)
        return Result(ref, "SUCCESS", "QUESTION_REGISTERED")

    def _apply_question_understanding(self, run, reply):
        run.detail["understanding_update"] = reply.delta_status
        if reply.delta_status != "PROPOSED":
            return
        source, ref = reply.source, run.ref
        cap = self.capability
        frame = cap.perception.body_frame
        scope = self._experience_scope()
        subjects = cap.action_recall_subjects()
        try:
            # The final (possibly compact-rebuilt) request owns all references.
            if reply.knowledge_id not in source.knowledge_refs or scope is None or frame is None:
                raise ValueError("verification unavailable")
            if source.analogy_ref is not None:
                record_id, probe = source.analogy_ref
                if (reply.knowledge_id != record_id or not cap.memory.action_analogy_knowledge(
                        record_id, scope, probe, cap.action_probes())):
                    raise ValueError("analogy no longer applicable")
            elif (not cap.memory.action_verification_knowledge(reply.knowledge_id, scope, subjects,
                                                               cells=cap.action_recall_cells())
                    and cap.memory.verification_knowledge(reply.knowledge_id, scope,
                                                         frame.observed_objects) is None):
                raise ValueError("verification unavailable")
            changes = self.cognition.context.state.understanding.apply_question(
                source.revision, source.presented_ids, reply.changes,
                dict(session_id=ref.session_id, run_id=ref.run_id, request_id=ref.request_id,
                     opening_sequence=source.opening_sequence, input_sequence=source.input_sequence,
                     knowledge_id=reply.knowledge_id),
            )
        except (ValueError, sqlite3.Error):
            run.detail["understanding_update"] = "REJECTED"
        else:
            run.detail["understanding_update"] = "APPLIED" if changes else "UNCHANGED"
            if changes:
                run.detail["understanding_changes"] = changes

    async def _imagine(self, run, candidate):
        ref = run.ref
        if self.cognition.stop.is_set() or run.cancel_requested:
            return Result(ref, None, "CANCELLED")
        reply = await self.cognition.imagine(
            candidate, ref, on_admit=lambda: run.detail.update(think_admitted=True),
            on_unfit=run.reject_think_input,
        )
        if self.cognition.stop.is_set() or run.cancel_requested:
            return Result(ref, None, "CANCELLED")
        if self.cognition.context.current_imagine(candidate) is None:
            return Result(ref, None, "STALE_IMAGINE")
        if reply is None:
            if run.think_input_failure and not run.detail.get("think_admitted"):
                return Result(ref, None, run.think_input_failure)
            return Result(ref, "FAILED", "NO_IMAGINE_RESULT")
        source, goal = reply.source, self.capability.goals[candidate.goal_id]
        if (
            not isinstance(source, ImagineInput) or source.ref != ref or source.goal_id != goal.goal_id
            or source.opening_sequence != goal.sequence or source.landmark != goal.idle_landmark
            or not source.opening_sequence <= source.input_sequence <= self.capability.perception.body_sequence
            or reply.check is not None or len(reply.hypotheses) > IMAGINE_MAX_HYPOTHESES
            or any(item.status != "UNTESTED" for item in reply.hypotheses)
        ):
            return Result(ref, "UNKNOWN", "UNMATCHED_THINK")
        try:
            run.detail["question_id"] = self.capability.memory.register_question(reply)
        except sqlite3.Error:
            return Result(ref, "FAILED", "IMAGINE_REGISTRATION_REJECTED")
        return Result(ref, "SUCCESS", "IMAGINE_REGISTERED")

    def _apply_dialogue_claim(self, run, reply, *, expected_ref=None):
        status = reply.dialogue_claim_status
        if status == "NONE":
            return
        run.detail["dialogue_claim"] = "REJECTED"
        ctx = self.cognition.context
        register = getattr(self.capability.memory, "register_dialogue_claim", None)
        if (status != "PROPOSED" or reply.dialogue_claim is None or not callable(register)
                or not reply.source.dialogue_claim_enabled or ctx.disclosure is None
                or reply.source.binding != run.speech
                or reply.source.ref != (run.ref if expected_ref is None else expected_ref)
                or (reply.source.ref.self_id, reply.source.ref.session_id, reply.source.ref.run_id)
                   != (run.ref.self_id, run.ref.session_id, run.ref.run_id)):
            return
        event = accepted_dialogue_input(run.speech, self.continuity.history)
        if event is None:
            return
        try:
            if register(run.speech, reply.dialogue_claim, event, disclosure=ctx.disclosure):
                run.detail["dialogue_claim"] = "ACCEPTED"
        except (ValueError, sqlite3.Error):
            # Optional semantic learning does not decide the independent reply.
            return

    def _apply_understanding(self, run, reply):
        run.detail["understanding_update"] = reply.delta_status
        if reply.reply_epistemic is not None:
            run.detail["reply_epistemic"] = reply.reply_epistemic
            run.detail["reply_observation_count"] = len(reply.observation_refs)
            run.detail["reply_purpose"] = reply.reply_purpose
        if reply.delta_status != "PROPOSED":
            return
        ref = run.ref
        store = self.cognition.context.state.understanding
        if any(change.epistemic not in CHAT_EPISTEMIC for change in reply.changes):
            run.detail["understanding_update"] = "REJECTED"
            return
        try:
            changes = store.apply_think(
                reply.source.revision,
                reply.source.presented_ids,
                reply.changes,
                dict(
                    session_id=ref.session_id,
                    run_id=ref.run_id,
                    request_id=ref.request_id,
                    speech_event=run.speech.speech.sequence,
                ),
            )
        except ValueError:
            run.detail["understanding_update"] = "REJECTED"
        else:
            run.detail["understanding_update"] = "APPLIED" if changes else "UNCHANGED"
            if changes:
                run.detail["understanding_changes"] = changes

    def _ref(self, run_id=None):
        p = self.capability.perception
        return Ref(p.self_id, p.session_id, run_id or str(uuid4()), str(uuid4()))

    def _observe_question_runs(self, frame):
        if frame.damage is None and frame is not self.capability.perception.body_frame:
            return  # Speech-only input isn't a new body sample; damage is independent.
        for run in self.runs.values():
            binding = run.question
            # A later frame cannot repair an actual loss of this Run's evidence.
            if binding is not None:
                reason = ("HARD_CONTEXT_CHANGED" if frame.damage is not None else
                          self.capability.question_invalidation(binding))
                if reason is not None:
                    if not binding.revoked:
                        run.detail["question_invalidation"] = {
                            "reason": reason, "sequence": frame.sequence,
                        }
                    binding.revoked = True
                    if reason.startswith("HARD_"):
                        binding.hard_revoked = True
                    elif binding.historical_reason is None:
                        binding.historical_reason = reason

    async def serve(self, stop):
        retry = None
        p = self.capability.perception
        release_frames = p.subscribe_frames(self._observe_question_runs)
        try:
            async with asyncio.TaskGroup() as tasks:
                while not stop.is_set():
                    await self.pending.wait()
                    if stop.is_set():
                        break
                    async with self.recognition:
                        epoch = p.body_epoch
                        retry_from = retry[1] if retry is not None and retry[0] == epoch else None
                        retry = None
                        selection = await self.cognition.decide(self.pending, retry_from=retry_from)
                        idle = self.capability.idle_view
                        presentation = self.cognition.idle_presentation if idle is not None else None
                        if selection is None or stop.is_set():
                            if idle is not None:
                                idle.spend(presentation)
                            if selection is None:
                                self.cognition.recover_decision(self.pending)
                            continue
                        identifier, candidate = selection
                        if candidate is None:
                            if idle is not None:
                                idle.spend(presentation)
                            self.defers += 1
                            # DEFER declines the fitted page, not every viable
                            # action beneath it. Another actual ordinary fit
                            # is one new opportunity; no timer or forced action.
                            if (self.cognition.latest.get("defer_acknowledged")
                                    and epoch == p.body_epoch and p.cognitive_available):
                                # After acknowledging a page, the ordinary
                                # observation baseline must be its actual next
                                # fit too. Otherwise a still-identical target's
                                # changed need can look like an already offered
                                # opportunity to the observation edge detector.
                                decline = getattr(self.action.world, "decline_chat", None)
                                if callable(decline):
                                    for binding in self.cognition.context.fitted_speech_bindings():
                                        if decline(binding):
                                            for key, goal in tuple(self.capability.goals.items()):
                                                if goal.speech == binding:
                                                    self.capability.goals.pop(key)
                                choices = self.observe_decision_opportunities(notify=False, refresh=True)
                                if choices:
                                    self.pending.set()
                            continue
                        self.defers = 0
                        presented_skill = candidate.skill
                        # No await separates this rebind from admission. Use
                        # the same qualified result rather than scanning the
                        # current candidate set a second time.
                        rebound = None
                        refreshable = (candidate.hunt_subject is not None or self.refreshable_move(candidate)
                                       or self.automatic_escape(candidate))
                        if candidate.hunt_subject is not None:
                            rebound = self.current_hunt(candidate)
                        elif self.automatic_escape(candidate):
                            rebound = self.current_retreat_choice(candidate)
                        elif refreshable:
                            rebound = self.current_move(candidate)
                        candidate = rebound or candidate
                        skill = candidate.skill
                        if self.capability.pause_before_dispatch(candidate):
                            if idle is not None:
                                idle.spend(presentation)
                            trace.emit("execution.not_applied",
                                       decision_id=self.cognition.latest.get("decision_id"),
                                       reason="THREAT_PAUSED_BEFORE_DISPATCH", skill=skill.skill_id)
                            continue
                        qualified = rebound is not None if refreshable else self.available(candidate)
                        # One already selected escape intention may wait for a
                        # fresh current route, never use the old physical token.
                        waiting_escape = (not qualified and self.automatic_escape(candidate)
                                          and self.escape_waitable(candidate, initial=True))
                        available = (qualified or waiting_escape) and not self.cognition.context.blocked(skill.operation)
                        if idle is not None:
                            idle.spend(presentation)
                        if not available:
                            diagnostic = self._move_recheck_detail(
                                candidate, input_sequence=self.cognition.latest.get("input_sequence"),
                            ) if presented_skill.operation == "MOVE" else {}
                            if diagnostic:
                                diagnostic["presented_target"] = presented_skill.target
                                if qualified:
                                    diagnostic["recheck_reason"] = (
                                        self.selection_block_reason(skill.operation) or "CONTEXT_BLOCKED")
                            trace.emit("execution.not_applied",
                                       decision_id=self.cognition.latest.get("decision_id"),
                                       reason="RECHECK_UNAVAILABLE", skill=skill.skill_id, **diagnostic)
                            if (
                                retry_from is None and epoch == p.body_epoch and p.cognitive_available
                                and self.cognition.context.has_replacement(candidate)
                            ):
                                # Wake only for a live alternative; actual compile rechecks it.
                                # If there is no replacement, leave any independent wake alone.
                                retry = (epoch, candidate)
                                self.pending.set()
                            continue
                        if active_target(self.active(), skill):
                            trace.emit("execution.not_applied",
                                       decision_id=self.cognition.latest.get("decision_id"),
                                       reason="DUPLICATE_ACTIVE_TARGET", skill=skill.skill_id)
                            continue
                        ref = self._ref()
                        trace.emit("execution.apply", decision_id=self.cognition.latest.get("decision_id"),
                                   ref=ref, skill=skill.skill_id, operation=skill.operation,
                                   target=skill.target,
                                   **({"presented_skill": presented_skill.skill_id,
                                       "presented_operation": presented_skill.operation,
                                       "presented_target": presented_skill.target}
                                      if presented_skill != skill else {}))
                        detail = self._detail(ref, skill, candidate.goal_id, identifier)
                        if presented_skill != skill:
                            detail.update(presented_skill=presented_skill.skill_id,
                                          presented_operation=presented_skill.operation,
                                          presented_target=presented_skill.target)
                        if self.automatic_escape(candidate):
                            detail["automatic_escape_scope"] = candidate.retreat_scope
                        if candidate.speech is not None:
                            detail["speech_event"] = candidate.speech.speech.sequence
                            if candidate.speech.talk is not None:
                                detail["talk_target"] = candidate.speech.talk.view()
                        if candidate.question_depth is not None:
                            detail["question_depth"] = candidate.question_depth.value
                        if candidate.inspection is not None:
                            detail["inspection_question_id"] = candidate.inspection.question_id
                        if candidate.resuming:
                            detail["resume_goal"] = RESUME_GOAL
                        for kind in ("SELECTED", "RUN_STARTED"):
                            self._record(ref, kind, detail)
                        # Still in recognition: exact applied SELECT, not a later history match.
                        self.cognition.latest["run_id"] = ref.run_id
                        run = Run(
                            ref, detail, speech=candidate.speech,
                            question=self.capability.bind_question(candidate),
                            escape_waiting=waiting_escape,
                        )
                        self.runs[ref.run_id] = run
                        if idle is not None:
                            idle.pause()
                        run.task = tasks.create_task(self._execute(run, candidate))
                for run_id, run in tuple(self.runs.items()):
                    # Cognition already invalidates its wait. A second task cancellation
                    # here would interrupt the single attempt to prove inference stopped.
                    if run.action_started:
                        drain = getattr(self.action.world, "drain_operation_on_stop", None)
                        if callable(drain) and drain(run.detail["operation"]):
                            # The native stop token has already closed admission.
                            # Keep the receive owner alive for STOP/settlement
                            # instead of cancelling this bounded physical proof.
                            continue
                        self.cancel(run_id)
        finally:
            release_frames()
            for dispose in tuple(self.busy.values()):
                dispose()
