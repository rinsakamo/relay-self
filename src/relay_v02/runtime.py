"""One event loop. No scheduler or decision policy."""

import asyncio
import logging
import sqlite3
from contextlib import AsyncExitStack, ExitStack, nullcontext
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from .budget import BudgetTargets
from .decision import Capability, Cognition, Context, Schema
from .execution import Action, Execution
from .memory import Memory, memory
from .perception import Perception
from .persistence import Persistence
from .plugins import Backend, WorldBody
from .profile import Measurements, ProfilePreparation
from .reflex import Reflex
from .storage import Individual, exclusive, restore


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


async def ingest(world, perception):
    frame = await world.observe()
    if frame.body_change is not None:
        raise ConnectionError("WorldBody changed before activation")
    perception.receive(frame)
    await asyncio.sleep(0)


async def receive(world, session):
    p = session.perception
    while True:
        frame = await world.observe()
        if p.receive(frame) and frame.body_change is not None:
            session.individual.continuity.record(
                p.session_id,
                "BODY_" + frame.body_change,
                "Perception",
                dict(target="self", body_epoch=p.body_epoch, frame_sequence=p.sequence),
            )
            if not p.body_available:
                session.reflex.cancel_running()
                async with asyncio.timeout(10):
                    await session.execution.invalidate_body()
                    await session.reflex.close()
            else:
                session.execution.capability.operations = session.supported_operations
                session.reflex.observe(p.get("Threat"))
                session.execution.pending.set()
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
        await backend.connect()
        profile = await profile_preparation.prepare(backend) if profile_preparation else None
        if budget_targets is not None:
            cognition.configure_budgets(budget_targets.resolve(profile))
        first = asyncio.Event()

        def first_self_meter(observation):
            if observation.state.subject == "self":
                first.set()

        token = perception.subscribe({"BodyHealth", "BodyHunger"}, first_self_meter)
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
        quiesce_reflex()
        cognition.shutdown()
        persistence.wake.set()
        execution.pending.set()
        # TaskGroup owns child exceptions and cancellation. Only wait for completion here.
        await asyncio.wait((worker,))
        cancelling_reader = not reader.cancelling() and reader.cancel()
        await session.reflex.close()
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
    # Explicit DEV fixture policy only; no launcher default or additional authority.
    dev_counter_min_health: int | None = None,
):
    if budget_targets is not None and (
        not isinstance(budget_targets, BudgetTargets) or profile_preparation is None
    ):
        raise ValueError("cognition budgets require configured targets and Profile preparation")
    with nullcontext() if locked else exclusive(root):
        state = restore(root)
        session_id = str(uuid4())
        perception = Perception(state.self_id, session_id)
        with memory(root, state.self_id) as db:
            async with AsyncExitStack() as stack:
                stack.callback(state.continuity.subscribe(db.accept))
                cap = Capability(perception, db)
                schema = Schema(cap.replace)
                context = Context(state, cap)
                cognition = Cognition(context, backend, stop)
                action = Action(world, cap)
                execution = Execution(cap, cognition, action, state.continuity)
                reflex = Reflex(
                    action, state.continuity, stop,
                    on_terminal=execution.recheck_body_availability,
                    counter_min_health=dev_counter_min_health,
                )
                stack.callback(
                    perception.unsubscribe, perception.subscribe(schema.rules, schema.observe)
                )
                stack.callback(context.subscribe(execution.pending.set))
                stack.callback(
                    perception.subscribe_frames(
                        lambda frame: schema.observe_speech(frame, execution.pending.set)
                    )
                )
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
                cap.operations = operations
                stack.push_async_callback(reflex.close)
                triggers = stack.enter_context(ExitStack())
                triggers.callback(
                    perception.unsubscribe, perception.subscribe(("Threat",), reflex.observe)
                )
                bind_stop = getattr(world, "bind_dev_attack_stop", None)
                counter = dev_counter_min_health is not None and "ATTACK" in operations
                if counter:
                    if not callable(bind_stop):
                        raise ValueError("DEV counter requires an ATTACK stop boundary")
                    triggers.callback(perception.subscribe_frames(reflex.observe_damage))
                reflex.observe(perception.get("Threat"))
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
