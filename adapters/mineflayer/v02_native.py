"""One receive owner for continuous perception and correlated native RPCs.

Only the WorldBody's observation path calls read(). An operation registers one
expected response before a write. Probe frames still flow through Perception.
"""

import asyncio
from collections import deque
from dataclasses import dataclass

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
from .v02_effects import BoundHurt, visible_mob
from .v02_move import MoveHold


@dataclass
class _Reply:
    key: str
    effect: str
    future: asyncio.Future


class NativeChannel:
    def __init__(self, child, chat=None):
        self.child = child
        self.chat = chat
        self.session = child.started.session_id
        self.live = False
        self.actor = None
        self.epoch = 0
        self.latest = None
        self.hurts = deque(maxlen=16)
        self.mob = self.mob_since = None
        self._waiting = None
        self._reading = False
        self._last = child.started.seq
        self._late_effect = self._late_probe = None
        self._unaccepted = None

    @property
    def sequence(self):
        return self._last

    def invalidate(self):
        self.live = False
        self.actor = None
        self.latest = None
        self.hurts.clear()
        if self.chat is not None:
            self.chat.invalidate()
        self.mob = self.mob_since = None
        self._unaccepted = self._late_effect = self._late_probe = None
        reply = self._waiting
        if reply is not None and not reply.future.done():
            reply.future.set_exception(MoveHold("native body no longer available"))

    def _deliver(self, key, effect, item, *, validate_only=False):
        reply = self._waiting
        if effect == "probe" and self._late_probe is not None and key == self._late_probe:
            if not validate_only:
                self._late_probe = None
            return
        if self._late_effect == (key, effect):
            self._late_effect = None
            return
        if reply is None or reply.future.done() or (key, effect) != (reply.key, reply.effect):
            raise MoveHold("unexpected native response")
        if not validate_only:
            reply.future.set_result(item)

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
                        and item.entity_id == self.mob
                        and self.mob_since is not None
                    ):
                        # Freeze the generation at the hurt, not at the later
                        # after-probe. A hit can legitimately precede despawn.
                        self.hurts.append(BoundHurt(self.mob_since, item))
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
        mob = visible_mob(item)
        if mob != self.mob or item.kind == "entity_renewed":
            self.mob = mob
            self.mob_since = item.seq if mob is not None else None
        if item.kind == "probe":
            if item is not self._unaccepted:
                raise MoveHold("unmatched native probe")
            self._unaccepted = None
            self._deliver(item.request_id, "probe", item)

    async def exchange(self, epoch, key, effect, send, **fields):
        if not self.live or epoch != self.epoch or self._waiting is not None:
            raise MoveHold("stale or concurrent native operation")
        future = asyncio.get_running_loop().create_future()
        self._waiting = _Reply(key, effect, future)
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
                    self._late_probe = key
                else:
                    self._late_effect = (key, effect)
            raise
        finally:
            self._waiting = None
            if future.done() and not future.cancelled():
                future.exception()

    async def probe(self, epoch, key):
        return await self.exchange(epoch, key, "probe", self.child.send_observe)


class BoundMove:
    """A release may never be applied to a replacement body."""

    def __init__(self, channel, validate):
        self.channel = channel
        self.epoch = channel.epoch
        self.validate = validate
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
        remaining = self.validate(self.channel.latest)
        step = self.before.snapshot.footing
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
