"""Body action dispatch and independent receipt/observation correlation."""

import asyncio
import math
import sqlite3
from collections import deque
from dataclasses import asdict, dataclass, field, replace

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
from .agro import AGRO_OPERATIONS, agro_choice, agro_targets, agro_views
from .body_facts import (
    adjacent_target,
    hostile_target,
    rest_site_ready,
    walk_destination,
    walk_grant,
)
from .capability import effect_context, terrain_effect_offer
from .creation import CREATE_OPERATIONS, creation_targets
from .equipment import EQUIPMENT_OPERATIONS, equipment_targets
from .failure_review import ObservedEffect
from .look import look_targets
from .menu import MENU_OPERATIONS
from .move_evaluation import matched_move_frames, move_evaluation
from .observations import LIMITS, observed_block_name, observed_entity_kind
from .observed_effects import measured_menu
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
    activity_owner,
    communication_owner,
)
from .release import drop_targets
from .schema import GATHER_OPERATIONS
from .sleep import sleep_target
from .state import nonempty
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
        resolve = getattr(activity_owner(self.world), "resolve_move_intent", None)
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
            or binding.channel is not None and not p.channel_current(binding)
        ):
            return Result(ref, None, "STALE_CHAT_BINDING")
        channel = communication_owner(self.world, binding)
        send = getattr(channel, "send_talk_segment" if talk_parent is not None else "send_chat", None)
        if (binding.talk is not None) != (talk_parent is not None):
            return Result(ref, None, "STALE_CHAT_BINDING")
        if "CHAT" not in self.capability.operations or send is None:
            return Result(ref, None, "CHAT_UNAVAILABLE")
        playback = getattr(channel, "chat_playback", None)
        if playback is not None and type(playback) is not ChatPlaybackPolicy:
            return Result(ref, None, "CHAT_UNAVAILABLE")
        if expression is not None and (type(expression) is not str
                                       or expression not in getattr(channel, "chat_expressions", ())):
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
            directional_retreat = getattr(activity_owner(self.world), "operate_reflex_retreat", None)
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
            counterattack = getattr(activity_owner(self.world), "operate_counterattack", None)
            if (skill.operation != "ATTACK" or skill.meter != "Mob" or skill.profile != "DIRECT"
                    or inspection_current is not None or retreat or experiment is not None
                    or not callable(counterattack) or not callable(counter_current)
                    or not counter_current()):
                return Result(ref, None, "STALE_COUNTER_BINDING")
        brace = None
        if brace_current is not None:
            brace = getattr(activity_owner(self.world), "operate_brace", None)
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
            swim = getattr(activity_owner(self.world), "operate_reflex_swim", None)
            if (skill.operation != "SWIM" or skill.meter != "WaterEscape"
                    or skill.target not in ("surface", "shore") or skill.profile != "DIRECT"
                    or inspection_current is not None or retreat or experiment is not None
                    or counter_current is not None or brace_current is not None or retreat_direction is not None
                    or (ref.self_id, ref.session_id) != (p.self_id, p.session_id)
                    or not callable(swim) or not callable(swim_current) or not swim_current()):
                return Result(ref, None, "STALE_SWIM_BINDING")
        scoped_swim = skill.operation == "SWIM" and (
            swim is not None or getattr(activity_owner(self.world), "bounded_native_operations", False) is True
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
                or getattr(activity_owner(self.world), "supports_frontier_move", False) is not True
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
            inspection = getattr(activity_owner(self.world), "operate_retreat" if retreat else "operate_inspection", None)
            if not adjacent or not callable(inspection) or not inspection_current():
                return Result(ref, None, "STALE_INSPECTION")
        fields = skill.evidence_fields()
        before = tuple(p.get(*key).state.value for key in fields)
        issued = p.sequence
        evidence = deque(maxlen=16)
        # Keep the one matched starting frame across a slow consume or rest;
        # later observations may rotate out of the ordinary evidence window.
        preflight = sleeping = reflex_before = None
        gather_subject = None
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
            nonlocal preflight, sleeping, menu_before, gather_subject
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
                if frame.native_probe == f"{ref.request_id}:before" and item[1][0]:
                    # Already accepted positive type for the exact opaque
                    # target. Food-only offers use their own typed item.
                    kind = dict(frame.gather_kinds or ()).get(skill.target)
                    if kind is None and skill.operation == "ACQUIRE":
                        kind = next((name for name, target in frame.food_drop_offers
                                     if target == skill.target), None)
                    gather_subject = (frame.sequence, kind)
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
                timeout = 12 if getattr(activity_owner(self.world), "bounded_native_operations", False) is True else 2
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
                                    or receipt.native_session != getattr(activity_owner(self.world), "native_session", None)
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
                        or receipt.native_session != getattr(activity_owner(self.world), "native_session", None)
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
                    or receipt.native_session != getattr(activity_owner(self.world), "native_session", None)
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
                # Preserve concrete, independently observed types (not the
                # opaque target token) alongside the existing receipt.
                # All three paths above already passed the same-run preflight
                # and terminal corroboration. No unobserved item acquisition.
                observed_types = ()
                if receipt.outcome == "SUCCESS":
                    if skill.operation in {"DIG", "ACQUIRE"}:
                        kind = (gather_subject[1] if gather_subject is not None
                                and gather_subject[0] == receipt.before_sequence else None)
                        if skill.operation == "DIG":
                            if state_effect is not None and state_effect.after == "air":
                                if kind is None:
                                    kind = state_effect.before
                                elif kind != state_effect.before:
                                    kind = None  # contradictory witnesses, do not guess
                            if observed_block_name(kind):
                                observed_types = (("block", kind),)
                        elif observed_entity_kind(kind):
                            observed_types = (("item", kind),)
                    elif skill.operation == "HARVEST" and observed_block_name(matched.crop):
                        observed_types = (("crop", matched.crop),)
                    elif skill.operation == "LOOK":
                        observed_types = tuple(dict.fromkeys(
                            [("entity", row.kind) for row in after.entities
                             if observed_entity_kind(row.kind)]
                            + [("block", row.block) for row in
                               (*after.terrain, *((after.front_surface,) if after.front_surface else ()))
                               if observed_block_name(row.block)]
                        ))
                return Result(
                    ref, receipt.outcome, receipt.reason, issued,
                    dict(native_session=receipt.native_session, before=receipt.before_sequence,
                         ack=receipt.ack_sequence, stop=receipt.stop_sequence, after=receipt.sequence,
                         **direction_binding,
                         **({"observed_types": [list(row) for row in observed_types]}
                            if observed_types else {}),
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
                        operate_retreat = getattr(activity_owner(self.world), "operate_retreat", None)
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
                        or receipt.native_session != getattr(activity_owner(self.world), "native_session", None)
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
