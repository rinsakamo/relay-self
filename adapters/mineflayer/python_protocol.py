from __future__ import annotations

import json
import math
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Union

from relay_self.provenance import Provenance

MINEFLAYER_VERSION = "4.39.0"
MINEFLAYER_PROVENANCE_SOURCE = "mineflayer"
MINEFLAYER_NEARBY_ENTITY_SOURCE_SCOPE = "mineflayer_entity_registry"
MINEFLAYER_NEARBY_ENTITY_MAX_DISTANCE = 16.0
MINEFLAYER_NEARBY_ENTITY_MAX_ENTITIES = 16

_OBSERVATION_KINDS = frozenset(
    {
        "spawn",
        "health",
        "time",
        "inventory",
        "entities",
        "entity_renewed",
        "move",
        "forcedMove",
        "probe",
        "death",
        "respawn",
    }
)
_EFFECTS = frozenset(
    {
        "set_control",
        "clear_controls",
        "equip_item",
        "consume_held",
        "look",
        "attack_entity",
    }
)
_EFFECT_RESULTS = frozenset({"applied", "rejected"})
_CONTROLS = frozenset(
    {"forward", "back", "left", "right", "jump", "sprint", "sneak"}
)


class MineflayerAdapterProtocolError(ValueError):
    """Raised when the target-local Mineflayer JSONL protocol is malformed."""


@dataclass(frozen=True, slots=True)
class MineflayerLaunchConfig:
    host: str = "127.0.0.1"
    port: int = 25565
    username: str = "RelaySelf"
    version: str | None = None
    chat: str = "off"
    move: str = "off"

    def __post_init__(self) -> None:
        _require_text("host", self.host)
        _require_port(self.port)
        _require_text("username", self.username)
        if self.version is not None:
            _require_text("version", self.version)
        if self.chat != "off" and (
            self.chat not in ("receive", "reply_public")
            or self.host != "127.0.0.1"
            or self.port == 25565
            or self.version != "1.21.8"
        ):
            raise MineflayerAdapterProtocolError("chat requires an isolated supported DEV world")

        if self.move != "off" and (
            self.move != "adjacent_once"
            or self.host != "127.0.0.1"
            or self.port == 25565
            or self.version != "1.21.8"
        ):
            raise MineflayerAdapterProtocolError("adjacent_once requires isolated DEV")

    def argv(
        self,
        bridge_path: str | Path,
        *,
        node_executable: str = "node",
    ) -> tuple[str, ...]:
        _require_text("node_executable", node_executable)
        path = str(bridge_path)
        _require_text("bridge_path", path)
        values = [
            node_executable,
            path,
            "--host",
            self.host,
            "--port",
            str(self.port),
            "--username",
            self.username,
        ]
        if self.version is not None:
            values.extend(["--version", self.version])
        if self.chat != "off":
            values.extend(["--chat", self.chat])
        if self.move != "off":
            values.extend(["--move", self.move])
        return tuple(values)


@dataclass(frozen=True, slots=True)
class MineflayerPosition:
    x: float
    y: float
    z: float

    def __post_init__(self) -> None:
        _require_number("position.x", self.x)
        _require_number("position.y", self.y)
        _require_number("position.z", self.z)


def mineflayer_yaw_to_target(
    current: MineflayerPosition,
    target: MineflayerPosition,
) -> float:
    """Map a target position into Mineflayer's target-native yaw convention."""

    if not isinstance(current, MineflayerPosition):
        raise MineflayerAdapterProtocolError(
            "current position must be MineflayerPosition"
        )
    if not isinstance(target, MineflayerPosition):
        raise MineflayerAdapterProtocolError(
            "target position must be MineflayerPosition"
        )
    dx = target.x - current.x
    dz = target.z - current.z
    if dx == 0 and dz == 0:
        raise MineflayerAdapterProtocolError(
            "cannot compute Mineflayer yaw for the current horizontal position"
        )
    return math.atan2(-dx, -dz)


@dataclass(frozen=True, slots=True)
class MineflayerTime:
    time_of_day: int
    day: int
    is_day: bool

    def __post_init__(self) -> None:
        _require_non_negative_int("time_of_day", self.time_of_day)
        _require_non_negative_int("day", self.day)
        _require_bool("is_day", self.is_day)


@dataclass(frozen=True, slots=True)
class MineflayerInventoryItem:
    name: str
    count: int
    slot: int

    def __post_init__(self) -> None:
        _require_text("inventory item name", self.name)
        _require_non_negative_int("inventory item count", self.count)
        _require_non_negative_int("inventory item slot", self.slot)


@dataclass(frozen=True, slots=True)
class MineflayerEntityFact:
    entity_id: int
    name: str | None
    entity_type: str | None
    distance: float
    position: MineflayerPosition

    def __post_init__(self) -> None:
        _require_non_negative_int("entity id", self.entity_id)
        if self.name is not None:
            _require_text("entity name", self.name)
        if self.entity_type is not None:
            _require_text("entity type", self.entity_type)
        _require_non_negative_number("entity distance", self.distance)
        if not isinstance(self.position, MineflayerPosition):
            raise MineflayerAdapterProtocolError(
                "entity position must be MineflayerPosition"
            )


@dataclass(frozen=True, slots=True)
class MineflayerNearbyEntitiesCoverage:
    source_scope: str
    max_distance: float
    max_entities: int
    candidate_count: int
    truncated: bool

    def __post_init__(self) -> None:
        _require_text("nearby entity source_scope", self.source_scope)
        if self.source_scope != MINEFLAYER_NEARBY_ENTITY_SOURCE_SCOPE:
            raise MineflayerAdapterProtocolError(
                "nearby entity source_scope must identify Mineflayer's entity registry"
            )
        _require_non_negative_number("nearby entity max_distance", self.max_distance)
        _require_non_negative_int("nearby entity max_entities", self.max_entities)
        if self.max_distance != MINEFLAYER_NEARBY_ENTITY_MAX_DISTANCE:
            raise MineflayerAdapterProtocolError(
                "nearby entity max_distance changed from the adapter contract"
            )
        if self.max_entities != MINEFLAYER_NEARBY_ENTITY_MAX_ENTITIES:
            raise MineflayerAdapterProtocolError(
                "nearby entity max_entities changed from the adapter contract"
            )
        _require_non_negative_int(
            "nearby entity candidate_count",
            self.candidate_count,
        )
        _require_bool("nearby entity truncated", self.truncated)


@dataclass(frozen=True, slots=True)
class MineflayerActor:
    entity_id: int
    spawn_seq: int

    def __post_init__(self) -> None:
        _require_non_negative_int("controlled actor ID", self.entity_id)
        _require_non_negative_int("controlled actor spawn", self.spawn_seq)
        if self.spawn_seq == 0:
            raise MineflayerAdapterProtocolError("controlled actor requires a spawn")


@dataclass(frozen=True, slots=True)
class MineflayerFooting:
    """Only one measured cardinal offset. No coordinate or action command."""

    source_seq: int
    dx: int
    dz: int
    issued: bool

    def __post_init__(self):
        if (
            type(self.source_seq) is not int or not 0 < self.source_seq < 2**53
            or type(self.dx) is not int or type(self.dz) is not int
            or abs(self.dx) + abs(self.dz) != 1 or type(self.issued) is not bool
        ):
            raise MineflayerAdapterProtocolError("invalid adjacent footing")


@dataclass(frozen=True, slots=True)
class MineflayerSnapshot:
    health: float
    food: float
    food_saturation: float
    oxygen_level: float | None
    position: MineflayerPosition
    time: MineflayerTime | None
    inventory: tuple[MineflayerInventoryItem, ...]
    nearby_entities: tuple[MineflayerEntityFact, ...]
    nearby_entities_coverage: MineflayerNearbyEntitiesCoverage
    # Missing on historical streams. No operation may infer a grant from omission.
    hand_ready: bool = False
    nearby_ready: bool = False
    actor: MineflayerActor | None = None
    footing: MineflayerFooting | None = None

    def __post_init__(self) -> None:
        if self.footing is not None and not isinstance(self.footing, MineflayerFooting):
            raise MineflayerAdapterProtocolError("untyped adjacent footing")
        if self.actor is not None and not isinstance(self.actor, MineflayerActor):
            raise MineflayerAdapterProtocolError("invalid controlled actor")
        _require_bool("hand readiness", self.hand_ready)
        _require_bool("nearby readiness", self.nearby_ready)
        _require_non_negative_number("health", self.health)
        _require_non_negative_number("food", self.food)
        _require_non_negative_number("food_saturation", self.food_saturation)
        if self.oxygen_level is not None:
            _require_non_negative_number("oxygen_level", self.oxygen_level)
        if not isinstance(self.position, MineflayerPosition):
            raise MineflayerAdapterProtocolError(
                "snapshot position must be MineflayerPosition"
            )
        if self.time is not None and not isinstance(self.time, MineflayerTime):
            raise MineflayerAdapterProtocolError(
                "snapshot time must be MineflayerTime or None"
            )
        if not isinstance(self.inventory, tuple) or not all(
            isinstance(item, MineflayerInventoryItem) for item in self.inventory
        ):
            raise MineflayerAdapterProtocolError(
                "snapshot inventory must be MineflayerInventoryItem tuple"
            )
        if not isinstance(self.nearby_entities, tuple) or not all(
            isinstance(entity, MineflayerEntityFact)
            for entity in self.nearby_entities
        ):
            raise MineflayerAdapterProtocolError(
                "snapshot nearby_entities must be MineflayerEntityFact tuple"
            )
        if not isinstance(
            self.nearby_entities_coverage,
            MineflayerNearbyEntitiesCoverage,
        ):
            raise MineflayerAdapterProtocolError(
                "snapshot nearby_entities_coverage must be "
                "MineflayerNearbyEntitiesCoverage"
            )
        coverage = self.nearby_entities_coverage
        observed_count = len(self.nearby_entities)
        if observed_count > coverage.max_entities:
            raise MineflayerAdapterProtocolError(
                "snapshot nearby_entities exceeds declared max_entities"
            )
        if coverage.candidate_count < observed_count:
            raise MineflayerAdapterProtocolError(
                "nearby entity candidate_count cannot be smaller than observed count"
            )
        if coverage.truncated:
            if (
                coverage.candidate_count <= coverage.max_entities
                or observed_count != coverage.max_entities
            ):
                raise MineflayerAdapterProtocolError(
                    "truncated nearby entity coverage is inconsistent with counts"
                )
        elif coverage.candidate_count != observed_count:
            raise MineflayerAdapterProtocolError(
                "non-truncated nearby entity coverage must include every candidate"
            )


@dataclass(frozen=True, slots=True)
class MineflayerMessage:
    session_id: str
    seq: int

    def __post_init__(self) -> None:
        _require_text("session_id", self.session_id)
        _require_seq(self.seq)

    @property
    def provenance(self) -> Provenance:
        return Provenance(
            source=MINEFLAYER_PROVENANCE_SOURCE,
            reference=f"{self.session_id}:{self.seq}",
        )


@dataclass(frozen=True, slots=True)
class MineflayerAdapterStarted(MineflayerMessage):
    mineflayer_version: str
    config: MineflayerLaunchConfig

    def __post_init__(self) -> None:
        MineflayerMessage.__post_init__(self)
        _require_text("mineflayer_version", self.mineflayer_version)
        if self.mineflayer_version != MINEFLAYER_VERSION:
            raise MineflayerAdapterProtocolError(
                "unexpected Mineflayer version: "
                f"{self.mineflayer_version}; expected {MINEFLAYER_VERSION}"
            )
        if not isinstance(self.config, MineflayerLaunchConfig):
            raise MineflayerAdapterProtocolError(
                "adapter config must be MineflayerLaunchConfig"
            )


@dataclass(frozen=True, slots=True)
class MineflayerObservation(MineflayerMessage):
    kind: str
    snapshot: MineflayerSnapshot
    request_id: str | None = None

    def __post_init__(self) -> None:
        MineflayerMessage.__post_init__(self)
        if self.kind not in _OBSERVATION_KINDS:
            raise MineflayerAdapterProtocolError(
                f"unsupported observation kind: {self.kind}"
            )
        if not isinstance(self.snapshot, MineflayerSnapshot):
            raise MineflayerAdapterProtocolError(
                "observation snapshot must be MineflayerSnapshot"
            )
        step, row = self.snapshot.footing, self.snapshot
        if step is not None and (
            row.actor is None or not row.actor.spawn_seq <= step.source_seq <= self.seq
            or not row.nearby_ready or row.nearby_entities
            or row.nearby_entities_coverage.truncated
            or row.nearby_entities_coverage.candidate_count != 0
            or not row.health or row.time is None or self.kind in ("death", "respawn")
        ):
            raise MineflayerAdapterProtocolError("unconfirmed adjacent footing")
        if self.request_id is not None:
            _require_probe_request_id(self.request_id)
            if self.kind != "probe":
                raise MineflayerAdapterProtocolError(
                    "request_id is only supported on probe observations"
                )


def plain_line(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(value.strip())
        and value.isprintable()
        and "§" not in value
        and len(value.encode("utf-16-le")) <= 512
    )


@dataclass(frozen=True, slots=True)
class MineflayerChatInput(MineflayerMessage):
    sender: str | None
    text: str

    def __post_init__(self):
        MineflayerMessage.__post_init__(self)
        if isinstance(self.text, str):
            normalized = "".join(
                " " if unicodedata.category(c) == "Zs" else c for c in self.text
            )
            object.__setattr__(self, "text", normalized)
        if not plain_line(self.text) or self.seq < 1:
            raise MineflayerAdapterProtocolError("invalid public chat text")
        if self.sender is not None and (
            not isinstance(self.sender, str)
            or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", self.sender)
        ):
            raise MineflayerAdapterProtocolError("invalid public chat source")


@dataclass(frozen=True, slots=True)
class IgnoredSpeech(MineflayerMessage):
    """Unsupported dialogue data; preserve stream identity, not malformed text."""


@dataclass(frozen=True, slots=True)
class MineflayerChatResult(MineflayerMessage):
    request_id: str
    input_seq: int
    status: str

    def __post_init__(self):
        MineflayerMessage.__post_init__(self)
        _require_probe_request_id(self.request_id)
        _require_seq(self.input_seq)
        if self.status not in ("SENT", "REJECTED", "UNKNOWN") or not 0 < self.input_seq < self.seq:
            raise MineflayerAdapterProtocolError("invalid public send result")


@dataclass(frozen=True, slots=True)
class MineflayerEntityHurt(MineflayerMessage):
    entity_id: int
    source_entity_id: int | None
    actor_entity_id: int
    witness: str | None = None

    def __post_init__(self) -> None:
        MineflayerMessage.__post_init__(self)
        _require_non_negative_int("hurt entity_id", self.entity_id)
        if self.witness is not None:
            _require_probe_request_id(self.witness)
            if self.actor_entity_id != self.source_entity_id or self.actor_entity_id == self.entity_id:
                raise MineflayerAdapterProtocolError("contradictory actor attribution")
        if self.source_entity_id is not None:
            _require_non_negative_int(
                "hurt source_entity_id",
                self.source_entity_id,
            )
        _require_non_negative_int(
            "hurt actor_entity_id",
            self.actor_entity_id,
        )


@dataclass(frozen=True, slots=True)
class MineflayerSelfDamage(MineflayerMessage):
    # A direct incoming occurrence, never a health meter or effect receipt.

    actor: MineflayerActor
    source_entity_id: int | None
    source_seen_since: int | None

    def __post_init__(self) -> None:
        MineflayerMessage.__post_init__(self)
        if not isinstance(self.actor, MineflayerActor) or self.actor.spawn_seq >= self.seq:
            raise MineflayerAdapterProtocolError("invalid Self damage victim")
        if self.source_entity_id is None and self.source_seen_since is None:
            return
        _require_non_negative_int("damage source entity", self.source_entity_id)
        _require_seq(self.source_seen_since)
        if (
            self.actor.entity_id == self.source_entity_id
            or not self.actor.spawn_seq <= self.source_seen_since < self.seq
        ):
            raise MineflayerAdapterProtocolError("invalid Self damage source")


@dataclass(frozen=True, slots=True)
class MineflayerEffectResult(MineflayerMessage):
    action_id: str
    effect: str
    result: str
    error: str | None

    def __post_init__(self) -> None:
        MineflayerMessage.__post_init__(self)
        _require_text("action_id", self.action_id)
        if self.effect not in _EFFECTS:
            raise MineflayerAdapterProtocolError(
                f"unsupported effect result: {self.effect}"
            )
        if self.result not in _EFFECT_RESULTS:
            raise MineflayerAdapterProtocolError(
                f"unsupported effect result status: {self.result}"
            )
        if self.error is not None:
            _require_text("effect error", self.error)
        if self.result == "applied" and self.error is not None:
            raise MineflayerAdapterProtocolError(
                "applied effect result cannot carry an error"
            )
        if self.result == "rejected" and self.error is None:
            raise MineflayerAdapterProtocolError(
                "rejected effect result requires an error"
            )


@dataclass(frozen=True, slots=True)
class MineflayerConnectionEnd(MineflayerMessage):
    reason: str

    def __post_init__(self) -> None:
        MineflayerMessage.__post_init__(self)
        _require_text("connection end reason", self.reason)


@dataclass(frozen=True, slots=True)
class MineflayerAdapterErrorMessage(MineflayerMessage):
    message: str

    def __post_init__(self) -> None:
        MineflayerMessage.__post_init__(self)
        _require_text("adapter error message", self.message)


@dataclass(frozen=True, slots=True)
class MineflayerCommandError(MineflayerMessage):
    message: str

    def __post_init__(self) -> None:
        MineflayerMessage.__post_init__(self)
        _require_text("command error message", self.message)


@dataclass(frozen=True, slots=True)
class MineflayerShutdownAck(MineflayerMessage):
    pass


MineflayerDecodedMessage = Union[
    MineflayerAdapterStarted,
    MineflayerObservation,
    MineflayerEntityHurt,
    MineflayerSelfDamage,
    MineflayerChatInput,
    IgnoredSpeech,
    MineflayerChatResult,
    MineflayerEffectResult,
    MineflayerConnectionEnd,
    MineflayerAdapterErrorMessage,
    MineflayerCommandError,
    MineflayerShutdownAck,
]


class MineflayerStreamDecoder:
    """Validate one bridge process stream without creating World authority."""

    def __init__(self) -> None:
        self._session_id: str | None = None
        self._next_seq = 0
        self._move = "off"

    @property
    def session_id(self) -> str | None:
        return self._session_id

    @property
    def next_seq(self) -> int:
        return self._next_seq

    def decode(self, line: str) -> MineflayerDecodedMessage:
        message = parse_mineflayer_line(line, move=self._move)

        if self._session_id is None:
            if not isinstance(message, MineflayerAdapterStarted):
                raise MineflayerAdapterProtocolError(
                    "first bridge message must be adapter_started"
                )
            if message.seq != 0:
                raise MineflayerAdapterProtocolError(
                    "first bridge message must have seq 0"
                )
            self._session_id = message.session_id
            self._move = message.config.move
            self._next_seq = 1
            return message

        if isinstance(message, MineflayerAdapterStarted):
            raise MineflayerAdapterProtocolError("repeated adapter_started")
        if message.session_id != self._session_id:
            raise MineflayerAdapterProtocolError(
                "bridge session_id changed within one stream"
            )
        if message.seq != self._next_seq:
            raise MineflayerAdapterProtocolError(
                f"bridge sequence mismatch: expected {self._next_seq}, "
                f"got {message.seq}"
            )

        self._next_seq += 1
        return message


def _unique_object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise MineflayerAdapterProtocolError("duplicate JSON key")
    return value


def parse_mineflayer_line(line: str, *, move: str = "off") -> MineflayerDecodedMessage:
    if move not in ("off", "adjacent_once"):
        raise MineflayerAdapterProtocolError("unsupported MOVE scope")
    if not isinstance(line, str) or not line.strip():
        raise MineflayerAdapterProtocolError(
            "Mineflayer bridge line must be non-empty text"
        )
    try:
        raw = json.loads(line, object_pairs_hook=_unique_object)
    except json.JSONDecodeError as exc:
        raise MineflayerAdapterProtocolError(
            f"Mineflayer bridge line is invalid JSON: {exc.msg}"
        ) from exc

    payload = _require_mapping("message", raw)
    message_type = _decoded_text("message type", payload.get("type"))
    session_id = _decoded_text("session_id", payload.get("session_id"))
    seq = _decoded_seq(payload.get("seq"))

    if message_type == "adapter_started":
        _require_exact_keys(
            "adapter_started",
            payload,
            {
                "type",
                "session_id",
                "seq",
                "mineflayer_version",
                "config",
            },
        )
        return MineflayerAdapterStarted(
            session_id=session_id,
            seq=seq,
            mineflayer_version=_decoded_text(
                "mineflayer_version",
                payload["mineflayer_version"],
            ),
            config=_decode_launch_config(payload["config"]),
        )

    if message_type == "observation":
        keys = {"type", "session_id", "seq", "kind", "snapshot"}
        if "request_id" in payload:
            keys.add("request_id")
            _require_probe_request_id(payload["request_id"])
        _require_exact_keys("observation", payload, keys)
        return MineflayerObservation(
            session_id=session_id,
            seq=seq,
            kind=_decoded_text("observation kind", payload["kind"]),
            snapshot=_decode_snapshot(payload["snapshot"], move),
            request_id=payload.get("request_id"),
        )

    if message_type == "public_speech":
        _require_exact_keys("speech", payload, {"type", "session_id", "seq", "sender", "text"})
        try:
            return MineflayerChatInput(session_id, seq, payload["sender"], payload["text"])
        except MineflayerAdapterProtocolError:
            # Node and Python can ship different Unicode tables. Drop only
            # the unsupported utterance, not a physical reader or its WAL.
            return IgnoredSpeech(session_id, seq)

    if message_type == "chat_result":
        _require_exact_keys(
            "chat result", payload,
            {"type", "session_id", "seq", "input_seq", "request_id", "status"},
        )
        return MineflayerChatResult(
            session_id, seq, payload["request_id"], payload["input_seq"], payload["status"]
        )

    if message_type == "self_damage":
        _require_exact_keys(
            "self_damage",
            payload,
            {"type", "session_id", "seq", "actor", "source_entity_id", "source_seen_since"},
        )
        actor = _require_mapping("damage actor", payload["actor"])
        _require_exact_keys("damage actor", actor, {"entity_id", "spawn_seq"})
        return MineflayerSelfDamage(
            session_id, seq, MineflayerActor(**actor),
            payload["source_entity_id"], payload["source_seen_since"],
        )

    if message_type == "entity_hurt":
        _require_exact_keys(
            "entity_hurt",
            payload,
            {
                "type",
                "session_id",
                "seq",
                "entity_id",
                "source_entity_id",
                "actor_entity_id",
            } | ({"witness"} if "witness" in payload else set()),
        )
        if "witness" in payload:
            _require_probe_request_id(payload["witness"])
        source_entity_id = payload["source_entity_id"]
        if source_entity_id is not None:
            source_entity_id = _decoded_non_negative_int(
                "hurt source_entity_id",
                source_entity_id,
            )
        return MineflayerEntityHurt(
            session_id=session_id,
            seq=seq,
            entity_id=_decoded_non_negative_int(
                "hurt entity_id",
                payload["entity_id"],
            ),
            source_entity_id=source_entity_id,
            witness=payload.get("witness"),
            actor_entity_id=_decoded_non_negative_int(
                "hurt actor_entity_id",
                payload["actor_entity_id"],
            ),
        )

    if message_type == "effect_result":
        _require_exact_keys(
            "effect_result",
            payload,
            {
                "type",
                "session_id",
                "seq",
                "action_id",
                "effect",
                "result",
                "error",
            },
        )
        error = payload["error"]
        if error is not None:
            error = _decoded_text("effect error", error)
        return MineflayerEffectResult(
            session_id=session_id,
            seq=seq,
            action_id=_decoded_text("action_id", payload["action_id"]),
            effect=_decoded_text("effect", payload["effect"]),
            result=_decoded_text("effect result", payload["result"]),
            error=error,
        )

    if message_type == "connection_end":
        _require_exact_keys(
            "connection_end",
            payload,
            {"type", "session_id", "seq", "reason"},
        )
        return MineflayerConnectionEnd(
            session_id=session_id,
            seq=seq,
            reason=_decoded_text("connection end reason", payload["reason"]),
        )

    if message_type == "adapter_error":
        _require_exact_keys(
            "adapter_error",
            payload,
            {"type", "session_id", "seq", "message"},
        )
        return MineflayerAdapterErrorMessage(
            session_id=session_id,
            seq=seq,
            message=_decoded_text("adapter error message", payload["message"]),
        )

    if message_type == "command_error":
        _require_exact_keys(
            "command_error",
            payload,
            {"type", "session_id", "seq", "message"},
        )
        return MineflayerCommandError(
            session_id=session_id,
            seq=seq,
            message=_decoded_text("command error message", payload["message"]),
        )

    if message_type == "shutdown_ack":
        _require_exact_keys(
            "shutdown_ack",
            payload,
            {"type", "session_id", "seq"},
        )
        return MineflayerShutdownAck(session_id=session_id, seq=seq)

    raise MineflayerAdapterProtocolError(
        f"unsupported Mineflayer bridge message type: {message_type}"
    )


def encode_set_control(
    action_id: str, *, control: str, state: bool, pulse_ms: int | None = None
) -> str:
    _require_text("action_id", action_id)
    if control not in _CONTROLS:
        raise MineflayerAdapterProtocolError(f"unsupported Mineflayer control: {control}")
    if not isinstance(state, bool):
        raise MineflayerAdapterProtocolError("Mineflayer control state must be boolean")
    command = {
        "type": "effect",
        "action_id": action_id,
        "effect": "set_control",
        "control": control,
        "state": state,
    }
    if pulse_ms is not None:
        if (
            type(pulse_ms) is not int
            or pulse_ms != 200
            or not state
            or control not in ("forward", "back", "left", "right")
        ):
            raise MineflayerAdapterProtocolError("timed MOVE requires a 200 ms directional start")
        command["pulse_ms"] = pulse_ms
    return _encode_command(command)


def encode_clear_controls(action_id: str) -> str:
    _require_text("action_id", action_id)
    return _encode_command(
        {
            "type": "effect",
            "action_id": action_id,
            "effect": "clear_controls",
        }
    )


def encode_equip_item(action_id: str, *, item_name: str) -> str:
    _require_text("action_id", action_id)
    _require_text("item_name", item_name)
    return _encode_command(
        {
            "type": "effect",
            "action_id": action_id,
            "effect": "equip_item",
            "item_name": item_name,
        }
    )


def encode_consume_held(action_id: str) -> str:
    _require_text("action_id", action_id)
    return _encode_command(
        {
            "type": "effect",
            "action_id": action_id,
            "effect": "consume_held",
        }
    )


def encode_look(
    action_id: str,
    *,
    yaw: float,
    pitch: float,
) -> str:
    _require_text("action_id", action_id)
    _require_number("yaw", yaw)
    _require_number("pitch", pitch)
    return _encode_command(
        {
            "type": "effect",
            "action_id": action_id,
            "effect": "look",
            "yaw": yaw,
            "pitch": pitch,
        }
    )


def encode_attack_entity(action_id: str, *, entity_id: int) -> str:
    _require_text("action_id", action_id)
    _require_non_negative_int("entity_id", entity_id)
    return _encode_command(
        {
            "type": "effect",
            "action_id": action_id,
            "effect": "attack_entity",
            "entity_id": entity_id,
        }
    )


def _require_probe_request_id(value: object) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", value):
        raise MineflayerAdapterProtocolError("probe request_id must be 1..128 ASCII identifier characters")


def bind_witness(
    encoded: str, witness: str | None, *, remaining: float | None = None,
    seen_since: int | None = None, step_seq: int | None = None,
) -> str:
    """Bind a native effect to the most recent probe of this body, not just its numeric ID."""
    if witness is None:
        if remaining is not None or seen_since is not None or step_seq is not None:
            raise MineflayerAdapterProtocolError("native target must be bound to a probe")
        return encoded
    _require_probe_request_id(witness)
    message = json.loads(encoded)
    if message.get("type") != "effect" or message.get("effect") not in (
        "set_control", "clear_controls", "equip_item", "consume_held", "attack_entity"
    ):
        raise MineflayerAdapterProtocolError("unsupported witnessed effect")
    if message["effect"] == "attack_entity":
        _require_non_negative_int("seen_since", seen_since)
        message["seen_since"] = seen_since
    elif seen_since is not None:
        raise MineflayerAdapterProtocolError("unexpected NPC generation")
    if remaining is not None:
        _require_non_negative_number("remaining", remaining)
        if message.get("effect") != "set_control" or message.get("pulse_ms") != 200:
            raise MineflayerAdapterProtocolError("approach requires a timed MOVE")
        message["remaining"] = remaining
    if step_seq is not None:
        if (
            type(step_seq) is not int or not 0 < step_seq < 2**53 or remaining is None
            or message.get("control") != "forward" or message.get("state") is not True
        ):
            raise MineflayerAdapterProtocolError("invalid adjacent MOVE binding")
        message["step_seq"] = step_seq
    return _encode_command(dict(message, witness=witness))


def encode_chat_reply(request_id: str, input_seq: int, text: str, expires_at: int) -> str:
    _require_probe_request_id(request_id)
    _require_seq(input_seq)
    if (
        not plain_line(text)
        or text.lstrip().startswith("/")
        or input_seq < 1
        or type(expires_at) is not int
        or expires_at <= 0
    ):
        raise MineflayerAdapterProtocolError("invalid public reply")
    return _encode_command(dict(
        type="chat_reply", request_id=request_id, input_seq=input_seq,
        text=text, expires_at=expires_at,
    ))


def encode_observe(request_id: str | None = None) -> str:
    if request_id is None:
        return _encode_command({"type": "observe"})
    _require_probe_request_id(request_id)
    return _encode_command({"type": "observe", "request_id": request_id})


def encode_shutdown() -> str:
    return _encode_command({"type": "shutdown"})


def _encode_command(value: dict[str, object]) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ) + "\n"


def _decode_launch_config(value: object) -> MineflayerLaunchConfig:
    payload = _require_mapping("adapter config", value)
    _require_exact_keys(
        "adapter config",
        payload,
        {"host", "port", "username", "version"} | (payload.keys() & {"chat", "move"}),
    )
    if "move" in payload and payload["move"] != "adjacent_once":
        raise MineflayerAdapterProtocolError("invalid MOVE startup mode")
    version = payload["version"]
    if version is not None:
        version = _decoded_text("version", version)
    return MineflayerLaunchConfig(
        host=_decoded_text("host", payload["host"]),
        port=_decoded_port(payload["port"]),
        username=_decoded_text("username", payload["username"]),
        version=version,
        chat=payload.get("chat", "off"),
        move=payload.get("move", "off"),
    )


def _decode_snapshot(value: object, move: str) -> MineflayerSnapshot:
    payload = _require_mapping("snapshot", value)
    _require_exact_keys(
        "snapshot",
        payload,
        {
            "health",
            "food",
            "food_saturation",
            "oxygen_level",
            "position",
            "time",
            "inventory",
            "nearby_entities",
            "nearby_entities_coverage",
        } | (payload.keys() & {"readiness", "actor"})
        | ({"footing"} if move == "adjacent_once" else set()),
    )
    footing = None
    if payload.get("footing") is not None:
        step = _require_mapping("footing", payload["footing"])
        _require_exact_keys("footing", step, {"source_seq", "dx", "dz", "issued"})
        footing = MineflayerFooting(**step)
    actor = None
    if "actor" in payload:
        binding = _require_mapping("actor", payload["actor"])
        _require_exact_keys("actor", binding, {"entity_id", "spawn_seq"})
        actor = MineflayerActor(**binding)
    ready = {"hand": False, "nearby": False}
    if "readiness" in payload:
        ready = _require_mapping("readiness", payload["readiness"])
        _require_exact_keys("readiness", ready, {"hand", "nearby"})
    position = _decode_position("position", payload["position"])
    time_value = payload["time"]
    time = None if time_value is None else _decode_time(time_value)
    inventory = tuple(
        _decode_inventory_item(item)
        for item in _require_list("inventory", payload["inventory"])
    )
    nearby_entities = tuple(
        _decode_entity_fact(entity)
        for entity in _require_list(
            "nearby_entities",
            payload["nearby_entities"],
        )
    )
    nearby_entities_coverage = _decode_nearby_entities_coverage(
        payload["nearby_entities_coverage"]
    )
    return MineflayerSnapshot(
        health=_decoded_non_negative_number("health", payload["health"]),
        food=_decoded_non_negative_number("food", payload["food"]),
        food_saturation=_decoded_non_negative_number(
            "food_saturation",
            payload["food_saturation"],
        ),
        oxygen_level=(
            None
            if payload["oxygen_level"] is None
            else _decoded_non_negative_number(
                "oxygen_level",
                payload["oxygen_level"],
            )
        ),
        position=position,
        time=time,
        inventory=inventory,
        nearby_entities=nearby_entities,
        nearby_entities_coverage=nearby_entities_coverage,
        actor=actor,
        footing=footing,
        hand_ready=ready["hand"],
        nearby_ready=ready["nearby"],
    )


def _decode_position(name: str, value: object) -> MineflayerPosition:
    payload = _require_mapping(name, value)
    _require_exact_keys(name, payload, {"x", "y", "z"})
    return MineflayerPosition(
        x=_decoded_number(f"{name}.x", payload["x"]),
        y=_decoded_number(f"{name}.y", payload["y"]),
        z=_decoded_number(f"{name}.z", payload["z"]),
    )


def _decode_time(value: object) -> MineflayerTime:
    payload = _require_mapping("time", value)
    _require_exact_keys(
        "time",
        payload,
        {"time_of_day", "day", "is_day"},
    )
    return MineflayerTime(
        time_of_day=_decoded_non_negative_int(
            "time_of_day",
            payload["time_of_day"],
        ),
        day=_decoded_non_negative_int("day", payload["day"]),
        is_day=_decoded_bool("is_day", payload["is_day"]),
    )


def _decode_inventory_item(value: object) -> MineflayerInventoryItem:
    payload = _require_mapping("inventory item", value)
    _require_exact_keys(
        "inventory item",
        payload,
        {"name", "count", "slot"},
    )
    return MineflayerInventoryItem(
        name=_decoded_text("inventory item name", payload["name"]),
        count=_decoded_non_negative_int(
            "inventory item count",
            payload["count"],
        ),
        slot=_decoded_non_negative_int("inventory item slot", payload["slot"]),
    )


def _decode_nearby_entities_coverage(
    value: object,
) -> MineflayerNearbyEntitiesCoverage:
    payload = _require_mapping("nearby_entities_coverage", value)
    _require_exact_keys(
        "nearby_entities_coverage",
        payload,
        {
            "source_scope",
            "max_distance",
            "max_entities",
            "candidate_count",
            "truncated",
        },
    )
    return MineflayerNearbyEntitiesCoverage(
        source_scope=_decoded_text(
            "nearby entity source_scope",
            payload["source_scope"],
        ),
        max_distance=_decoded_non_negative_number(
            "nearby entity max_distance",
            payload["max_distance"],
        ),
        max_entities=_decoded_non_negative_int(
            "nearby entity max_entities",
            payload["max_entities"],
        ),
        candidate_count=_decoded_non_negative_int(
            "nearby entity candidate_count",
            payload["candidate_count"],
        ),
        truncated=_decoded_bool(
            "nearby entity truncated",
            payload["truncated"],
        ),
    )


def _decode_entity_fact(value: object) -> MineflayerEntityFact:
    payload = _require_mapping("nearby entity", value)
    _require_exact_keys(
        "nearby entity",
        payload,
        {"id", "name", "type", "distance", "position"},
    )
    name = payload["name"]
    if name is not None:
        name = _decoded_text("entity name", name)
    entity_type = payload["type"]
    if entity_type is not None:
        entity_type = _decoded_text("entity type", entity_type)
    return MineflayerEntityFact(
        entity_id=_decoded_non_negative_int("entity id", payload["id"]),
        name=name,
        entity_type=entity_type,
        distance=_decoded_non_negative_number(
            "entity distance",
            payload["distance"],
        ),
        position=_decode_position("entity position", payload["position"]),
    )


def _require_mapping(name: str, value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise MineflayerAdapterProtocolError(f"{name} must be an object")
    return value


def _require_list(name: str, value: object) -> list[Any]:
    if not isinstance(value, list):
        raise MineflayerAdapterProtocolError(f"{name} must be an array")
    return value


def _require_exact_keys(
    name: str,
    value: dict[str, Any],
    expected: set[str],
) -> None:
    actual = set(value)
    if actual != expected:
        raise MineflayerAdapterProtocolError(
            f"{name} fields are invalid; "
            f"missing={sorted(expected - actual)}, "
            f"unexpected={sorted(actual - expected)}"
        )


def _require_text(name: str, value: object) -> None:
    if not isinstance(value, str) or not value.strip():
        raise MineflayerAdapterProtocolError(
            f"{name} must be a non-empty string"
        )


def _decoded_text(name: str, value: object) -> str:
    _require_text(name, value)
    return value


def _require_seq(value: object) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise MineflayerAdapterProtocolError(
            "seq must be a non-negative integer"
        )


def _decoded_seq(value: object) -> int:
    _require_seq(value)
    return value


def _require_port(value: object) -> None:
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
        or value < 1
        or value > 65535
    ):
        raise MineflayerAdapterProtocolError(
            "port must be an integer in 1..65535"
        )


def _decoded_port(value: object) -> int:
    _require_port(value)
    return value


def _require_bool(name: str, value: object) -> None:
    if not isinstance(value, bool):
        raise MineflayerAdapterProtocolError(f"{name} must be boolean")


def _decoded_bool(name: str, value: object) -> bool:
    _require_bool(name, value)
    return value


def _require_non_negative_int(name: str, value: object) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise MineflayerAdapterProtocolError(
            f"{name} must be a non-negative integer"
        )


def _decoded_non_negative_int(name: str, value: object) -> int:
    _require_non_negative_int(name, value)
    return value


def _require_number(name: str, value: object) -> None:
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(value)
    ):
        raise MineflayerAdapterProtocolError(
            f"{name} must be a finite number"
        )


def _decoded_number(name: str, value: object) -> float:
    _require_number(name, value)
    return float(value)


def _require_non_negative_number(name: str, value: object) -> None:
    _require_number(name, value)
    if value < 0:
        raise MineflayerAdapterProtocolError(
            f"{name} must be non-negative"
        )


def _decoded_non_negative_number(name: str, value: object) -> float:
    _require_non_negative_number(name, value)
    return float(value)
