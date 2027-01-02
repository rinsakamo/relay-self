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
    MineflayerAttackCue,
    MineflayerChatResult,
    MineflayerConnectionEnd,
    MineflayerEffectResult,
    MineflayerEntityHurt,
    MineflayerItemCollection,
    MineflayerObservation,
    MineflayerRetiredEffect,
    MineflayerRetiredObserve,
    MineflayerSelfDamage,
)
from .v02_effects import BoundHurt, visible_attack_mobs, visible_mob
from .v02_move import MoveHold, StaleBeforeDispatch

_MAX_LATE_PROBES = 8


def _world_scope(row):
    snapshot = row.snapshot
    return (snapshot.observed_objects.scope if snapshot.observed_objects is not None else
            snapshot.look_focus.scope if snapshot.look_focus is not None else None)


@dataclass
class _Reply:
    key: str
    effect: str
    future: asyncio.Future
    expected_destination: str | None
    expected_direction: tuple[float, float] | None = None


class NativeChannel:
    def __init__(self, child, chat=None):
        self.child = child
        self.chat = chat
        self.session = child.started.session_id
        self.live = False
        self.actor = None
        self.epoch = 0
        self.latest = None
        self._last_probe = None
        self._last_world_scope = None
        self._admitted_world_scope = None
        self._last_forced_move = None
        self.hurts = deque(maxlen=16)
        self.mob = self.mob_since = None
        self.attack_mobs = {}
        self._waiting = None
        self._reading = False
        self._last = child.started.seq
        self._late_effect = None
        self._late_probes: dict[str, str | tuple[float, float] | None] = {}
        self._unaccepted = None
        # Tombstones are negative read correlation only; never effects or old
        # probe observations. Bound by the existing late-RPC backlog plus one.
        self._retired_probes = {}
        self._retired_effects = {}
        self._dying_reads = None

    @property
    def sequence(self):
        return self._last

    def unforced_since(self, epoch, sequence):
        """Keep a same-body pose witness from surviving an accepted correction."""
        return (
            self.live and self.epoch == epoch
            and (self._last_forced_move is None or self._last_forced_move <= sequence)
        )

    def invalidate(self, *, preserve_retired=False):
        if not preserve_retired:
            self._retired_probes.clear()
            self._retired_effects.clear()
            self._dying_reads = None
        self.live = False
        self.actor = None
        self.latest = None
        self._last_probe = None
        self._last_world_scope = None
        self._admitted_world_scope = None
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

    def _body_transition(self, item):
        actor = item.snapshot.actor
        # Health-zero may precede the actual death event. Preserve only old
        # read IDs provisionally; no rejection can be consumed until exact death.
        scope = _world_scope(item)
        if (self.live and actor is not None and actor == self.actor
                and item.snapshot.health == 0
                and self._last_world_scope == self._admitted_world_scope
                and (scope is None or self._last_world_scope is None
                    or scope == self._last_world_scope)):
            keys = list(self._late_probes)
            reply = self._waiting
            if reply is not None and reply.effect == "probe" and not reply.future.done():
                keys.append(reply.key)
            effects = [self._late_effect] if self._late_effect is not None else []
            if reply is not None and reply.effect != "probe" and not reply.future.done():
                effects.append((reply.key, reply.effect))
            self._dying_reads = (actor, self.epoch, self._last_world_scope, tuple(keys), tuple(effects))
        if item.kind == "death":
            prior = self._dying_reads
            if (prior is not None and actor == prior[0] and item.snapshot.health == 0
                    and (scope is None or prior[2] is None or scope == prior[2])):
                for key in prior[3]:
                    # Eviction is fail-closed: an unmatched later refusal is
                    # still fatal, not silently accepted or relabelled.
                    if len(self._retired_probes) >= _MAX_LATE_PROBES + 1:
                        self._retired_probes.pop(next(iter(self._retired_probes)))
                    self._retired_probes[key] = (actor, prior[1], item.seq)
                for key in prior[4]:
                    if len(self._retired_effects) >= _MAX_LATE_PROBES + 1:
                        self._retired_effects.pop(next(iter(self._retired_effects)))
                    self._retired_effects[key] = (actor, prior[1], item.seq)
            self._dying_reads = None
        elif (item.kind in ("respawn", "spawn") or self._dying_reads is not None
              and (actor != self._dying_reads[0] or (scope is not None
                   and self._dying_reads[2] is not None and scope != self._dying_reads[2]))):
            self._dying_reads = None  # A new body or contradictory scope is not death proof.
        self.invalidate(preserve_retired=True)

    def _retired_observation(self, item):
        old = self._retired_probes.get(item.request_id)
        reply = self._waiting
        same = (old is not None and item.actor == old[0] and item.death_seq == old[2]
                and old[1] <= self.epoch and (not self.live or old[1] < self.epoch)
                and not (reply is not None and not reply.future.done() and reply.key == item.request_id)
                and item.request_id not in self._late_probes)
        trace.emit("world.native_retired_observe", seq=item.seq, request_id=item.request_id,
                   actor=item.actor, death_seq=item.death_seq, capture=item.capture,
                   old_epoch=old[1] if old else None,
                   epoch=self.epoch, live=self.live, consumer_pending=reply.effect if reply else None,
                   decision="MATCHED_REFUSAL" if same else "UNMATCHED")
        if not same:
            raise MoveHold("unmatched retired native observation refusal")
        del self._retired_probes[item.request_id]

    def _retired_effect(self, item):
        key = (item.action_id, item.effect)
        old = self._retired_effects.get(key)
        reply = self._waiting
        same = (old is not None and item.actor == old[0] and item.death_seq == old[2]
                and old[1] <= self.epoch and (not self.live or old[1] < self.epoch)
                and not (reply is not None and not reply.future.done() and key == (reply.key, reply.effect))
                and self._late_effect != key)
        trace.emit("world.native_retired_effect", seq=item.seq, action_id=item.action_id,
                   effect=item.effect, actor=item.actor, death_seq=item.death_seq,
                   old_epoch=old[1] if old else None, epoch=self.epoch, live=self.live,
                   decision="MATCHED_REFUSAL" if same else "UNMATCHED")
        if not same:
            raise MoveHold("unmatched retired native effect refusal")
        # This is a transport tombstone, NOT a settlement or authority release.
        del self._retired_effects[key]

    def _deliver(self, key, effect, item, *, validate_only=False):
        reply = self._waiting
        if effect == "probe" and key in self._late_probes:
            expected = self._late_probes[key]
            self._validate_probe_destination(item, None if isinstance(expected, tuple) else expected,
                                             expected if isinstance(expected, tuple) else None)
            if not validate_only:
                del self._late_probes[key]
            return
        if self._late_effect == (key, effect):
            self._late_effect = None
            return
        if reply is None or reply.future.done() or (key, effect) != (reply.key, reply.effect):
            raise MoveHold("unexpected native response")
        if effect == "probe":
            self._validate_probe_destination(item, reply.expected_destination, reply.expected_direction)
        if not validate_only:
            reply.future.set_result(item)

    @staticmethod
    def _validate_probe_destination(item, expected, expected_direction=None):
        # Late observations may be considered as observations, never results.
        # Preserve precisely the same destination correlation as an on-time probe.
        direct = item.snapshot.reflex_input
        refusal = item.snapshot.reflex_input_refusal
        if (direct is not None or refusal is not None) and expected_direction is None:
            raise MoveHold("unexpected native reflex input evidence")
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
                if isinstance(item, MineflayerRetiredObserve):
                    self._retired_observation(item)
                    continue
                if isinstance(item, MineflayerRetiredEffect):
                    self._retired_effect(item)
                    continue
                if isinstance(item, MineflayerEffectResult):
                    self._deliver(item.action_id, item.effect, item)
                    continue
                if isinstance(item, MineflayerObservation):
                    if item.kind in ("death", "respawn", "spawn") or item.snapshot.health <= 0:
                        self._body_transition(item)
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

    def matches_damage(self, event: MineflayerSelfDamage | MineflayerAttackCue | MineflayerItemCollection) -> bool:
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
        scope = _world_scope(item)
        if scope is not None:
            if self._admitted_world_scope is None:
                self._admitted_world_scope = scope
            self._last_world_scope = scope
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
            self._last_probe = item
            self._deliver(item.request_id, "probe", item)

    async def exchange(self, epoch, key, effect, send, *, expected_destination=None, **fields):
        if not self.live or epoch != self.epoch or self._waiting is not None:
            raise MoveHold("stale or concurrent native operation")
        if key in self._retired_probes:
            raise MoveHold("native probe ID is still awaiting a retired read refusal")
        if any(key == retired[0] for retired in self._retired_effects):
            raise MoveHold("native action ID is still awaiting a retired effect refusal")
        if key in self._late_probes:
            raise MoveHold("native probe ID is still awaiting late evidence")
        if effect == "probe" and len(self._late_probes) >= _MAX_LATE_PROBES:
            # Refuse before invoking send, rather than overwrite a previously
            # admitted late response or accept an unbounded backlog.
            raise MoveHold("native late probe backlog full")
        future = asyncio.get_running_loop().create_future()
        expected_direction = fields.get("retreat_direction") if effect == "probe" else None
        self._waiting = _Reply(key, effect, future, expected_destination, expected_direction)
        try:
            bound = getattr(self.child, "send_bound", None)
            if self.actor is not None and bound is not None:
                await bound(self.actor, send, key, **fields)
            else:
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
                    self._late_probes[key] = expected_direction if expected_direction is not None else expected_destination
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

    async def probe(self, epoch, key, *, settled_step=None, destination=None, retreat_direction=None):
        fields = {"settled_step": settled_step} if settled_step is not None else {}
        if destination is not None:
            fields["destination"] = destination
        if retreat_direction is not None:
            fields["retreat_direction"] = retreat_direction
        return await self.exchange(
            epoch, key, "probe", self.child.send_observe, expected_destination=destination, **fields,
        )


class BoundMove:
    """A release may never be applied to a replacement body."""

    correlated_preflight_reads = True

    def __init__(self, channel, validate, *, destination=None, preflight=None):
        self.channel = channel
        self.epoch = channel.epoch
        self.validate = validate
        self.destination = destination
        self.before = None
        self._before_scope = None
        self._preflight = preflight

    async def probe(self, request_id):
        if self._preflight is not None:
            # A directional DIRECT response can already own this exact
            # correlated :before read. Consume it once, without a second
            # observation gap or treating it as physical authorization.
            channel, row = self.channel, self._preflight
            self._preflight = None
            if (self.before is not None or row.request_id != request_id
                    or not channel.live or channel.epoch != self.epoch
                    or row is not channel._last_probe or row.snapshot.actor != channel.actor
                    or row.session_id != channel.session or channel.latest is None
                    or channel.latest.seq < row.seq or channel._waiting is not None
                    or (_world_scope(row) is not None and _world_scope(row) != channel._last_world_scope)
                    or channel._late_effect is not None or channel._unaccepted is not None
                    or not channel.unforced_since(self.epoch, row.seq)):
                raise StaleBeforeDispatch("preflight superseded before reservation")
        else:
            row = await self.channel.probe(self.epoch, request_id)
        if self.before is None:
            self.before = row
            self._before_scope = self.channel._last_world_scope
            self.validate(row)
        return row

    def release_current(self, probe):
        """Only the same live, serialized owner may retain a prior read proof."""
        channel = self.channel
        latest_probe = channel._last_probe
        release = probe.snapshot.control_release
        # Omitted optional scope is not a contradiction. A positively
        # observed new dimension/level epoch is, even if a later row omits it.
        scopes = {scope for scope in (self._before_scope, _world_scope(probe), channel._last_world_scope)
                  if scope is not None}
        return (
            len(scopes) <= 1
            and release is not None and self.before is not None
            and release.actor == self.before.snapshot.actor == probe.snapshot.actor == channel.actor
            and channel.live and channel.epoch == self.epoch
            and channel.latest is not None and channel.latest.session_id == probe.session_id == channel.session
            and channel._waiting is None and channel._late_effect is None and channel._unaccepted is None
            and latest_probe is not None and latest_probe.seq >= probe.seq
            # Later ordinary observations omit request-local release. A
            # later accepted probe may corroborate, but never contradict it.
            and latest_probe.snapshot.control_release == release
        )

    async def pulse(self, action_id, control, milliseconds):
        if self.before is None:
            raise MoveHold("MOVE requires a fresh probe")
        if not self.channel.live or self.channel.epoch != self.epoch or self.channel._waiting is not None:
            raise StaleBeforeDispatch("native owner unavailable before START")
        # validate marks the local grant spent only after this synchronous
        # owner guard. No suspension before exchange's send callback.
        remaining = self.validate(self.channel.latest)
        step = self.before.snapshot.footing or self.before.snapshot.reflex_input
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
