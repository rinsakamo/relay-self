"""CPU adapters. READY advertises only operations with actual handlers."""

import asyncio
import json
from dataclasses import dataclass, field
from time import time_ns
from typing import Protocol

from .agro import AGRO_OPERATIONS, AGRO_REASONS, corroborates_agro
from .chat import SpeechBinding
from .creation import CREATE_OPERATIONS, CREATE_REASONS, corroborates_creation
from .equipment import EQUIPMENT_EFFECTS, EQUIPMENT_REASONS, equipment_confirmed, equipment_effect
from .look import LOOK_REASON, look_correlated
from .menu import MENU_OPERATIONS, MENU_REASONS
from .perception import Frame, State
from .release import DROP_REASON, corroborates_drop
from .sleep import witnessed_sleep
from .survival import REFLEX_OXYGEN_LIMIT
from .think import ReplyInput
from .walk import ApproachArrival, ItemCollection, ReflexInput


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
class ReflexMoveReceipt(Receipt):
    """Correlated START and independently released input, not arrival."""
    native_session: str
    before_sequence: int
    start_sequence: int
    stop_sequence: int
    reflex_input: ReflexInput


@dataclass(frozen=True)
class AttackPreflightRefusal(Receipt):
    """No-effect refusal associated with an already observed Body frame.

    sequence stays None: the observation is not an effect receipt.
    """
    target: str
    native_session: str
    observed_sequence: int


@dataclass(frozen=True)
class MoveRouteRefusal(Receipt):
    """Confirmed START refusal; never an execution or authority receipt."""
    route_key: str | None = None


@dataclass(frozen=True)
class DestinationMoveReceipt(Receipt):
    """One fixed-place MOVE after bounded, individually settled body segments."""

    target: str
    native_session: str
    outcome: str
    segments: int
    cause: str | None = field(default=None, kw_only=True)


@dataclass(frozen=True)
class TrackedMoveReceipt(DestinationMoveReceipt):
    arrival: ApproachArrival | None = None
    collection: ItemCollection | None = field(default=None, kw_only=True)


@dataclass(frozen=True)
class FrontierMoveReceipt(DestinationMoveReceipt):
    """Scoped movement evidence; the distance is measured, not a known destination."""

    forward: float
    horizontal_distance: float
    pose_confirmed: bool = True  # False: raw displacement, not credited MOVE progress.
    # Only the physical adapter's independently correlated release path can
    # establish this when the terminal pose/effect itself is unconfirmed.
    control_released: bool = field(default=False, kw_only=True)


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
    observed_effect_sequence: int | None = None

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
            and (self.operation == "SLEEP" or self.observed_effect_sequence is None)
        ):
            return False
        effect_reasons = CREATE_REASONS | EQUIPMENT_REASONS | AGRO_REASONS | MENU_REASONS
        if self.operation in effect_reasons:
            return (
                self.outcome == "SUCCESS" and self.reason == effect_reasons[self.operation]
                and type(self.ack_sequence) is int
                and self.before_sequence < self.ack_sequence < self.sequence
                and self.stop_sequence is None
            )
        if (self.operation, self.outcome, self.reason) not in (
            ("SWIM", "SUCCESS", "OBSERVED_BREATHABLE_ESCAPE"),
            ("MOVE", "SUCCESS", "OBSERVED_PROGRESS"),
            ("MOVE", "SUCCESS", "OBSERVED_ARRIVAL"),
            ("MOVE", "FAILED", "NO_OBSERVED_PROGRESS"),
            ("MOVE", "UNKNOWN", "TARGET_LOST"),
            ("MOVE", "UNKNOWN", "MOVE_POSE_UNCONFIRMED"),
            ("REST", "SUCCESS", "RESTED_RECOVERED"),
            ("REST", "SUCCESS", "RESTED_NO_RECOVERY"),
            ("REST", "FAILED", "REST_INTERRUPTED"),
            ("EAT", "SUCCESS", "OBSERVED_CONSUMPTION"),
            ("ATTACK", "SUCCESS", "OBSERVED_HIT"),
            ("BRACE", "SUCCESS", "OBSERVED_DEFENSE"),
            ("DIG", "SUCCESS", "OBSERVED_BLOCK_REMOVAL"),
            ("ACQUIRE", "SUCCESS", "OBSERVED_PICKUP"),
            ("SLEEP", "SUCCESS", "OBSERVED_SLEEP"),
            ("DROP", "SUCCESS", DROP_REASON),
            ("LOOK", "SUCCESS", LOOK_REASON),
        ):
            return False
        if self.operation in ("REST", "ACQUIRE"):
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
        if self.operation == "SLEEP":
            witness = self.observed_effect_sequence
            return (
                type(witness) is int and self.ack_sequence < witness < self.sequence
                and (self.stop_sequence is None or type(self.stop_sequence) is int
                     and witness < self.stop_sequence < self.sequence)
            )
        return self.operation in ("EAT", "ATTACK", "DIG", "DROP", "LOOK", "SWIM", "BRACE") and self.stop_sequence is None

    def corroborated(self, skill, before, after, observed=None):
        if self.operation == "BRACE":
            return (skill.meter == "DefenseAvailable" and before == (True, None)
                    and after is not None and len(after) == 2 and after[1] is True)
        if self.operation == "SWIM":
            return (before is not None and after is not None and after[0] == 0 and (
                self.target == "surface" and before[0] == before[1] == 1 and (
                    before[3] == 1 or len(before) == 5 and type(before[4]) in (int, float)
                    and 0 <= before[4] <= REFLEX_OXYGEN_LIMIT)
                or self.target == "shore" and before[0] == 0 and before[1] == 1 and before[3] == 2
                and after[1] == 0 and after[2] == 1))
        if self.operation in MENU_OPERATIONS:
            return before == (True, False) and after is not None and after[1] is True
        if self.operation in AGRO_OPERATIONS:
            return corroborates_agro(
                self.operation, self.target, before, after, f"{self.ref.request_id}:before",
            )
        if self.operation == "DROP":
            return corroborates_drop(self.target, before, after)
        if self.operation == "SLEEP":
            return witnessed_sleep(self.target, before, observed, after)
        if self.operation in EQUIPMENT_EFFECTS:
            return equipment_confirmed(
                self.operation, self.target, before, after,
                f"{self.ref.request_id}:{equipment_effect(self.operation, before)}",
            )
        if self.operation in CREATE_OPERATIONS:
            return corroborates_creation(self.operation, before, after, self.target)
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
        if self.operation == "LOOK":
            return look_correlated(self.target, before, after, f"{self.ref.request_id}:before")
        if self.operation in ("DIG", "ACQUIRE"):
            return before == (True, False) and after == (False, True)
        if self.outcome != "SUCCESS" or self.operation == "MOVE":
            return True
        if self.operation == "REST" and skill.skill_id != "REST":
            return True  # Other skills own their own completion predicates.
        if before is None or None in before:
            return False
        if self.operation == "ATTACK":
            if skill.meter == "Mob":
                return before == (True,)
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


@dataclass(frozen=True)
class ChatPlaybackPolicy:
    """Optional Body contract: complete actual presentation, not dispatch."""

    timeout_seconds: float

    def __post_init__(self):
        if (type(self.timeout_seconds) not in (int, float)
                or not 2 <= self.timeout_seconds <= 180):
            raise ValueError("invalid playback timeout")


@dataclass(frozen=True)
class PresentationReceipt(ChatReceipt):
    """Typed presentation outcome; renderer lifecycle is not acoustic proof."""

    completed_segments: int
    rendered: bool
    playback_confirmed: bool = False
    expression_reported: bool | None = None

    def __post_init__(self):
        if ((self.expression_reported is not None and type(self.expression_reported) is not bool)
                or (self.expression_reported is True and not self.rendered)
                or type(self.playback_confirmed) is not bool
                or self.status != ("SENT" if self.playback_confirmed else "UNKNOWN")
                or type(self.completed_segments) is not int
                or not 1 <= self.completed_segments <= 512 or type(self.rendered) is not bool):
            raise ValueError("invalid presentation receipt")


class PreparationOutage(ConnectionError):
    """Backend transport failed before generation was dispatched."""


class PaperUnavailable(ConnectionError):
    """The loopback server was specifically identified as temporarily unavailable."""


class BodyTransportLost(ConnectionError):
    """The owned transport failed, not an authentication or protocol rejection."""


class ContextOverflow(ValueError):
    """The rendered request cannot fit the backend's context."""


class PreDispatchContextOverflow(ContextOverflow):
    """Adapter proved the context limit before starting generation."""


class Inference(Protocol):
    # A successful reply includes positive evidence that this inference has stopped.
    # Losing the reply (including an exception) is not evidence of a free slot.
    # An adapter without active generation cancellation may expose the optional
    # read-only boolean drain_pending for its dispatched, unresolved handle.
    # Cognition then holds that handle through the original request's deadline
    # plus its stop-proof allowance, never through a new inference window.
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


@dataclass(frozen=True)
class BodyBindings:
    """Explicit owners for a composed World Body.

    A simple Body still owns both routes itself. This binding is not another
    Runtime, writer, connection, identity store or Channel selector.
    """
    activity: WorldBody
    communication: WorldBody


def _body_bindings(world):
    binding = getattr(world, "body_bindings", None)
    if binding is not None and type(binding) is not BodyBindings:
        raise ValueError("invalid World Body bindings")
    return binding


def activity_owner(world: WorldBody) -> WorldBody:
    binding = _body_bindings(world)
    return world if binding is None else binding.activity


def communication_owner(world: WorldBody, speech_binding=None) -> WorldBody:
    binding = _body_bindings(world)
    if binding is None:
        return world
    channel = speech_binding.channel if speech_binding is not None else None
    if channel is not None and channel.kind == "WORLD":
        return binding.activity
    return binding.communication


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
        if request.shared_context:
            if request.binding.talk is not None:
                return json.dumps({"next": "END",
                                   "say": {"kind": "OPEN", "refs": [], "speech": "聞いてるよ。",
                                           **({"expression": None} if request.chat_expressions else {})},
                                   **({"claim": None} if request.dialogue_claim_enabled else {})})
            return json.dumps({"result": {"purpose": "SOCIAL", "basis": "NONE",
                                          "language": "ja", "refs": [], "speech": "聞いてるよ。",
                                          **({"expression": None} if request.chat_expressions else {})},
                               "understanding_delta": None,
                               **({"dialogue_claim": None} if request.dialogue_claim_enabled else {})})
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
