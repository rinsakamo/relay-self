"""One receive owner for continuous perception and correlated native RPCs.

Only the WorldBody's observation path calls read(). An operation registers one
expected response before a write. Probe frames still flow through Perception.
"""

import asyncio
from collections import deque
from dataclasses import dataclass

from relay_v02 import dev_trace as trace
from relay_v02.walk import valid_frontier_target

from .python_protocol import (
    IgnoredSpeech,
    MineflayerAdapterErrorMessage,
    MineflayerChatResult,
    MineflayerConnectionEnd,
    MineflayerEffectResult,
    MineflayerEntityHurt,
    MineflayerObservation,
    MineflayerSelfDamage,
)
from .v02_effects import BoundHurt, visible_attack_mobs, visible_mob
from .v02_move import MoveHold, StaleBeforeDispatch

_MAX_LATE_PROBES = 8


@dataclass
class _Reply:
    key: str
    effect: str
    future: asyncio.Future
    expected_destination: str | None


class NativeChannel:
    def __init__(self, child, chat=None):
        self.child = child
        self.chat = chat
        self.session = child.started.session_id
        self.live = False
        self.actor = None
        self.epoch = 0
        self.latest = None
        self._last_forced_move = None
        self.hurts = deque(maxlen=16)
        self.mob = self.mob_since = None
        self.attack_mobs = {}
        self._waiting = None
        self._reading = False
        self._last = child.started.seq
        self._late_effect = None
        self._late_probes: dict[str, str | None] = {}
        self._unaccepted = None

    @property
    def sequence(self):
        return self._last

    def unforced_since(self, epoch, sequence):
        """Keep a same-body pose witness from surviving an accepted correction."""
        return (
            self.live and self.epoch == epoch
            and (self._last_forced_move is None or self._last_forced_move <= sequence)
        )

    def invalidate(self):
        self.live = False
        self.actor = None
        self.latest = None
        self._last_forced_move = None
        self.hurts.clear()
        if self.chat is not None:
            self.chat.invalidate()
        self.mob = self.mob_since = None
        self.attack_mobs = {}
        self._unaccepted = self._late_effect = None
        self._late_probes.clear()
        reply = self._waiting
        if reply is not None and not reply.future.done():
            reply.future.set_exception(MoveHold("native body no longer available"))

    def _deliver(self, key, effect, item, *, validate_only=False):
        reply = self._waiting
        if effect == "probe" and key in self._late_probes:
            self._validate_probe_destination(item, self._late_probes[key])
            if not validate_only:
                del self._late_probes[key]
            return
        if self._late_effect == (key, effect):
            self._late_effect = None
            return
        if reply is None or reply.future.done() or (key, effect) != (reply.key, reply.effect):
            raise MoveHold("unexpected native response")
        if effect == "probe":
            self._validate_probe_destination(item, reply.expected_destination)
        if not validate_only:
            reply.future.set_result(item)

    @staticmethod
    def _validate_probe_destination(item, expected):
        # Late observations may be considered as observations, never results.
        # Preserve precisely the same destination correlation as an on-time probe.
        status = item.snapshot.destination_status
        step = item.snapshot.footing
        walk = step.walk if step is not None else None
        anchors = (*walk.approaches, walk.destination) if walk is not None else ()
        if (status is not None and status.target != expected) or (
            expected is not None and step is not None
            and (valid_frontier_target(expected) or not any(anchor is not None and anchor.target == expected
                    for anchor in anchors))
        ):
            raise MoveHold("unexpected native MOVE destination evidence")

    async def read(self):
        if self._reading:
            raise RuntimeError("native transport has one observation reader")
        self._reading = True
        try:
            if self._unaccepted is not None:
                raise MoveHold("probe failed body observation checks")
            while True:
                item = await self.child.receive()
                if item.session_id != self.session or item.seq <= self._last:
                    raise MoveHold("native session or sequence changed")
                self._last = item.seq
                if isinstance(item, IgnoredSpeech):
                    continue
                if self.chat is not None and isinstance(item, MineflayerChatResult):
                    self.chat.acknowledge(item)
                    continue
                if isinstance(item, MineflayerEffectResult):
                    self._deliver(item.action_id, item.effect, item)
                    continue
                if isinstance(item, MineflayerObservation):
                    if item.kind in ("death", "respawn", "spawn") or item.snapshot.health <= 0:
                        self.invalidate()
                    if item.kind == "probe":
                        self._deliver(item.request_id, "probe", item, validate_only=True)
                        self._unaccepted = item
                elif isinstance(item, MineflayerEntityHurt):
                    if (
                        self.live
                        and self.actor is not None
                        and item.witness is not None
                        and item.actor_entity_id == self.actor.entity_id
                        and item.entity_id in self.attack_mobs
                    ):
                        # Freeze the generation at the hurt, not at the later
                        # after-probe. A hit can legitimately precede despawn.
                        self.hurts.append(BoundHurt(self.attack_mobs[item.entity_id][2], item))
                elif isinstance(item, (MineflayerConnectionEnd, MineflayerAdapterErrorMessage)):
                    self.invalidate()
                return item
        except BaseException:
            self.invalidate()
            raise
        finally:
            self._reading = False

    def matches_damage(self, event: MineflayerSelfDamage) -> bool:
        return (
            self.live
            and self.latest is not None
            and event.session_id == self.session
            and self.latest.seq < event.seq == self._last
            and event.actor == self.actor
        )

    def accept(self, item):
        """Called only after the observation adapter's lifecycle and snapshot checks."""
        if (
            not isinstance(item, MineflayerObservation)
            or item.session_id != self.session
            or item.seq != self._last
        ):
            raise MoveHold("unmatched observation")
        if item.kind == "spawn":
            self.actor = item.snapshot.actor
            if self.actor is not None and self.actor.spawn_seq != item.seq:
                self.invalidate()
                raise MoveHold("unmatched native spawn")
            self.epoch += 1
            self.live = True
        if self.actor != item.snapshot.actor:
            self.invalidate()
            raise MoveHold("controlled actor changed without a new spawn")
        if not self.live or item.snapshot.health <= 0:
            raise MoveHold("native body is not currently live")
        self.latest = item
        if item.kind == "forcedMove":
            self._last_forced_move = item.seq
        prior = self.attack_mobs if item.kind != "entity_renewed" else {}
        visible = visible_attack_mobs(item)
        self.attack_mobs = {
            e.entity_id: (
                e.name, e.entity_type,
                e.born_seq if e.born_seq is not None else (
                    prior[e.entity_id][2]
                    if prior.get(e.entity_id, ())[:2] == (e.name, e.entity_type) else item.seq
                )
            )
            for e in visible
        }
        mob = visible_mob(item, visible)
        self.mob = mob if mob in self.attack_mobs else None
        self.mob_since = self.attack_mobs[mob][2] if self.mob is not None else None
        if item.kind == "probe":
            if item is not self._unaccepted:
                raise MoveHold("unmatched native probe")
            self._unaccepted = None
            self._deliver(item.request_id, "probe", item)

    async def exchange(self, epoch, key, effect, send, *, expected_destination=None, **fields):
        if not self.live or epoch != self.epoch or self._waiting is not None:
            raise MoveHold("stale or concurrent native operation")
        if key in self._late_probes:
            raise MoveHold("native probe ID is still awaiting late evidence")
        if effect == "probe" and len(self._late_probes) >= _MAX_LATE_PROBES:
            # Refuse before invoking send, rather than overwrite a previously
            # admitted late response or accept an unbounded backlog.
            raise MoveHold("native late probe backlog full")
        future = asyncio.get_running_loop().create_future()
        self._waiting = _Reply(key, effect, future, expected_destination)
        try:
            await send(key, **fields)
            # Cancelling the caller must not synchronously cancel the reader's
            # correlation slot. The matching START ACK can arrive in this turn,
            # before this coroutine has registered it as a late response.
            item = await asyncio.shield(future)
            if not self.live or self.epoch != epoch:
                raise MoveHold("native response crossed a body transition")
            return item
        except BaseException:
            if not future.done() and self.live and self.epoch == epoch:
                # Late replies are consumed once, never used to settle or retry.
                if effect == "probe":
                    self._late_probes[key] = expected_destination
                else:
                    self._late_effect = (key, effect)
            raise
        finally:
            self._waiting = None
            if future.done() and not future.cancelled():
                future.exception()

    async def watch_destination(self, epoch, key, destination):
        return await self.exchange(
            epoch, key, "probe", self.child.send_observe, expected_destination=destination,
        )

    async def probe(self, epoch, key, *, settled_step=None, destination=None):
        fields = {"settled_step": settled_step} if settled_step is not None else {}
        if destination is not None:
            fields["destination"] = destination
        return await self.exchange(
            epoch, key, "probe", self.child.send_observe, expected_destination=destination, **fields,
        )


class BoundMove:
    """A release may never be applied to a replacement body."""

    def __init__(self, channel, validate, *, destination=None):
        self.channel = channel
        self.epoch = channel.epoch
        self.validate = validate
        self.destination = destination
        self.before = None

    async def probe(self, request_id):
        row = await self.channel.probe(self.epoch, request_id)
        if self.before is None:
            self.before = row
            self.validate(row)
        return row

    async def pulse(self, action_id, control, milliseconds):
        if self.before is None:
            raise MoveHold("MOVE requires a fresh probe")
        if not self.channel.live or self.channel.epoch != self.epoch or self.channel._waiting is not None:
            raise StaleBeforeDispatch("native owner unavailable before START")
        # validate marks the local grant spent only after this synchronous
        # owner guard. No suspension before exchange's send callback.
        remaining = self.validate(self.channel.latest)
        step = self.before.snapshot.footing
        # Reached callback boundary, not physical success.
        trace.emit("world.dispatch_phase", operation="MOVE", phase="START_CALLBACK", action_id=action_id)
        return await self.channel.exchange(
            self.epoch,
            action_id,
            "set_control",
            self.channel.child.send_set_control,
            control=control,
            state=True,
            pulse_ms=milliseconds,
            witness=self.before.request_id,
            remaining=remaining,
            **({"step_seq": step.source_seq} if step is not None else {}),
            **({"destination": self.destination} if self.destination is not None else {}),
        )

    async def stop(self, action_id):
        if self.before is None:
            raise MoveHold("missing native MOVE witness")
        return await self.channel.exchange(
            self.epoch,
            action_id,
            "clear_controls",
            self.channel.child.send_clear_controls,
            witness=self.before.request_id,
        )
