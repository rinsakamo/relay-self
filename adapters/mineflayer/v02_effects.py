"""Journal and physical witnesses for the two checked, non-MOVE game operations."""

import asyncio
import json
import sqlite3
from dataclasses import dataclass

from relay_v02.observations import LIMITS
from relay_v02.persistence import joined_io
from relay_v02.plugins import ObservedReceipt

from .python_protocol import MineflayerEntityHurt
from .v02_move import MoveHold, MoveJournal, _ack, _id, _probe


class StaleTarget(Exception):
    """A pre-reservation target rejection; no physical operation was attempted."""


def food_count(row, target):
    items = row.snapshot.inventory
    if len({item.slot for item in items}) != len(items):
        return None
    count = sum(i.count for i in items if i.name == target)
    return count if 0 <= count <= LIMITS["Inventory"] else None


def food_binding(row, target):
    if row is None or target not in ("bread", "apple"):
        return None
    count, food = food_count(row, target), row.snapshot.food
    if count is not None and 0 <= food <= 20 and int(food) == food:
        return count, int(food)
    return None


def visible_mob(row):
    """Never infer identity from a player name or choose a player as a target."""
    if not row.snapshot.nearby_ready or row.snapshot.actor is None:
        return None
    mobs = [
        e
        for e in row.snapshot.nearby_entities
        if e.name == "zombie" and e.entity_type in ("hostile", "mob") and e.distance <= 3
    ]
    if not mobs:
        return None
    return min(mobs, key=lambda m: (m.distance, m.entity_id)).entity_id


@dataclass(frozen=True)
class BoundHurt:
    generation: int
    event: MineflayerEntityHurt


class EffectJournal(MoveJournal):
    """Keep the measured MOVE ledger; serialize unresolved effects across both tables."""

    @classmethod
    def create(cls, path, self_id):
        journal = super().create(path, self_id)
        with journal._db() as db, db:
            db.execute("""CREATE TABLE effects (
                request_id TEXT PRIMARY KEY, runtime_session TEXT NOT NULL,
                native_session TEXT NOT NULL, run_id TEXT NOT NULL, operation TEXT NOT NULL,
                target TEXT NOT NULL, before_seq INTEGER NOT NULL, state TEXT NOT NULL
                CHECK(state IN ('PREPARED_UNRESOLVED','OBSERVED')), evidence TEXT)""")
            db.execute("""CREATE UNIQUE INDEX one_effect ON effects(state)
                          WHERE state='PREPARED_UNRESOLVED'""")
            for table, other in (("moves", "effects"), ("effects", "moves")):
                db.execute(f"""CREATE TRIGGER guard_{table} BEFORE INSERT ON {table}
                            WHEN EXISTS(SELECT 1 FROM {other} WHERE request_id=NEW.request_id
                                        OR state='PREPARED_UNRESOLVED')
                            BEGIN SELECT RAISE(ABORT, 'operation held'); END""")
        return journal

    def ready(self):
        with self._db() as db:
            guards = db.execute("""SELECT count(*) FROM sqlite_master WHERE type='trigger'
                                  AND name IN ('guard_moves','guard_effects')""").fetchone()[0]
            unknown = db.execute(
                "SELECT 1 FROM effects WHERE state!='OBSERVED' OR evidence IS NULL LIMIT 1"
            ).fetchone()
        return guards == 2 and unknown is None and super().ready()

    def prepare_effect(self, ref, operation, target, before):
        if ref.self_id != self.self_id or operation not in ("EAT", "ATTACK"):
            raise MoveHold("foreign or unsupported native operation")
        _probe(before, before.session_id, _id(ref, "before"), -1)
        with self._db() as db, db:
            try:
                db.execute(
                    "INSERT INTO effects VALUES (?,?,?,?,?,?,?,'PREPARED_UNRESOLVED',NULL)",
                    (
                        ref.request_id,
                        ref.session_id,
                        before.session_id,
                        ref.run_id,
                        operation,
                        target,
                        before.seq,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise MoveHold("prior or unresolved native operation") from exc

    def settle_effect(self, ref, operation, target, before, acknowledgements, after, index, hurt):
        native = before.session_id
        _probe(before, native, _id(ref, "before"), -1)
        expected = ("equip_item", "consume_held") if operation == "EAT" else ("attack_entity",)
        seq = before.seq
        for effect, ack in zip(expected, acknowledgements, strict=True):
            _ack(ack, native, _id(ref, effect), effect, seq)
            seq = ack.seq
        _probe(after, native, _id(ref, f"after:{index}"), seq)
        facts = evidence(operation, target, before, after, hurt, seq)
        if ref.self_id != self.self_id or facts is None:
            raise MoveHold("missing physical evidence")
        encoded = json.dumps(
            dict(
                acks=[a.seq for a in acknowledgements],
                after=after.seq,
                after_id=after.request_id,
                facts=facts,
            ),
            allow_nan=False,
        )
        with self._db() as db, db:
            updated = db.execute(
                """UPDATE effects SET state='OBSERVED', evidence=?
                                   WHERE request_id=? AND runtime_session=? AND native_session=?
                                   AND run_id=? AND operation=? AND target=? AND before_seq=?
                                   AND state='PREPARED_UNRESOLVED'""",
                (
                    encoded,
                    ref.request_id,
                    ref.session_id,
                    native,
                    ref.run_id,
                    operation,
                    target,
                    before.seq,
                ),
            )
            if updated.rowcount != 1:
                raise MoveHold("physical evidence does not match the reservation")


def evidence(operation, target, before, after, hurt, ack_seq):
    if operation == "EAT":
        origin, result = food_binding(before, target), food_binding(after, target)
        if origin is None or result is None:
            return None
        (initial, a), (final, b) = origin, result
        if initial and final == initial - 1 and a < b:
            return dict(count=[initial, final], hunger=[a, b])
    if operation == "ATTACK" and isinstance(hurt, BoundHurt):
        mob = visible_mob(before)
        since, hurt = hurt.generation, hurt.event
        actor = before.snapshot.actor
        if (
            mob is not None
            and actor is not None
            and actor == after.snapshot.actor
            and actor.entity_id == hurt.actor_entity_id
            and actor.spawn_seq <= since <= before.seq
            and before.request_id is not None
            and hurt.witness == before.request_id
            and target == f"{mob}:{since}"
            and hurt.session_id == before.session_id
            and before.seq < ack_seq < hurt.seq < after.seq
            and hurt.entity_id == mob
            and hurt.source_entity_id == hurt.actor_entity_id
            and hurt.actor_entity_id != mob
        ):
            return dict(
                entity=mob, generation=since, actor=actor.entity_id,
                actor_spawn=actor.spawn_seq, witness=hurt.witness, hurt_seq=hurt.seq,
            )
    return None


async def perform_effect(channel, journal, ref, operation, target, valid):
    """Single issue. Only independently observed effects close a reservation."""
    epoch = channel.epoch
    before = await channel.probe(epoch, _id(ref, "before"))
    if not valid(before):
        raise StaleTarget
    await joined_io(journal.prepare_effect, ref, operation, target, before)
    child = channel.child
    if not valid(channel.latest):
        raise MoveHold("target changed after reservation")
    if operation == "EAT":
        steps = (
            ("equip_item", child.send_equip_item, dict(item_name=target)),
            ("consume_held", child.send_consume_held, {}),
        )
    else:
        binding = dict(entity_id=visible_mob(before), seen_since=int(target.split(":")[1]))
        steps = (("attack_entity", child.send_attack_entity, binding),)
    issued = channel.sequence
    acks = []
    for effect, send, fields in steps:
        if operation == "EAT" and (
            not valid(channel.latest)
            or food_binding(channel.latest, target) != food_binding(before, target)
        ):
            raise MoveHold("food binding changed before consumption")
        key = _id(ref, effect)
        ack = await channel.exchange(epoch, key, effect, send, witness=before.request_id, **fields)
        _ack(ack, channel.session, key, effect, acks[-1].seq if acks else issued)
        acks.append(ack)
    for index in range(5):
        if index:
            await asyncio.sleep(0.1)
        after = await channel.probe(epoch, _id(ref, f"after:{index}"))
        hurt = (
            next(
                (
                    h
                    for h in reversed(channel.hurts)
                    if acks[-1].seq < h.event.seq < after.seq
                    and h.event.witness == before.request_id
                    and h.event.source_entity_id == h.event.actor_entity_id
                    and f"{h.event.entity_id}:{h.generation}" == target
                ),
                None,
            )
            if operation == "ATTACK"
            else None
        )
        if evidence(operation, target, before, after, hurt, acks[-1].seq) is not None:
            await joined_io(
                journal.settle_effect,
                ref,
                operation,
                target,
                before,
                tuple(acks),
                after,
                index,
                hurt,
            )
            return ObservedReceipt(
                ref,
                after.seq,
                "OBSERVED_CONSUMPTION" if operation == "EAT" else "OBSERVED_HIT",
                operation,
                target,
                channel.session,
                before.seq,
                acks[-1].seq,
                None,
                "SUCCESS",
            )
    raise MoveHold("ACK without independently observed effect")
