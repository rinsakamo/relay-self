"""CPU adapters. READY advertises only operations with actual handlers."""

import asyncio
import json
from dataclasses import dataclass
from time import time_ns
from typing import Protocol

from .chat import SpeechBinding
from .perception import Frame, State
from .think import ReplyInput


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


@dataclass(frozen=True)
class ObservedReceipt(Receipt):
    """An adapter-correlated result; sequence identifies its post-action frame."""

    operation: str
    target: str
    native_session: str
    before_sequence: int
    ack_sequence: int | None
    stop_sequence: int | None
    outcome: str

    def matches(self, skill, issued):
        if not (
            self.operation == skill.operation
            and self.target == skill.target
            and type(self.native_session) is str
            and self.native_session
            and type(self.before_sequence) is int
            and type(self.sequence) is int
            and issued < self.before_sequence < self.sequence
            and self.outcome in ("SUCCESS", "FAILED", "UNKNOWN")
        ):
            return False
        if (self.operation, self.outcome, self.reason) not in (
            ("MOVE", "SUCCESS", "OBSERVED_PROGRESS"),
            ("MOVE", "SUCCESS", "OBSERVED_ARRIVAL"),
            ("MOVE", "FAILED", "NO_OBSERVED_PROGRESS"),
            ("MOVE", "UNKNOWN", "TARGET_LOST"),
            ("REST", "SUCCESS", "RESTED_RECOVERED"),
            ("REST", "SUCCESS", "RESTED_NO_RECOVERY"),
            ("REST", "FAILED", "REST_INTERRUPTED"),
            ("EAT", "SUCCESS", "OBSERVED_CONSUMPTION"),
            ("ATTACK", "SUCCESS", "OBSERVED_HIT"),
        ):
            return False
        if self.operation == "REST":
            return self.ack_sequence is self.stop_sequence is None
        if (
            type(self.ack_sequence) is not int
            or not self.before_sequence < self.ack_sequence < self.sequence
        ):
            return False
        if self.operation == "MOVE":
            return (
                type(self.stop_sequence) is int
                and self.ack_sequence < self.stop_sequence < self.sequence
            )
        return self.operation in ("EAT", "ATTACK") and self.stop_sequence is None

    def corroborated(self, skill, before, after):
        if self.operation == "MOVE" and skill.meter == "StepOpen":
            # A negative result is still a claim about this exact target.
            if before is None or len(before) != 3 or before[1] is None:
                return False
            source = before[1]
            return (
                self.target == f"step:{source}" and before == (0, source, 1)
                and (
                    self.outcome == "UNKNOWN"
                    or after == (int(self.reason == "OBSERVED_ARRIVAL"), source, 0)
                )
            )
        if self.outcome != "SUCCESS" or self.operation == "MOVE":
            return True
        if self.operation == "REST" and skill.skill_id != "REST":
            return True  # Other skills own their own completion predicates.
        if before is None or None in before:
            return False
        if self.operation == "ATTACK":
            return len(before) == 3 and before[2] == 1 and self.target == f"{before[0]}:{before[1]}"
        if None in after or len(before) != 2 or len(after) != 2:
            return False
        if self.operation == "EAT":
            return after[0] > before[0] and after[1] == before[1] - 1
        return (
            before[1] == after[1] == 1
            and before[0] <= after[0]
            and (self.reason == "RESTED_RECOVERED") == (after[0] > before[0])
        )


@dataclass(frozen=True)
class ChatReceipt:
    ref: Ref
    binding: SpeechBinding
    status: str  # SENT, REJECTED (not sent), or UNKNOWN


class PreparationOutage(ConnectionError):
    """Backend transport failed before generation was dispatched."""


class PaperUnavailable(ConnectionError):
    """The loopback server was specifically identified as temporarily unavailable."""


class BodyTransportLost(ConnectionError):
    """The owned transport failed, not an authentication or protocol rejection."""


class ContextOverflow(ValueError):
    """The rendered request cannot fit the backend's context."""


class Inference(Protocol):
    # A successful reply includes positive evidence that this inference has stopped.
    # Losing the reply (including an exception) is not evidence of a free slot.
    @property
    def reply(self) -> asyncio.Future[str]: ...

    async def stop(self) -> bool:
        """Request cancellation if supported and confirm this request actually stopped."""
        ...


class Backend(Protocol):
    def begin_select(self, prompt: str, identifiers: tuple[str, ...]) -> Inference:
        """Return a handle before dispatching; a synchronous failure must not dispatch."""
        ...

    async def connect(self) -> None: ...
    async def close(self) -> None: ...


class ChatBackend(Backend, Protocol):
    def begin_reply(self, request: ReplyInput, *, max_tokens: int | None = None) -> Inference: ...


class WorldBody(Protocol):
    async def operate(self, operation: str, target: str, ref: Ref) -> Receipt: ...
    async def connect(self, self_id: str, session_id: str) -> frozenset[str]: ...
    async def observe(self) -> Frame: ...
    async def close(self) -> None: ...


class ChatWorldBody(WorldBody, Protocol):
    async def send_chat(self, binding: SpeechBinding, text: str, ref: Ref) -> ChatReceipt: ...


@dataclass
class MockInference:
    reply: asyncio.Task[str]

    async def stop(self) -> bool:
        # For the in-process adapter only, joining the task proves execution stopped.
        self.reply.cancel()
        await asyncio.gather(self.reply, return_exceptions=True)
        return True


class MockBackend:
    connected = False

    @property
    def restart_safe(self):
        return not self.connected

    def begin_select(self, prompt, identifiers):
        return MockInference(asyncio.create_task(self.select(prompt, identifiers)))

    def begin_reply(self, request, *, max_tokens=None):
        return MockInference(asyncio.create_task(self.reply(request)))

    async def reply(self, request):
        if not self.connected:
            raise ConnectionError("Backend disconnected")
        return json.dumps({"result": {"reply": "聞いてるよ。"}, "understanding_delta": None})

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
    @property
    def restart_safe(self):
        return not self.connected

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

    def __init__(
        self,
        *,
        hunger=12,
        health=16,
        bread=1,
        stationary=1,
        apple=None,
        return_margin=None,
        threat=None,
    ):
        super().__init__()
        self.hunger = hunger
        self.health = health
        self.bread = bread
        self.stationary = stationary
        self.apple = apple
        self.return_margin = return_margin
        self.at_shelter = 0
        self.threat = threat
        self.handlers = {"EAT": self.eat, "REST": self.rest}
        if return_margin is not None:
            self.handlers["MOVE"] = self.go_home
        if threat is not None:
            self.handlers["BRACE"] = self.brace
        self.resources = {"EAT": "hands", "REST": "posture", "MOVE": "posture", "BRACE": "hands"}
        self.held = set()
        self.rejected = set()

    async def before_apply(self, operation):
        """CPU fixture hook; ordinary mock operations complete without waiting."""

    async def operate(self, operation, target, ref):
        if not self.connected or (ref.self_id, ref.session_id) != self.identity:
            return Receipt(ref, None, "STALE")
        resource = self.resources.get(operation)
        if operation not in self.handlers:
            return Receipt(ref, None, "REJECTED")
        if resource in self.held:
            self.rejected.add(operation)
            self.publish()
            return Receipt(ref, None, "BUSY")
        self.held.add(resource)
        try:
            await self.before_apply(operation)
            return await super().operate(operation, target, ref)
        finally:
            self.held.remove(resource)
            if self.connected and any(self.resources[o] == resource for o in self.rejected):
                self.publish()

    def states(self):
        return (
            State("BodyHealth", self.health),
            State("BodyHunger", self.hunger),
            State("Inventory", self.bread, "bread"),
            State("Stationary", self.stationary),
            *((State("Inventory", self.apple, "apple"),) if self.apple is not None else ()),
            *(
                (State("ReturnMargin", self.return_margin), State("AtShelter", self.at_shelter))
                if self.return_margin is not None
                else ()
            ),
            *((State("Threat", self.threat),) if self.threat is not None else ()),
            *(
                State("BodyBusy", int(self.resources[o] in self.held), o)
                for o in sorted(self.rejected)
            ),
        )

    def eat(self, target):
        if target not in ("bread", "apple") or self.hunger is None or self.hunger >= 20:
            return False
        quantity = getattr(self, target)
        if not quantity:
            return False
        setattr(self, target, quantity - 1)
        self.hunger = min(20, self.hunger + 8)
        return True

    def rest(self, target):
        if target != "self" or not self.stationary or self.health is None or self.health >= 20:
            return False
        self.health = min(20, self.health + 4)
        return True

    def go_home(self, target):
        if target != "shelter" or self.return_margin is None or self.return_margin >= 5:
            return False
        self.at_shelter = 1
        self.return_margin = 10
        return True

    def brace(self, target):
        if target != "self" or self.threat != 1:
            return False
        self.threat = 0
        return True
