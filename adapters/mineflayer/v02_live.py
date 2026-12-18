"""Opt-in DEV Minecraft operations. Runtime.observe remains the sole native reader."""

import asyncio
import math
import sqlite3
from dataclasses import dataclass, replace

from relay_v02.observations import operation_ready, valid_value
from relay_v02.perception import DamageEvent, State
from relay_v02.persistence import joined_io
from relay_v02.plugins import ChatReceipt, ObservedReceipt, Receipt

from .process_session import MineflayerProcessError
from .python_protocol import MineflayerObservation
from .v02_chat import PublicChat
from .v02_effects import EffectJournal, StaleTarget, food_binding, perform_effect, visible_mob
from .v02_move import MoveHold, MoveJournal, issue_move_dev
from .v02_native import BoundMove, NativeChannel
from .v02_observe import MineflayerObservationBody


@dataclass(frozen=True)
class RouteFix:
    """Supplied by a trusted route source for this exact observation, never by L1."""

    native_session: str
    sequence: int
    destination: str
    direction: str
    remaining: float
    return_margin: int | None
    evidence_ref: str

    def valid(self, event):
        return (
            type(self.sequence) is int
            and (self.native_session, self.sequence) == (event.session_id, event.seq)
            and isinstance(self.destination, str)
            and bool(self.destination.strip())
            and self.direction in ("forward", "back", "left", "right")
            and type(self.remaining) in (int, float)
            and math.isfinite(self.remaining)
            and self.remaining >= 0
            and (
                type(self.return_margin) is int and 0 <= self.return_margin <= 20
                or self.return_margin is None and event.snapshot.footing is not None
                and self.destination == f"step:{event.snapshot.footing.source_seq}"
            )
            and isinstance(self.evidence_ref, str)
            and bool(self.evidence_ref.strip())
        )

    @property
    def arrived(self):
        return self.remaining <= 0.45

    @property
    def release_ms(self):
        # Bounded early release near a target; 200 ms native watchdog remains unchanged.
        return 100 if self.remaining < 0.9 else 150 if self.remaining < 1.4 else 200


class _Adjacent:
    """Consume only the native source actually accepted on this attachment."""

    def __init__(self):
        self.first = None
        self.spent = self.closed = False

    def project(self, row):
        snapshot = row.snapshot
        witness, p = snapshot.footing, snapshot.position
        if self.closed:
            return None
        if witness is None:
            self.closed = self.first is not None
            return None
        if self.first is None:
            if (
                witness.source_seq != row.seq or witness.issued
                or not float(p.y).is_integer() or abs(p.y) > 2048
                or max(abs(p.x), abs(p.z)) > 29_999_980
                or max(abs(p.x % 1 - 0.5), abs(p.z % 1 - 0.5)) > 0.1
            ):
                self.closed = True
                return None
            self.first = row
        origin = self.first.snapshot
        at = origin.position
        dx, dz = witness.dx, witness.dz
        x, z = p.x - math.floor(at.x) - 0.5, p.z - math.floor(at.z) - 0.5
        if (
            row.session_id != self.first.session_id or snapshot.actor != origin.actor
            or replace(witness, issued=False) != origin.footing
            or p.y != at.y or not -0.1 <= x * dx + z * dz <= 1.45
            or abs(x * dz - z * dx) > 0.1
            or not witness.issued and p != at or witness.issued and not self.spent
        ):
            self.closed = True
            return None
        if self.spent and not witness.issued:
            return None  # Queued pre-START frames cannot rearm a spent grant.
        destination = f"step:{witness.source_seq}"
        return RouteFix(
            row.session_id, row.seq, destination, "forward",
            math.hypot(dx - x, dz - z), None, destination,
        )


def _location(snapshot):
    """SIM59 current native block cells. No home, heading or route inference."""
    p = snapshot.position
    axes = ("PositionX", "PositionY", "PositionZ")
    xyz = (p.x, p.y, p.z)
    cells = tuple(map(math.floor, xyz))
    valid = snapshot.actor is not None and all(
        valid_value(k, v) for k, v in zip(axes, cells, strict=True)
    )
    for kind, cell in zip(axes, cells, strict=True):
        yield State(kind, cell if valid else None)
    rows, coverage = snapshot.nearby_entities, snapshot.nearby_entities_coverage
    complete = (
        valid
        and snapshot.nearby_ready
        and not coverage.truncated
        and len({e.entity_id for e in rows}) == len(rows)
        and all(
            e.entity_id != snapshot.actor.entity_id
            and e.distance <= coverage.max_distance
            and math.dist(xyz, (e.position.x, e.position.y, e.position.z)) <= coverage.max_distance
            for e in rows
        )
    )
    yield State("NearbyCount", len(rows) if complete else None)


class LiveBody(MineflayerObservationBody):
    """Requires explicit authority and a pre-provisioned per-Self journal."""

    bounded_native_operations = True

    def __init__(self, config, *, journal: MoveJournal | None, operations, route=None, **kwargs):
        super().__init__(config, allow_respawn=True, **kwargs)
        if (
            not isinstance(operations, frozenset)
            or (not operations and config.chat == "off")
            or not operations <= {"MOVE", "EAT", "ATTACK", "REST"}
        ):
            raise ValueError("explicit supported DEV operations required")
        if config.port == 25565 or (operations and not isinstance(journal, MoveJournal)):
            raise ValueError("isolated non-default server and journal required")
        self._adjacent = _Adjacent() if config.move == "adjacent_once" else None
        if self._adjacent is not None:
            if "MOVE" not in operations or route is not None:
                raise ValueError("adjacent_once requires exclusive MOVE observation source")
        elif "MOVE" in operations and not callable(route):
            raise ValueError("MOVE requires an observation-bound route source")
        if operations & {"EAT", "ATTACK"} and not isinstance(journal, EffectJournal):
            raise ValueError("checked effects require an extended WorldBody journal")
        self.operations, self.journal, self.route = operations, journal, route
        self.chat = None if config.chat == "off" else PublicChat(config.chat)
        self._position = None
        self._resting = self._stationary = False
        self._rest_health = None
        self._interrupt = asyncio.Event()
        self._rest_done = asyncio.Event()
        self._rest_done.set()
        self.channel = self._raw = self._fix = self._probe_fix = None
        self._busy = self._hold = False
        self._action_stopping = None

    def bind_dev_attack_stop(self, is_stopping):
        """Bind the Runtime effect stop token; it cannot grant an operation."""
        if self._action_stopping is not None or not callable(is_stopping):
            raise ValueError("invalid DEV ATTACK stop binding")
        self._action_stopping = is_stopping

    @property
    def native_session(self):
        return self.channel.session if self.channel is not None and self.channel.live else None

    async def connect(self, self_id, session_id):
        if self.journal is not None:
            if self.journal.self_id != self_id:
                raise MoveHold("foreign WorldBody journal")
            if not await joined_io(self.journal.ready):
                raise MoveHold("previous native operation unresolved")
        await super().connect(self_id, session_id)
        if self.chat is not None and self.chat.enabled:
            return self.operations | {"CHAT"}
        return self.operations

    def _speech(self, event):
        if self.chat is None or not self.channel.live:
            raise ConnectionError("chat outside the current attachment")
        return self.chat.offer(self._identity[1], self.channel.epoch, event)

    async def send_chat(self, binding, text, ref):
        if (
            self.chat is None
            or not self._connected
            or self._identity != (ref.self_id, ref.session_id)
            or binding.session_id != ref.session_id
        ):
            return ChatReceipt(ref, binding, "REJECTED")
        return await self.chat.send(self.channel, binding, text, ref)

    async def _read_native(self):
        if self.channel is None:
            self.channel = NativeChannel(self._session, self.chat)
        self._raw = await self.channel.read()
        return self._raw

    def _damage(self, event):
        if self.config.version != "1.21.8" or not self.channel.matches_damage(event):
            return None
        source = event.source_entity_id, event.source_seen_since
        if source != (self.channel.mob, self.channel.mob_since):
            return DamageEvent()
        return DamageEvent(*source)

    async def observe(self):
        try:
            frame = await super().observe()
        except ConnectionError:
            # A rejected body can fail the fence before channel.accept().
            if self.channel is not None:
                self.channel.invalidate()
            raise
        if frame.speech or frame.damage is not None:
            return frame
        self._fix = None
        if frame.body_change == "DIED":
            self._probe_fix = self._position = None
            if self._adjacent is not None:
                self._adjacent.closed = True
            self._interrupt.set()
            return frame
        row = self._raw
        if not isinstance(row, MineflayerObservation) or row.seq != frame.sequence:
            raise MoveHold("observation mismatch")
        self.channel.accept(row)
        bound = row.snapshot.actor is not None
        nearby = bound and row.snapshot.nearby_ready
        extra = [
            State("HandReady", 1 if bound and row.snapshot.hand_ready else None),
            State("NearbyReady", 1 if nearby else None),
            *_location(row.snapshot),
        ]
        mob = self.channel.mob
        if self.operations & {"REST", "ATTACK"}:
            known = nearby and (
                mob is not None or not row.snapshot.nearby_entities_coverage.truncated
            )
            danger = int(mob is not None) if known else None
            extra.append(State("Threat", danger))
        if "ATTACK" in self.operations:
            extra.extend(
                (
                    State("HostileInReach", danger),
                    State("HostileEntity", mob),
                    State("HostileSeenSince", self.channel.mob_since),
                )
            )
        if "REST" in self.operations:
            current = row.snapshot.position
            self._stationary = current == self._position
            if self._resting and (
                not self._stationary
                or row.snapshot.health < self._rest_health
                or not nearby
                or mob is not None
                or row.snapshot.nearby_entities_coverage.truncated
            ):
                self._interrupt.set()
            extra.append(
                State("Stationary", int(self._stationary) if self._position is not None else None)
            )
            self._position = current
            self._rest_health = row.snapshot.health
            extra.append(State("Resting", int(self._resting and not self._interrupt.is_set())))
        if self._adjacent is not None:
            self._fix = self._adjacent.project(row)
            if row.kind == "probe":
                self._probe_fix = self._fix
            source = row.snapshot.footing.source_seq if self._fix is not None else None
            extra.extend((
                State("StepTarget", source),
                State("StepOpen", int(not self._adjacent.spent) if source is not None else None),
                State("AtStep", int(self._fix.arrived) if self._fix is not None else None),
            ))
        elif self.route is not None:
            fix = self.route(row) if nearby else None
            if isinstance(fix, RouteFix) and fix.return_margin is not None and fix.valid(row):
                self._fix = fix
            if row.kind == "probe":
                self._probe_fix = self._fix
            extra.extend(
                (
                    State(
                        "ReturnMargin", self._fix.return_margin if self._fix is not None else None
                    ),
                    State("AtShelter", int(self._fix.arrived) if self._fix is not None else None),
                )
            )
        return replace(frame, percepts=frame.percepts + tuple(extra), native_probe=row.request_id)

    def confirmed_available(self, operation, self_id, session_id):
        """Current owner readback only. No release before settlement or across HOLD."""
        return (
            self._connected
            and self._identity == (self_id, session_id)
            and operation in self.operations
            and not self._busy
            and not self._hold
            and self.channel is not None
            and self.channel.live
            and self.channel.actor is not None
            and self.channel.latest is not None
        )

    async def operate(self, operation, target, ref):
        if (
            not self._connected
            or (ref.self_id, ref.session_id) != self._identity
            or not self.channel.live
        ):
            return Receipt(ref, None, "STALE")
        if operation not in self.operations:
            return Receipt(ref, None, "UNSUPPORTED")
        if self._hold:
            return Receipt(ref, None, "HOLD")
        if operation != "REST" and not self._rest_done.is_set():
            if not self._eligible(operation, target, self.channel.latest):
                return Receipt(ref, None, "STALE_TARGET")
            epoch = self.channel.epoch
            self._interrupt.set()
            await self._rest_done.wait()
            if self._hold or not self.channel.live or self.channel.epoch != epoch:
                return Receipt(ref, None, "HOLD")
        if self._busy:
            return Receipt(ref, None, "BUSY")
        if not self._eligible(operation, target, self.channel.latest):
            return Receipt(ref, None, "STALE_TARGET")
        self._busy = True
        try:
            if operation == "REST":
                return await self._rest(ref)
            if operation == "MOVE":
                return await self._move(target, ref, self._fix)
            return await perform_effect(
                self.channel,
                self.journal,
                ref,
                operation,
                target,
                lambda row: self._eligible(operation, target, row),
            )
        except StaleTarget:
            return Receipt(ref, None, "STALE_TARGET")
        except asyncio.CancelledError:
            if operation != "REST":
                self._hold = True
            raise
        except (OSError, MoveHold, sqlite3.Error, MineflayerProcessError):
            self._hold = True
            return Receipt(ref, None, "HOLD")
        except Exception:
            # A fault around dispatch is not an observed release.
            self._hold = True
            raise
        finally:
            self._busy = False

    def _stopping_effects(self):
        return self._action_stopping is not None and self._action_stopping()

    def _eligible(self, operation, target, row):
        if operation in {"MOVE", "EAT", "ATTACK"} and self._stopping_effects():
            return False
        if row is None or row.snapshot.health <= 0 or row.snapshot.actor is None:
            return False
        if not operation_ready(operation, row.snapshot.hand_ready, row.snapshot.nearby_ready):
            return False
        if operation == "MOVE":
            if self._adjacent is not None:
                return (
                    not self._adjacent.spent and not self._adjacent.closed
                    and self._fix is not None and self._fix.valid(row)
                    and self._fix.destination == target and not self._fix.arrived
                )
            return (
                target == "shelter"
                and self._fix is not None
                and not self._fix.arrived
                and self._fix.return_margin < 5
            )
        if operation == "REST":
            return (
                target == "self"
                and self._stationary
                and visible_mob(row) is None
                and not row.snapshot.nearby_entities_coverage.truncated
            )
        if operation == "EAT":
            food = food_binding(row, target)
            return food is not None and food[0] > 0 and food[1] < 20
        # For ATTACK, perform_effect checks this after durable preparation.
        # Its native send reaches stdin.write without another suspension.
        return (
            operation == "ATTACK"
            and self.channel.mob is not None
            and visible_mob(row) == self.channel.mob
            and target == f"{self.channel.mob}:{self.channel.mob_since}"
        )

    async def _rest(self, ref):
        self._rest_done.clear()
        self._interrupt.clear()
        epoch = self.channel.epoch
        try:
            before = await self.channel.probe(epoch, ref.request_id + ":before")
            if not self._eligible("REST", "self", before):
                raise StaleTarget
            self._rest_health = before.snapshot.health
            self._resting = True
            await self.channel.probe(epoch, ref.request_id + ":rest")
            try:
                await asyncio.wait_for(self._interrupt.wait(), timeout=0.5)
            except TimeoutError:
                pass
            self._resting = False
            after = await self.channel.probe(epoch, ref.request_id + ":after")
            ended = self._interrupt.is_set() or not self._eligible("REST", "self", after)
            ended |= after.snapshot.health < before.snapshot.health
            healed = int(after.snapshot.health) > int(before.snapshot.health)
            reason = (
                "REST_INTERRUPTED"
                if ended
                else ("RESTED_RECOVERED" if healed else "RESTED_NO_RECOVERY")
            )
            return ObservedReceipt(
                ref,
                after.seq,
                reason,
                "REST",
                "self",
                self.channel.session,
                before.seq,
                None,
                None,
                "FAILED" if ended else "SUCCESS",
            )
        except asyncio.CancelledError:
            # Publish the end of REST through the same reader. A delayed :rest
            # response can no longer report Resting=1 after cancellation.
            self._resting = False
            self._interrupt.set()
            if self.channel.live and self.channel.epoch == epoch:
                try:
                    async with asyncio.timeout(0.5):
                        await self.channel.probe(epoch, ref.request_id + ":cancel")
                except (OSError, MoveHold, MineflayerProcessError):
                    self._hold = True
                    self.channel.invalidate()
            raise
        finally:
            self._resting = False
            self._rest_done.set()

    async def _move(self, target, ref, initial):
        before = None

        def validate(row):
            nonlocal before
            fix = self._probe_fix if before is None else self._fix
            if (
                self._stopping_effects()
                or row is None
                or fix is None
                or not fix.valid(row)
                or fix.arrived
                or (self._adjacent is None and fix.return_margin >= 5)
                or (self._adjacent is not None and (
                    self._adjacent.closed or self._adjacent.spent or fix.destination != target
                ))
                or fix.destination != initial.destination
                or fix.direction != initial.direction
                or fix.release_ms < initial.release_ms
            ):
                if before is None:
                    raise StaleTarget
                raise MoveHold("route changed after reservation")
            if before is None:
                before = fix
            elif self._adjacent is not None:
                # After the durable reservation, immediately before this one START.
                self._adjacent.spent = True
            return fix.remaining

        proof = await issue_move_dev(
            BoundMove(self.channel, validate),
            self.journal,
            ref,
            runtime_session=self._identity[1],
            native_session=self.channel.session,
            control=initial.direction,
            release_ms=initial.release_ms,
        )
        final, fix = proof.after[-1], self._probe_fix
        progress = proof.displacement > 0
        if self._adjacent is not None:
            step = proof.before.snapshot.footing
            a, b = proof.before.snapshot.position, final.snapshot.position
            # Closing the lateral offset alone is not forward motion.
            progress = (b.x - a.x) * step.dx + (b.z - a.z) * step.dz > 0
        if fix is None or not fix.valid(final) or fix.destination != initial.destination:
            verdict, reason = "UNKNOWN", "TARGET_LOST"
        elif fix.arrived:
            verdict, reason = "SUCCESS", "OBSERVED_ARRIVAL"
        elif fix.remaining < before.remaining and progress:
            verdict, reason = "SUCCESS", "OBSERVED_PROGRESS"
        else:
            verdict, reason = "FAILED", "NO_OBSERVED_PROGRESS"
        return ObservedReceipt(
            ref,
            final.seq,
            reason,
            "MOVE",
            target,
            self.channel.session,
            proof.before.seq,
            proof.start.seq,
            proof.stop.seq,
            verdict,
        )

    async def close(self):
        if self._action_stopping is not None:
            self._action_stopping = lambda: True  # A retired attachment never reopens admission.
        if self.channel is not None:
            self.channel.invalidate()
        await super().close()
        if self._hold or self._busy:
            self.restart_safe = False
