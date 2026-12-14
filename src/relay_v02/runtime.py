"""One event loop. No scheduler or decision policy."""

import asyncio
import logging
import sqlite3
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from .decision import Capability, Cognition, Context, Schema
from .execution import Action, Execution
from .memory import Memory, memory
from .perception import Perception
from .plugins import Backend, WorldBody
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


async def receive(world, perception):
    while True:
        perception.receive(await world.observe())
        await asyncio.sleep(0)


async def autosave(state, db, stop, interval):
    failures = 0
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), interval)
            return
        except TimeoutError:
            pass
        if stop.is_set():
            return
        # Take a local copy on the loop. Join the writer before closing the DB,
        # including on reader failure or cancellation.
        writer = asyncio.create_task(asyncio.to_thread(state.save, db, state.snapshot()))
        try:
            await asyncio.shield(writer)
            failures = 0
        except asyncio.CancelledError:
            await writer
            raise
        except (OSError, sqlite3.Error) as error:
            failures += 1
            logging.warning("Save Point failed (%d): %s", failures, error)
            if failures >= 3:
                raise


async def bootstrap(state, backend, world, perception, stack, timeout):
    async with asyncio.timeout(timeout):
        await backend.connect()
        first = asyncio.Event()
        token = perception.subscribe({"BodyHealth", "BodyHunger"}, lambda _: first.set())
        try:
            stack.push_async_callback(world.close)
            operations = await world.connect(state.self_id, perception.session_id)
            while not first.is_set():
                perception.receive(await world.observe())
                await asyncio.sleep(0)
            return operations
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
):
    with exclusive(root):
        state = restore(root)
        session_id = str(uuid4())
        perception = Perception(state.self_id, session_id)
        with memory(root, state.self_id) as db:
            async with AsyncExitStack() as stack:
                stack.callback(state.continuity.subscribe(db.accept))
                cap = Capability(perception, db)
                schema = Schema(cap.replace)
                context = Context(state, cap)
                cognition = Cognition(context, backend)
                action = Action(world, cap)
                execution = Execution(cap, cognition, action, state.continuity)
                reflex = Reflex(action, state.continuity)
                stack.callback(
                    perception.unsubscribe, perception.subscribe(schema.rules, schema.observe)
                )
                stack.callback(context.subscribe(execution.pending.set))
                stack.push_async_callback(backend.close)
                ready = asyncio.create_task(
                    bootstrap(state, backend, world, perception, stack, timeout)
                )
                stopping = asyncio.create_task(stop.wait())
                try:
                    await asyncio.wait((ready, stopping), return_when=asyncio.FIRST_COMPLETED)
                    if stop.is_set():
                        return
                    operations = ready.result()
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
                session = Session(state, session_id, db, perception, operations, execution)
                async with asyncio.TaskGroup() as tasks:
                    tasks.create_task(db.consume())
                    reader = tasks.create_task(receive(world, perception))
                    tasks.create_task(autosave(state, db, stop, interval))
                    on_active(session)
                    worker = tasks.create_task(execution.serve(stop))
                    await stop.wait()
                    execution.pending.set()
                    await worker
                    reader.cancel()
                    await reflex.close()
                    await db.queue.put(None)
            state.save(db, state.snapshot())
