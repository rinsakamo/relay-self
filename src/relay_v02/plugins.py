"""CPU adapters. READY advertises only operations with actual handlers."""

import asyncio
import json
from dataclasses import dataclass
from time import time_ns
from typing import Protocol

from .perception import Frame, State


@dataclass(frozen=True)
class Ref:
    self_id: str
    session_id: str
    run_id: str
    request_id: str


@dataclass(frozen=True)
class Receipt:
    ref: Ref
    sequence: int | None
    reason: str


class Backend(Protocol):
    async def select(self, prompt: str, identifiers: tuple[str, ...]) -> str: ...
    async def connect(self) -> None: ...
    async def close(self) -> None: ...


class WorldBody(Protocol):
    async def operate(self, operation: str, target: str, ref: Ref) -> Receipt: ...
    async def connect(self, self_id: str, session_id: str) -> frozenset[str]: ...
    async def observe(self) -> Frame: ...
    async def close(self) -> None: ...


class MockBackend:
    connected = False

    async def select(self, prompt, identifiers):
        if not self.connected:
            raise ConnectionError("Backend disconnected")
        options = json.loads(prompt)["options"]
        return max(identifiers, key=lambda k: -1 if options[k] == "DEFER" else options[k]["score"])

    async def connect(self):
        self.connected = True

    async def close(self):
        self.connected = False


class MockWorldBody:
    def __init__(self):
        self.frames = asyncio.Queue()
        self.connected = False
        self.handlers = {}

    async def connect(self, self_id, session_id):
        self.connected = True
        self.identity = (self_id, session_id)
        self.sequence = 0
        self.publish()
        return frozenset(self.handlers)

    def states(self):
        return (State("BodyHealth", 20), State("BodyHunger", 12))

    def publish(self):
        self.sequence += 1
        self.frames.put_nowait(
            Frame(*self.identity, self.sequence, time_ns() // 1_000_000, self.states())
        )
        return self.sequence

    async def operate(self, operation, target, ref):
        if not self.connected or (ref.self_id, ref.session_id) != self.identity:
            return Receipt(ref, None, "STALE")
        handler = self.handlers.get(operation)
        if not handler or not handler(target):
            return Receipt(ref, None, "REJECTED")
        return Receipt(ref, self.publish(), "APPLIED")

    async def observe(self):
        if not self.connected:
            raise ConnectionError("WorldBody disconnected")
        return await self.frames.get()

    async def close(self):
        self.connected = False


class SurvivalWorld(MockWorldBody):
    """One stationary CPU body. Only the adapter mutates the simulated world."""

    def __init__(self, *, hunger=12, health=16, bread=1, stationary=1):
        super().__init__()
        self.hunger = hunger
        self.health = health
        self.bread = bread
        self.stationary = stationary
        self.handlers = {"EAT": self.eat, "REST": self.rest}

    def states(self):
        return (
            State("BodyHealth", self.health),
            State("BodyHunger", self.hunger),
            State("Inventory", self.bread, "bread"),
            State("Stationary", self.stationary),
        )

    def eat(self, target):
        if target != "bread" or not self.bread or self.hunger is None or self.hunger >= 20:
            return False
        self.bread -= 1
        self.hunger = min(20, self.hunger + 8)
        return True

    def rest(self, target):
        if target != "self" or not self.stationary or self.health is None or self.health >= 20:
            return False
        self.health = min(20, self.health + 4)
        return True
