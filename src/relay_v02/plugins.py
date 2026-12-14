"""CPU adapters. READY advertises only operations with actual handlers."""

import asyncio
from time import time_ns
from typing import Protocol

from .perception import Frame, State


class Backend(Protocol):
    async def connect(self) -> None: ...
    async def close(self) -> None: ...


class WorldBody(Protocol):
    async def connect(self, self_id: str, session_id: str) -> frozenset[str]: ...
    async def observe(self) -> Frame: ...
    async def close(self) -> None: ...


class MockBackend:
    connected = False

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
        self.frames.put_nowait(
            Frame(
                self_id,
                session_id,
                1,
                time_ns() // 1_000_000,
                (State("BodyHealth", 20), State("BodyHunger", 12)),
            )
        )
        return frozenset(self.handlers)

    async def observe(self):
        if not self.connected:
            raise ConnectionError("WorldBody disconnected")
        return await self.frames.get()

    async def close(self):
        self.connected = False
