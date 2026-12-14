"""One event loop. No scheduler or decision policy."""

import asyncio
from contextlib import AsyncExitStack, nullcontext
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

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


async def receive(world, perception):
    while True:
        perception.receive(await world.observe())
        await asyncio.sleep(0)


async def bootstrap(state, backend, world, perception, stack, timeout, profile_preparation):
    async with asyncio.timeout(timeout):
        await backend.connect()
        profile = await profile_preparation.prepare(backend) if profile_preparation else None
        first = asyncio.Event()
        token = perception.subscribe({"BodyHealth", "BodyHunger"}, lambda _: first.set())
        try:
            stack.push_async_callback(world.close)
            operations = await world.connect(state.self_id, perception.session_id)
            while not first.is_set():
                perception.receive(await world.observe())
                await asyncio.sleep(0)
            return operations, profile
        finally:
            perception.unsubscribe(token)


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
):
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
                reflex = Reflex(action, state.continuity)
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
                ready = asyncio.create_task(
                    bootstrap(
                        state, backend, world, perception, stack, timeout, profile_preparation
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
                stack.callback(
                    perception.unsubscribe, perception.subscribe(("Threat",), reflex.observe)
                )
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
                async with asyncio.TaskGroup() as tasks:
                    tasks.create_task(db.consume())
                    reader = tasks.create_task(receive(world, perception))
                    saver = tasks.create_task(persistence.serve(stop))
                    on_active(session)
                    worker = tasks.create_task(execution.serve(stop))
                    await stop.wait()
                    cognition.shutdown()
                    persistence.wake.set()
                    execution.pending.set()
                    await worker
                    reader.cancel()
                    await reflex.close()
                    await saver
                    await db.queue.put(None)
            await persistence.checkpoint()
