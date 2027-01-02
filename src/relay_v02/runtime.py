"""One event loop. No scheduler or decision policy."""

import asyncio
import logging
import os
import sqlite3
from contextlib import AsyncExitStack, ExitStack, nullcontext
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from . import dev_trace as trace
from .action import Action
from .area_exploration import validate_idle_seconds
from .budget import BudgetTargets
from .capability import Capability
from .channels import relationship_keys
from .chat import SpeakingOpportunity, SpeechBinding
from .cognition import Cognition
from .context import Context
from .disclosure import SharedContext
from .execution import Execution
from .memory import Memory, attributed_scope, memory
from .perception import Perception
from .persistence import Persistence
from .plugins import Backend, WorldBody, activity_owner, communication_owner
from .profile import Measurements, ProfilePreparation
from .reflex import Reflex
from .schema import Schema
from .semantic_recall import BekkoCPU
from .social import SocialSchema
from .storage import Individual, exclusive, restore
from .survival import BREATHING_GOAL, COMBAT_GOAL, THREAT_GOAL
from .talk import TalkTarget, Topic


@dataclass
class Session:
    individual: Individual
    session_id: str
    memory: Memory
    perception: Perception
    supported_operations: frozenset[str]
    execution: Execution
    persistence: Persistence
    reflex: Reflex
    profile: Measurements | None = None

    @property
    def budgets(self):
        return self.execution.cognition.budgets

    def backend_unavailable(self):
        if self.execution.recognition.locked() or any(
            not run.action_started for run in self.execution.runs.values()
        ):
            return False
        return self.execution.cognition.backend_unavailable()

    async def verify_backend_recovery(self):
        return await self.execution.cognition.verify_backend_recovery()


def _observe(perception, frame):
    trace.frame_in(frame)
    try:
        accepted = perception.receive(frame)
    except Exception as exc:
        trace.emit("perception.result", sequence=frame.sequence, accepted=False,
                   error_type=type(exc).__name__)
        raise
    trace.emit("perception.result", sequence=frame.sequence, accepted=accepted,
               body_epoch=perception.body_epoch, body_sequence=perception.body_sequence)
    return accepted


async def ingest(world, perception):
    frame = await world.observe()
    if frame.body_change is not None:
        raise ConnectionError("WorldBody changed before activation")
    _observe(perception, frame)
    await asyncio.sleep(0)


async def receive(world, session):
    p = session.perception
    while True:
        frame = await world.observe()
        if _observe(p, frame):
            execution = session.execution
            if frame.interface_route is not None:
                # Only channel callbacks ran. Native pointer/sequence and
                # physical qualification have not moved.
                execution.invalidate_channel()
                # An independently accepted Channel frame changes only the
                # standalone communication Will's qualified opportunities.
                cap = execution.capability
                if cap.will_channel_route is not None and cap.operations == frozenset({"CHAT"}):
                    cap.refresh_long_goals()
                execution.notice_observation_opportunity()
                execution.observe_decision_opportunities(require_hint=True)
                await asyncio.sleep(0)
                continue
            if frame.body_change is not None:
                session.individual.continuity.record(
                    p.session_id,
                    "BODY_" + frame.body_change,
                    "Perception",
                    dict(target="self", body_epoch=p.body_epoch, frame_sequence=p.sequence),
                )
                if not p.body_available:
                    session.reflex.cancel_running()
                    async with asyncio.timeout(10):
                        await execution.invalidate_body()
                        await session.reflex.close()
                    if p.interface_ready and p.interface_route is not None:
                        execution.notice_observation_opportunity()
                else:
                    cap = execution.capability
                    cap.operations = session.supported_operations
                    cap.exploration.observe_creation(p, cap.operations)
                    cap.exploration.observe_equipment(p, cap.operations)
                    cap.exploration.observe_look(p, cap.operations)
                    cap.exploration.observe_walk(p, cap.operations)
                    cap.exploration.observe_approach(p, cap.operations)
                    cap.exploration.observe_agro(p, cap.operations)
                    cap.exploration.observe_menu(p, cap.operations, food_items=cap.classified("Food"), material_items=cap.current_material_items(), required_quantities=cap.required_menu_quantities())
                    cap.observe_food_reserve()
                    session.reflex.observe(p.get("Threat"))
                    execution.notice_observation_opportunity()
            # The Self interprets risk from its accepted observation and knowledge.
            # Body settles only its existing rest; it does not classify the source.
            if p.interface_route is not None and (
                    execution.capability.witnessed_danger() or session.reflex.running is not None):
                execution.interrupt_live_talk(response_active=session.reflex.running is not None)
            if execution.capability.danger_override() == 1:
                interrupt_rest = getattr(activity_owner(world), "interrupt_rest", None)
                if callable(interrupt_rest):
                    interrupt_rest()
            if frame.percepts or frame.body_change:
                execution.capability.refresh_inspection()
                target_changed = execution.capability.refresh_target_need()
                area_changed = execution.capability.refresh_area()
                long_goal_changed = execution.capability.refresh_long_goals()
                if target_changed or area_changed or long_goal_changed:
                    execution.notice_observation_opportunity()
                if frame.body_change is None and session.reflex.running is None:
                    # A Reflex-owned action keeps its terminal/readback boundary.
                    execution.observe_busy_release(frame)
                execution.observe_decision_opportunities()
            else:
                # Separate current, qualified channel conditions from physical samples.
                if execution.capability.current_will_channel_scope() is not None:
                    if execution.capability.refresh_long_goals():
                        execution.notice_observation_opportunity()
                execution.observe_decision_opportunities(require_hint=True)
        await asyncio.sleep(0)


async def bootstrap(
    state,
    backend,
    world,
    perception,
    stack,
    timeout,
    profile_preparation,
    cognition,
    budget_targets,
):
    async with asyncio.timeout(timeout):
        with trace.scope(phase="backend_check"):
            await backend.connect()
        with trace.scope(phase="calibration"):
            profile = await profile_preparation.prepare(backend) if profile_preparation else None
        if budget_targets is not None:
            cognition.configure_budgets(budget_targets.resolve(profile))
        first = asyncio.Event()

        shared = cognition.context.shared_only
        hybrid = perception.interface_route is not None
        received_body = received_interface = False

        def first_self_meter(observation):
            nonlocal received_body, received_interface
            if observation.state.subject != "self":
                return
            if observation.state.type == "InterfaceReady":
                received_interface = observation.state.value == 1
            else:
                received_body = True
            if (received_interface if shared else
                    received_body and received_interface if hybrid else received_body):
                first.set()

        types = ({"InterfaceReady", "BodyHealth", "BodyHunger"} if hybrid else
                 {"InterfaceReady"} if shared else {"BodyHealth", "BodyHunger"})
        token = perception.subscribe(types, first_self_meter)
        try:
            stack.push_async_callback(world.close)
            operations = await world.connect(state.self_id, perception.session_id)
            while not first.is_set():
                await ingest(world, perception)
            return operations, profile
        finally:
            perception.unsubscribe(token)


async def _serve(world, session, stop, on_active, triggers, bind_stop):
    """Only the four resident services must live until their own shutdown step."""
    execution, db, persistence = session.execution, session.memory, session.persistence
    cognition = execution.cognition
    lost = asyncio.get_running_loop().create_future()
    cancelling_reader = sent_end = False

    def required(name, run, *args, until=stop.is_set):
        async def serve():
            await run(*args)
            if not until():
                raise RuntimeError(f"required task lost: {name}")

        # A cancellation before the coroutine even starts also bypasses TaskGroup errors.
        def completed(task):
            if (task.cancelled() and not lost.done()
                    and not (task is reader and cancelling_reader)):
                lost.set_result(name)

        task = tasks.create_task(serve(), name=name)
        task.add_done_callback(completed)
        return task

    def quiesce_reflex():
        # Keep the reader for cancellation evidence, not new reflexes.
        triggers.close()
        session.reflex.cancel_running()

    async def shutdown():
        nonlocal cancelling_reader, sent_end
        await stop.wait()
        trace.emit("runtime.stop_requested", session_id=session.session_id)
        quiesce_reflex()
        cognition.shutdown()
        persistence.wake.set()
        execution.pending.set("STOP_REQUESTED")
        # TaskGroup owns child exceptions and cancellation. Only wait for completion here.
        await asyncio.wait((worker,))
        # A cancelled physical Reflex can still need the independent
        # terminal readback to release its old writer. Keep its sole reader.
        await session.reflex.close()
        cancelling_reader = not reader.cancelling() and reader.cancel()
        await asyncio.wait((saver,))
        await db.queue.put(None)
        sent_end = True
        await asyncio.wait((consumer, reader))

    async with asyncio.TaskGroup() as tasks:
        cognition.on_backend_outage = lambda: tasks.create_task(session.verify_backend_recovery())
        consumer = required("memory", db.consume, until=lambda: sent_end and db.queue.empty())
        reader = required("reader", receive, world, session, until=lambda: False)
        saver = required("saver", persistence.serve, stop)
        try:
            worker = required("execution", execution.serve, stop)
            closing = tasks.create_task(shutdown(), name="shutdown")
            if bind_stop is not None:
                owner = asyncio.current_task()
                required_tasks = (consumer, reader, saver, worker, closing)

                def stopping():
                    # TaskGroup/future callbacks may run after a sender resumes from WAL I/O.
                    return (
                        stop.is_set() or owner.cancelling() or lost.done()
                        or any(task.done() or task.cancelling() for task in required_tasks)
                    )

                bind_stop(stopping)
            trace.emit("runtime.ready", session_id=session.session_id,
                       operations=sorted(session.supported_operations),
                       sequence=session.perception.sequence)
            on_active(session)
            await asyncio.wait((lost, closing), return_when=asyncio.FIRST_COMPLETED)
            if lost.done() or closing.cancelled():
                raise RuntimeError(f"required task lost: {lost.result() if lost.done() else 'shutdown'}")
        finally:
            quiesce_reflex()


async def start(
    root: Path,
    backend: Backend,
    world: WorldBody,
    stop: asyncio.Event,
    on_active,
    *,
    timeout=10,
    interval=60,
    backup_options=None,
    locked=False,
    control=None,
    profile_preparation: ProfilePreparation | None = None,
    budget_targets: BudgetTargets | None = None,
    explore_regions: bool | None = None,
    idle_explore_seconds: float | None = None,
    idle_clock=None,
    semantic_recall_model_dir: Path | None = None,
):
    validate_idle_seconds(idle_explore_seconds)
    if explore_regions is not None and type(explore_regions) is not bool:
        raise ValueError("regional exploration must be a boolean or automatic")
    if budget_targets is not None and (
        not isinstance(budget_targets, BudgetTargets) or profile_preparation is None
    ):
        raise ValueError("cognition budgets require configured targets and Profile preparation")
    with nullcontext() if locked else exclusive(root):
        state = restore(root)
        activity = activity_owner(world)
        frontier_supported = getattr(activity, "supports_frontier_move", False) is True
        # Default to existing frontier exploration on an explicitly capable
        # physical Body. A deliberate legacy idle profile or OFF is retained.
        if explore_regions is None:
            explore_regions = frontier_supported and idle_explore_seconds is None
        channel = communication_owner(world)
        disclosure = getattr(channel, "disclosure", None)
        if disclosure is not None:
            if type(disclosure) is not SharedContext:
                raise ValueError("invalid World Body disclosure boundary")
            disclosure.validate(state)
            if disclosure.relationship_scope is not None and (
                    getattr(channel, "route", None) != disclosure.relationship_scope):
                raise ValueError("relationship grant does not match adapter route")
        route = getattr(world, "interface_route", None)
        if route is not None and (disclosure is None or route != getattr(channel, "route", None)
                or getattr(channel, "talk_enabled", False) is not True):
            raise ValueError("parallel presentation requires an explicit TALK disclosure route")
        session_id = str(uuid4())
        perception = Perception(state.self_id, session_id, interface_route=route,
                                interface_visibility=getattr(channel, "chat_visibility", "PRIVATE"),
                                world_visibility=getattr(activity, "chat_visibility", "PUBLIC"))
        with memory(root, state.self_id) as db:
            # Unversioned or unrelated adapters get no external game guidance.
            db.knowledge_domain = getattr(activity, "knowledge_domain", None)
            async with AsyncExitStack() as stack:
                stack.callback(state.continuity.subscribe(db.accept))
                stack.callback(perception.subscribe_frames(db.accept_display_names))
                if trace.active():
                    def log_continuity(event):
                        trace.emit("continuity.event", **event, sensitive=True)

                    stack.callback(state.continuity.subscribe(log_continuity))
                cap = Capability(
                    perception, db, explore_regions=explore_regions,
                    idle_explore_seconds=idle_explore_seconds, idle_clock=idle_clock,
                    frontier_supported=frontier_supported,
                )
                cap.understanding = state.understanding
                cap.long_goals = state.long_goals
                def subject_judgement(subject, kind, condition, route, observed_at):
                    return db.subject_judgement(attributed_scope(perception, cap.motive_scope()),
                                                subject, kind, condition, route, observed_at)

                schema = Schema(cap.replace, frontier=cap.frontier, danger_known=db.danger_assessment,
                                subject_judgement=subject_judgement)
                cap.exploration = schema
                if disclosure is not None and getattr(channel, "talk_enabled", False) is True:
                    schema.talk_enabled = True
                    def available(binding):
                        if binding.channel is not None and not perception.channel_current(binding):
                            return False
                        owner = communication_owner(world, binding)
                        check = getattr(owner, "talk_available", None)
                        return callable(check) and check(binding)
                    cap.talk_available = available

                    def talk_strength(binding, base):
                        # The actual route's grant, not a Studio grant copied
                        # into a public World reply. Only positive contact evidence.
                        grant = context.disclosure_for(binding)
                        if grant is None:
                            return base
                        try:
                            relation = db.relationship(binding, disclosure=grant,
                                                       recent=state.continuity.history)
                        except (ValueError, sqlite3.Error):
                            return base
                        return base + (0.01 * relation.familiarity if relation is not None else 0.0)
                    schema.talk_strength = talk_strength

                speech_orders = {}  # Bounded, accepted Continuity order; no cross-route sequence comparison.

                def source_channel(frame, source):
                    return perception.channel_for(frame, source.route) if route is not None else None

                def bind_speech(frame, speech, target=None):
                    ref = source_channel(frame, speech)
                    actor = getattr(speech, "actor", None)
                    aliases = relationship_keys(actor, getattr(world, "actor_links", ())) if ref is not None else ()
                    return SpeechBinding(frame.session_id, speech, target, channel=ref,
                                         accepted_order=(speech_orders.get((speech.route, ref.generation, speech.sequence),
                                                                           state.continuity.sequence) if ref else None),
                                         relationship_actor=actor.key if actor is not None and ref is not None else None,
                                         relationship_aliases=aliases)

                def target_speech(frame, speech, audience):
                    topic = speech.topic if isinstance(speech, SpeakingOpportunity) else Topic.observed(speech.words)
                    return TalkTarget(topic, audience, speech.route, source_channel(frame, speech))

                if route is not None:
                    schema.speech_binding = bind_speech
                    schema.speech_target = target_speech
                    def can_talk(frame, speech):
                        owner = communication_owner(world, bind_speech(frame, speech))
                        return getattr(owner, "talk_enabled", False) is True
                    schema.speech_can_talk = can_talk

                def combat_scope(frame=None):
                    frame = frame or perception.body_frame
                    if (frame is None or frame is not perception.body_frame or frame.subject_scope is None
                            or not perception.body_available or cap._frame_scopes(frame) - {frame.subject_scope}):
                        return None
                    return attributed_scope(perception, (perception.self_id, perception.session_id,
                                                         perception.body_epoch, frame.subject_scope))

                def combat_history(subject, kind, condition, observed_at, exclude_since):
                    return db.combat_judgement(combat_scope(), subject, kind, condition,
                                               observed_at, exclude_since)

                def combat_observation(frame, row):
                    db.accept_combat_observation(combat_scope(frame), row)

                schema.appraisal.configure_combat(combat_history, combat_observation)
                context = Context(state, cap, disclosure=disclosure,
                                  chat_expressions=getattr(channel, "chat_expressions", ()),
                                  world_disclosure=getattr(world, "world_disclosure", None))
                context.prepare_understanding()
                # Local optional CPU model, no runtime network/download.
                # Only immutable, explicitly granted projections are prepared.
                # The existing Memory writer incrementally prepares new sources;
                # a missing model leaves immediate lexical recall.
                if disclosure is not None and getattr(channel,"talk_enabled",False) is True:
                    model_dir = semantic_recall_model_dir or os.environ.get("RELAY_BEKKO_MODEL_DIR")
                    if model_dir:
                        if stop.is_set():
                            return
                        try:
                            encoder = await asyncio.to_thread(BekkoCPU, model_dir)
                            if stop.is_set():
                                return
                            context.prepare_semantic_recall(encoder)
                            if stop.is_set():
                                return
                        except (ImportError, OSError, ValueError, RuntimeError, sqlite3.Error):
                            logging.getLogger(__name__).warning("Semantic recall unavailable; lexical recall retained")
                cognition = Cognition(context, backend, stop)
                action = Action(world, cap)
                execution = Execution(cap, cognition, action, state.continuity)
                def can_respond(operation, ref=None):
                    return execution.reflex_block_reason(operation, ref) is None

                def response_terminal(ref, epoch):
                    execution.finish_reflex_pause(ref)
                    if ((ref.self_id, ref.session_id, epoch) ==
                            (perception.self_id, perception.session_id, perception.body_epoch)
                            and perception.body_available):
                        execution.notice_observation_opportunity()
                        execution.observe_decision_opportunities()

                def approach_handled(source):
                    # When an ordinary fight/flight decision already owns
                    # this danger episode, approaching alone is not a new
                    # attack cue and must not continually cancel that action.
                    target = f"{source[0]}:{source[1]}"
                    return any(not run.cancel_requested and (
                        (run.detail["goal_id"], run.detail["operation"]) == (THREAT_GOAL, "MOVE")
                        or (run.detail["goal_id"], run.detail["operation"], run.detail["target"])
                        == (COMBAT_GOAL, "ATTACK", target)
                    ) for run in execution.runs.values())

                reflex = Reflex(
                    action, state.continuity, stop,
                    on_terminal=execution.recheck_body_availability,
                    can_respond=can_respond, on_response_terminal=response_terminal,
                    preempt_response=execution.preempt_for_reflex, approach_handled=approach_handled,
                    escape_serves_response=execution.escape_serves_response,
                    response_block_reason=execution.reflex_block_reason,
                    breathing_active=lambda: any(
                        not run.cancel_requested
                        and (run.detail["goal_id"], run.detail["operation"], run.detail["target"])
                        == (BREATHING_GOAL, "SWIM", "surface")
                        for run in execution.runs.values()
                    ),
                )
                context.blocked = lambda operation: execution.selection_blocked(operation) or reflex.blocks(operation)
                context.block_reason = lambda operation: execution.selection_block_reason(operation) or reflex.block_reason(operation)
                stack.callback(
                    perception.unsubscribe, perception.subscribe(schema.rules, schema.observe)
                )
                # Schema publishes the interest before Context evaluates its THINK opportunity.
                stack.callback(perception.subscribe_frames(schema.observe_surroundings))
                stack.callback(perception.subscribe_frames(schema.observe_activity))
                # Only the explicitly shared, autonomous-capable Body can admit
                # a genuine audience/floor observation as an endogenous goal.
                speaking_route = (getattr(channel, "route", None) if disclosure is not None
                                  and getattr(channel, "autonomous_chat", False) is True else None)
                # This is an authenticated existing communication route, not a
                # new inference engine or owner. Plain E0 broadcasts stay unchanged.
                cap.will_channel_route = speaking_route
                social = SocialSchema(cap.replace, speaking_route=speaking_route,
                                      notify=execution.notice_observation_opportunity,
                                      talk_strength=schema.talk_strength,
                                      **({"speech_binding": bind_speech, "speech_target": target_speech}
                                         if route is not None else {}))
                stack.callback(perception.subscribe_frames(social.observe))
                execution.on_talk_interrupted = social.pause_topic
                execution.on_talk_delivery = social.note_topic_delivery
                if speaking_route is not None and callable(getattr(channel, "open_floor", None)):
                    def open_topic(topic, *, resume=None):
                        if stop.is_set() or not perception.presentation_current(perception.body_epoch):
                            return False
                        try:
                            return communication_owner(world).open_floor(
                                session_id=session_id, topic=topic, resume=resume)
                        except ValueError:
                            return False

                    def observe_topic(frame):
                        social.observe_topic(session_id=frame.session_id, epoch=perception.body_epoch,
                            sequence=perception.body_sequence, safe=perception.body_available
                            and not cap.witnessed_danger(), live=context._live_activity(),
                            open_topic=open_topic)

                    stack.callback(perception.subscribe_frames(observe_topic))
                    def observe_activity_outcome(operation, outcome):
                        social.observe_outcome(session_id=session_id, epoch=perception.body_epoch,
                            operation=operation, outcome=outcome, safe=perception.body_available
                            and not cap.witnessed_danger(), open_topic=open_topic)
                    execution.on_activity_outcome = observe_activity_outcome
                if route is not None:
                    stack.callback(perception.subscribe_interface(social.observe))
                stack.callback(context.subscribe(
                    execution.notice_observation_opportunity,
                    recovery_notify=lambda: execution.pending.set("BACKEND_RECOVERY"),
                ))
                stack.push_async_callback(backend.close)
                stack.callback(cognition.release_inputs)
                ready = asyncio.create_task(
                    bootstrap(
                        state,
                        backend,
                        world,
                        perception,
                        stack,
                        timeout,
                        profile_preparation,
                        cognition,
                        budget_targets,
                    )
                )
                stopping = asyncio.create_task(stop.wait())
                try:
                    await asyncio.wait((ready, stopping), return_when=asyncio.FIRST_COMPLETED)
                    if stop.is_set():
                        return
                    operations, profile = ready.result()
                finally:
                    ready.cancel()
                    stopping.cancel()
                    await asyncio.gather(ready, stopping, return_exceptions=True)
                if stop.is_set():
                    return
                state.continuity.session_started(session_id)
                if context.shared_only:
                    # E0 advertises the shared text interface, not any old
                    # physical operations or private thinking profile.
                    if operations != frozenset({"CHAT"}):
                        raise ValueError("shared text interface must advertise CHAT only")

                def observe_response(frame):
                    # Accepted, de-duplicated Perception only. Delivery alone
                    # does not establish this later social observation.
                    for speech in frame.speech:
                        if speech.speaker is None or speech.speaker == state.self_id or speech.route is None:
                            continue
                        bound = bind_speech(frame, speech) if route is not None else SpeechBinding(frame.session_id, speech)
                        grant = context.disclosure_for(bound)
                        scoped = (grant is not None and grant.relationship_scope is not None
                                  and speech.route == grant.relationship_scope)
                        payload = dict(target=speech.speaker, speech_sequence=speech.sequence,
                                       frame_sequence=frame.sequence, route=speech.route,
                                       response_to=speech.response_to)
                        if bound.channel is not None:
                            payload.update(bound.channel.evidence())
                        if scoped and bound.relationship_actor is not None:
                            payload["relationship_actor"] = bound.relationship_actor
                        if speech.response_to is not None:
                            payload["text"] = speech.text
                            if scoped:
                                payload.update(relationship=True, reaction=speech.reaction)
                            state.continuity.record(session_id, "SPEECH_RESPONSE_OBSERVED",
                                                    "Perception", payload)
                        elif grant is not None:
                            # A shared dialogue Body has explicitly established
                            # an audience. Keep ordinary unshared Chat retention
                            # unchanged until it also opts into this contract.
                            # Record what the viewer actually said, distinct from
                            # believing it. Same-session Recent is scope-filtered;
                            # relationship/long-term claims require explicit grant.
                            payload["text"] = speech.text
                            if scoped:
                                payload.update(relationship=True, reaction=None)
                            state.continuity.record(session_id, "SPEECH_CONTACT_OBSERVED",
                                                    "Perception", payload)
                        if bound.channel is not None:
                            speech_orders[(speech.route, bound.channel.generation, speech.sequence)] = state.continuity.sequence
                            if len(speech_orders) > 256:
                                speech_orders.pop(next(iter(speech_orders)))
                    schema.observe_speech(frame, execution.notice_observation_opportunity)

                if route is not None:
                    if "CHAT" not in operations:
                        raise ValueError("presentation capability missing")
                    stack.callback(perception.subscribe_interface(observe_response))
                stack.callback(perception.subscribe_frames(observe_response))
                cap.operations = operations
                cap.imagine_operations = operations  # The declared body profile outlives a respawn.
                created = schema.observe_creation(perception, operations)
                equipped = schema.observe_equipment(perception, operations)
                looked = schema.observe_look(perception, operations)
                walking = schema.observe_walk(perception, operations)
                approaching = schema.observe_approach(perception, operations)
                planted = schema.observe_agro(perception, operations)
                menu = schema.observe_menu(perception, operations, food_items=cap.classified("Food"), material_items=cap.current_material_items(), required_quantities=cap.required_menu_quantities())
                reserved = cap.observe_food_reserve()
                imagined = context.note_idle(perception.body_frame)
                if created or equipped or looked or walking or approaching or planted or menu or imagined or reserved:
                    execution.notice_observation_opportunity()
                route_changed = cap.refresh_route_construction()
                target_changed = cap.refresh_target_need()
                area_changed = cap.refresh_area()
                long_goal_changed = cap.refresh_long_goals()
                if target_changed or area_changed or route_changed or long_goal_changed:
                    execution.notice_observation_opportunity()
                execution.observe_decision_opportunities(refresh=True)
                stack.push_async_callback(reflex.close)
                triggers = stack.enter_context(ExitStack())
                triggers.callback(
                    perception.unsubscribe, perception.subscribe(("Threat",), reflex.observe)
                )
                bind_stop = getattr(activity, "bind_action_stop", None)
                if operations & {"MOVE", "ATTACK", "BRACE"}:
                    triggers.callback(perception.subscribe_frames(reflex.observe_damage_response))
                reflex.observe(perception.get("Threat"))
                if "SWIM" in operations:
                    triggers.callback(perception.subscribe_frames(reflex.observe_water))
                    if perception.body_frame is not None:
                        reflex.observe_water(perception.body_frame)
                persistence = Persistence(state, db, interval=interval, **(backup_options or {}))
                session = Session(
                    state,
                    session_id,
                    db,
                    perception,
                    operations,
                    execution,
                    persistence,
                    reflex,
                    profile,
                )
                if control:
                    await stack.enter_async_context(control(session, stop))
                await _serve(
                    world, session, stop, on_active, triggers,
                    bind_stop if callable(bind_stop) else None,
                )
            # Only the normal, fully closed path reaches the final Save Point.
            try:
                await persistence.checkpoint()
            except (OSError, sqlite3.Error) as exc:
                logging.warning("Final Save Point failed; retrying once: %s", exc)
                await asyncio.sleep(0.1)
                await persistence.checkpoint()
            trace.emit("runtime.final_save", session_id=session_id, generation=state.generation,
                       memory_checkpoint=persistence.last_memory)
