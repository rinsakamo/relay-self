"""B2 receive-only WorldBody using the existing Mineflayer child protocol.

No effect command is exposed. Enabling operations requires the existing
Minecraft WAL, cancellation, and reconciliation contract separately.
"""

import asyncio
import math
from pathlib import Path
from time import time_ns

from adapters.mineflayer.process_session import (
    MineflayerProcessEnded,
    MineflayerProcessError,
    MineflayerProcessSession,
)
from adapters.mineflayer.python_protocol import (
    MineflayerAdapterErrorMessage,
    MineflayerAttackCue,
    MineflayerChatInput,
    MineflayerCommandError,
    MineflayerConnectionEnd,
    MineflayerEntityHurt,
    MineflayerItemCollection,
    MineflayerLaunchConfig,
    MineflayerObservation,
    MineflayerSelfDamage,
)
from adapters.mineflayer.v02_body_epoch import BodyObservationFence, BodyPhase
from adapters.mineflayer.v02_production import carried_totals
from adapters.mineflayer.v02_return import known_daylight
from relay_v02 import dev_trace as trace
from relay_v02.classification_profiles import minecraft_food_profile
from relay_v02.observations import WATER_ESCAPE_STATUS, WATER_RETURN_STATUS
from relay_v02.perception import Frame, State
from relay_v02.plugins import BodyTransportLost, PaperUnavailable, Receipt, Ref

# Physical edible vocabulary, independent of the Self’s learned food knowledge.
_FOODS = tuple(minecraft_food_profile()["edible"])


def _meters(snapshot):
    # v0.2 meters use integers. Round health downward, never upward; values
    # outside the contract are unknown, not clamped to a plausible observation.
    health = math.floor(snapshot.health) if snapshot.health <= 20 else None
    food = (
        int(snapshot.food) if snapshot.food <= 20 and int(snapshot.food) == snapshot.food else None
    )
    yield State("BodyHealth", health)
    yield State("BodyHunger", food)
    water = snapshot.water_state
    if water is not None or snapshot.oxygen_level is not None:
        oxygen = snapshot.oxygen_level
        yield State("BodyOxygen", math.floor(oxygen) if oxygen is not None and 0 <= oxygen <= 20 else None)
    if water is not None:
        yield State("BodySubmerged", None if water.submerged is None else int(water.submerged))
        yield State("BodyInWater", None if water.in_water is None else int(water.in_water))
        yield State("WaterGrounded", None if water.grounded is None else int(water.grounded))
        yield State("WaterEscape", {"surface": 1, "shore": 2}.get(water.escape))
        yield State("WaterEscapeStatus", WATER_ESCAPE_STATUS.get(water.escape_status))
        if water.return_status is not None:
            yield State("WaterReturnStatus", WATER_RETURN_STATUS[water.return_status])
            yield State("WaterReturnDistance", water.return_distance)
    stock = carried_totals(snapshot.inventory)
    for name in _FOODS:
        yield State("Inventory", stock[name] if stock is not None else None, name)


class MineflayerObservationBody:
    """One exclusive native attachment, projecting only facts known by the adapter."""

    def __init__(
        self,
        config: MineflayerLaunchConfig,
        *,
        bridge_path: Path | None = None,
        node_executable: str = "node",
        startup_timeout_s: float | None = None,
        allow_respawn: bool = False,
    ):
        if config.host != "127.0.0.1":
            raise ValueError("B2 observation DEV requires an isolated IPv4 loopback world")
        if startup_timeout_s is None:
            startup_timeout_s = 30 if config.auth == "microsoft" else 8
        if type(startup_timeout_s) not in (int, float) or not 0 < startup_timeout_s <= 30:
            raise ValueError("invalid B2 startup timeout")
        if type(allow_respawn) is not bool:
            raise ValueError("allow_respawn must be boolean")
        self.allow_respawn = allow_respawn
        self._fence = None
        self.config = config
        self.bridge_path = bridge_path
        self.node_executable = node_executable
        self.startup_timeout_s = startup_timeout_s
        self._session = None
        self._identity = None
        self._first = None
        self._reading = False
        self._clock_current = False
        self._connected = False
        self._closed = False
        self.restart_safe = True  # No native attachment has been attempted.

    @property
    def knowledge_domain(self):
        # A versioned game domain is not a server, dimension or position identity.
        return f"minecraft:{self.config.version}" if self.config.version else None

    async def connect(self, self_id: str, session_id: str) -> frozenset[str]:
        if self._closed or self._identity is not None:
            raise RuntimeError("use a new observation body for a new Runtime session")
        self._identity = (self_id, session_id)
        self.restart_safe = False
        try:
            async with asyncio.timeout(self.startup_timeout_s):
                self._session = await MineflayerProcessSession.launch(
                    self.config,
                    bridge_path=self.bridge_path,
                    node_executable=self.node_executable,
                    startup_timeout_s=self.startup_timeout_s,
                )
                if self._closed:
                    raise ConnectionError("Mineflayer observation body closed during startup")
                if self._session.started.config != self.config:
                    raise ConnectionError("Mineflayer child launch configuration mismatch")
                if self.allow_respawn:
                    self._fence = BodyObservationFence(self._session.started.session_id)
                self._first = await self._next(spawn=True)
                self._connected = True
        except (Exception, asyncio.CancelledError):
            await self.close()
            raise
        return frozenset()

    async def _read_native(self):
        return await self._session.receive()

    def _speech(self, event):
        raise ConnectionError("chat not enabled for this body")

    def _damage(self, _event):
        return None

    def _item_collection(self, _event):
        return None

    def _attack_cue(self, _event):
        return None

    async def _next(self, *, spawn=False):
        while True:
            try:
                event = await self._read_native()
            except MineflayerProcessEnded as exc:
                raise BodyTransportLost("Mineflayer reader ended") from exc
            if self._closed:
                raise ConnectionError("Mineflayer observation body closed")
            if isinstance(event, MineflayerConnectionEnd):
                if event.reason in ("Server closed", "Server shutting down"):
                    raise PaperUnavailable("local Paper stopped")
                # Do not treat an unknown kick or rejection as permission to reconnect.
                raise ConnectionError("Mineflayer disconnected")
            if isinstance(event, MineflayerAdapterErrorMessage):
                if event.message == f"connect ECONNREFUSED 127.0.0.1:{self.config.port}":
                    raise PaperUnavailable("local Paper connection refused")
                if self.config.auth == "microsoft" and event.message in {
                    "MICROSOFT_AUTH_REQUIRED", "MICROSOFT_PROFILE_MISMATCH",
                    "MICROSOFT_AUTH_CACHE_UNSAFE", "MICROSOFT_AUTH_CACHE_BUSY",
                    "MICROSOFT_TARGET_UNVERIFIED", "MICROSOFT_BODY_UNVERIFIED",
                    "MICROSOFT_ADAPTER_ERROR", "MICROSOFT_AUTH_STOPPED",
                }:
                    raise ConnectionError(event.message)
                raise ConnectionError("Mineflayer adapter error")
            if isinstance(event, MineflayerEntityHurt):
                # A raw damage event is not a qualified v0.2 Threat observation.
                continue
            if isinstance(event, MineflayerAttackCue):
                cue = None if spawn else self._attack_cue(event)
                if cue is not None:
                    return Frame(*self._identity, event.seq, time_ns() // 1_000_000, (), attack_cue=cue)
                continue
            if isinstance(event, MineflayerItemCollection):
                fact = None if spawn else self._item_collection(event)
                if fact is not None:
                    return Frame(*self._identity, event.seq, time_ns() // 1_000_000, (), item_collection=fact)
                continue
            if isinstance(event, MineflayerSelfDamage):
                damage = None if spawn else self._damage(event)
                if damage is not None:
                    return Frame(
                        *self._identity, event.seq, time_ns() // 1_000_000, (), damage=damage
                    )
                continue
            if isinstance(event, MineflayerChatInput):
                if spawn or self._fence is None or self._fence.phase is not BodyPhase.LIVE:
                    continue
                speech = self._speech(event)
                return Frame(*self._identity, event.seq, time_ns() // 1_000_000, (), (speech,))
            if not isinstance(event, MineflayerObservation):
                channel = getattr(self, "channel", None)
                reply = getattr(channel, "_waiting", None)
                reason_code = (event.message if event.message in {
                    "retired_body_command", "observe_before_spawn", "duplicate_probe_request_id", "invalid_json",
                } else "OTHER") if isinstance(event, MineflayerCommandError) else None
                trace.emit("world.native_unexpected_message", kind=type(event).__name__, seq=event.seq,
                           reason_code=reason_code,
                           phase=self._fence.phase.name if self._fence is not None else None,
                           request_id=getattr(event, "request_id", None),
                           action_id=getattr(event, "action_id", None),
                           actor=getattr(channel, "actor", None), epoch=getattr(channel, "epoch", None),
                           live=getattr(channel, "live", None), consumer_pending=reply.effect if reply else None,
                           spawning=spawn)
                raise ConnectionError("unexpected message in receive-only Mineflayer bridge")
            transition = None
            if self._fence is not None:
                before = self._fence.phase
                current = self._fence.observe(event)
                if self._fence.phase is BodyPhase.HELD:
                    raise ConnectionError("unconfirmed Mineflayer body change")
                if before is BodyPhase.LIVE and self._fence.phase is BodyPhase.DEAD:
                    if event.snapshot.health != 0:
                        raise ConnectionError("contradictory Mineflayer death observation")
                    self._clock_current = False
                    return Frame(
                        *self._identity,
                        event.seq,
                        time_ns() // 1_000_000,
                        (State("BodyHealth", 0),),
                        body_change="DIED",
                    )
                if current is None:
                    continue
                if before is BodyPhase.RESYNC:
                    transition = "RESTORED"
            elif event.kind in ("death", "respawn") or (not spawn and event.kind == "spawn"):
                raise ConnectionError("Mineflayer body changed; a new attachment is required")
            if spawn and event.kind != "spawn":
                continue
            if event.kind == "spawn":
                self._clock_current = False
            elif event.kind == "time":
                self._clock_current = event.snapshot.time is not None
            return Frame(
                *self._identity,
                event.seq,
                time_ns() // 1_000_000,
                tuple(_meters(event.snapshot)) + self._life(event),
                body_change=transition,
                observed_objects=event.snapshot.observed_objects,
                display_names=tuple(row for row in event.snapshot.display_names
                                    if row.domain == self.knowledge_domain),
            )

    def _life(self, event):
        if self.config.life_view == "off":
            return ()
        bound = event.snapshot.actor is not None
        daylight = known_daylight(event.snapshot.time) if bound and self._clock_current else None
        bed = event.bed_reachable if bound else None
        facts = (
            State("Daylight", None if daylight is None else int(daylight)),
            State("BedReachable", None if bed is None else int(bed)),
        )
        if self.config.life_view == "paper_home_v1":
            # Only that response row is evidence. No cached arrival or fabricated route.
            facts += (State("AtShelter", 1 if bound and event.home_present is True else None),)
        return facts

    async def observe(self) -> Frame:
        if not self._connected:
            raise ConnectionError("Mineflayer observation body is not ready")
        if self._first is not None:
            frame, self._first = self._first, None
            return frame
        if self._reading:
            raise RuntimeError("Mineflayer observation body already has a reader")
        self._reading = True
        try:
            if self._fence is not None and self._fence.phase is BodyPhase.DEAD:
                async with asyncio.timeout(self.startup_timeout_s):
                    return await self._next()
            return await self._next()
        except Exception:
            self._connected = False
            raise
        finally:
            self._reading = False

    async def operate(self, operation: str, target: str, ref: Ref) -> Receipt:
        # Even a well-formed current reference conveys no authority here.
        return Receipt(ref, None, "UNSUPPORTED")

    async def close(self) -> None:
        connected = self._connected
        self._closed = True
        self._connected = False
        self._first = None
        session, self._session = self._session, None
        if session is None:
            return
        try:
            if connected:
                await session.shutdown()
            else:
                # Failed attach/read already has its own error. Reap the old child
                # without presenting fault recovery as a fresh clean shutdown.
                await session.terminate()
            # This adapter is read-only: no outstanding physical effect to reconcile.
            self.restart_safe = session.process_returncode is not None
        except MineflayerProcessError as exc:
            # ProcessSession owns bounded fallback; don't signal or wait twice.
            raise ConnectionError(f"Mineflayer close unconfirmed: {exc}") from exc
