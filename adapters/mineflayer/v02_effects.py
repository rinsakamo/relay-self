"""Journal and physical witnesses for checked, non-MOVE game operations."""

import asyncio
import json
import math
import sqlite3
from contextlib import suppress
from dataclasses import asdict, dataclass, replace

from relay_v02.agro import AGRO_EFFECTS, AGRO_REASONS
from relay_v02.classification_profiles import minecraft_food_profile
from relay_v02.creation import CREATE_REASONS
from relay_v02.equipment import (
    EQUIPMENT_EFFECTS,
    EQUIPMENT_REASONS,
    equipment_confirmed,
    equipment_effect,
    selected_offer,
)
from relay_v02.look import LOOK_REASON
from relay_v02.persistence import joined_io
from relay_v02.plugins import ObservedReceipt, Receipt, Ref
from relay_v02.release import DROP_EFFECT, DROP_REASON
from relay_v02.survival import REFLEX_OXYGEN_LIMIT

from .danger_profile import mob_danger
from .python_protocol import (
    PASSIVE_EFFECT_RELEASE_KINDS,
    MineflayerEffectResult,
    MineflayerEntityHurt,
    MineflayerObservation,
)
from .v02_agro import agro_binding, agro_evidence, same_agro_site
from .v02_creation import CREATION_EFFECT, creation_binding, creation_effect_evidence
from .v02_gather import gather_binding, gather_evidence
from .v02_look import LOOK_EFFECT, look_binding, look_evidence
from .v02_menu import MENU_EFFECTS, MENU_REASONS, menu_binding, menu_evidence
from .v02_move import (
    CancelledBeforeDispatch,
    MoveHold,
    MoveJournal,
    NativeNotApplied,
    PreflightReadTimeout,
    StaleBeforeDispatch,
    StoppedBeforeDispatch,
    _ack,
    _bounded,
    _fenced_io,
    _id,
    _probe,
    definitely_not_applied,
    discard_before_dispatch,
    dispatch_phase,
    reserve_before_dispatch,
    settle_confirmed,
)
from .v02_production import carried_totals
from .v02_release import drop_effect_evidence, same_drop_binding


class StaleTarget(Exception):
    """A pre-reservation target rejection; no physical operation was attempted."""


def food_count(row, target):
    stock = carried_totals(row.snapshot.inventory)
    return stock[target] if stock is not None else None


def food_binding(row, target):
    if row is None or target not in minecraft_food_profile()["edible"]:
        return None
    count, food = food_count(row, target), row.snapshot.food
    if count is not None and 0 <= food <= 20 and int(food) == food:
        return count, int(food)
    return None


def equipment_view(row):
    if row is None or not row.snapshot.hand_ready or row.snapshot.actor is None:
        return None
    view = row.snapshot.equipment
    if view is None:
        return None
    items = {item.slot: item for item in row.snapshot.inventory}
    if len(items) != len(row.snapshot.inventory):
        return None
    for slot, code in enumerate(view.carry, 9):
        item = items.get(slot)
        if (code == 0) != (item is None):
            return None
        known = view.item_name(code)
        if known is not None and (item is None or (item.count, item.name) != (1, known)):
            return None
    return view


def equipment_binding(row, operation, target):
    view = equipment_view(row)
    bound = selected_offer(operation, view, target)
    if bound is None:
        return None
    return row.snapshot.actor, view.slots


def visible_attack_mobs(row):
    """Finite, physically observed non-player mobs in direct reach."""
    if not row.snapshot.nearby_ready or row.snapshot.actor is None:
        return ()
    return tuple(
        e for e in row.snapshot.nearby_entities
        if e.name not in (None, "", "unknown", "entity", "player")
        and e.entity_type in ("animal", "mob", "hostile", "passive", "water_creature")
        and not e.protected and getattr(e, "born_seq", None) != 0 and e.distance <= 3
        and e.entity_id != row.snapshot.actor.entity_id
    )


def visible_mob(row, attack_mobs=None):
    """Compatibility scalar from the same current, reachable mob facts.

    This is a potential-danger hint, not the Self's judgment or an attack grant.
    """
    mobs = [e for e in (visible_attack_mobs(row) if attack_mobs is None else attack_mobs)
            if mob_danger(e.name, e.entity_type) is True]
    if not mobs:
        return None
    return min(mobs, key=lambda m: (m.distance, m.entity_id)).entity_id


@dataclass(frozen=True)
class BoundHurt:
    generation: int
    event: MineflayerEntityHurt


def authority_effects(operation, before):
    """Audited native writer sequence. A prefix is valid only when the host
    proves that no subsequent step was dispatched."""
    if operation == "EAT":
        return ("equip_item", "consume_held")
    if operation in EQUIPMENT_EFFECTS:
        return (equipment_effect(operation, before.snapshot.equipment),)
    effect = (CREATION_EFFECT | AGRO_EFFECTS | {
        "DROP": DROP_EFFECT, "ATTACK": "attack_entity", "SWIM": "swim_escape",
        "DIG": "dig_block", "LOOK": LOOK_EFFECT, "BRACE": "brace_item",
    }).get(operation)
    return (effect,) if effect else ()


def released_prefix(operation, before, ref, acks):
    expected = authority_effects(operation, before)
    if not acks or len(acks) > len(expected):
        return False
    seq = before.seq
    for index, ack in enumerate(acks):
        if (
            not isinstance(ack, MineflayerEffectResult) or ack.session_id != before.session_id
            or ack.effect != expected[index] or ack.action_id != _id(ref, ack.effect)
            or ack.seq <= seq
        ):
            return False
        # A prior step may have changed the world. The last explicitly
        # unissued step can end that prefix, but is never proof of no effect
        # for the entire reservation. The first no-effect uses its own path.
        not_applied = (index > 0 and index == len(acks) - 1
                       and ack.dispatch == "NOT_APPLIED" and ack.result == "rejected")
        if not not_applied and (ack.authority_released is not True or ack.dispatch is not None):
            return False
        if index < len(acks) - 1 and ack.result != "applied":
            return False
        seq = ack.seq
    return True


def fresh_release_prefix(operation, before, ref, acks, effect, after, issued, rejected=None):
    """An exact sent prefix, including its final writer's independent proof."""
    expected = authority_effects(operation, before)
    if (len(acks) >= len(expected) or effect != expected[len(acks)]
            or acks and (not released_prefix(operation, before, ref, acks)
                         or any(ack.result != "applied" for ack in acks))):
        return False
    minimum = max(issued, acks[-1].seq if acks else before.seq)
    if rejected is not None:
        if (not isinstance(rejected, MineflayerEffectResult)
                or rejected.result not in {"rejected", "applied"}
                or rejected.session_id != before.session_id
                or rejected.action_id != _id(ref, effect) or rejected.effect != effect
                or rejected.seq <= minimum or rejected.dispatch is not None):
            return False
        minimum = rejected.seq
    if not isinstance(after, MineflayerObservation):
        return False
    proof = after.snapshot.effect_release
    linked = (
        after.kind == "probe" and after.request_id == _id(ref, f"effect_release:{effect}")
        or after.kind in PASSIVE_EFFECT_RELEASE_KINDS and after.request_id is None
    )
    return (proof is not None and proof.action_id == _id(ref, effect)
            and proof.actor == before.snapshot.actor
            and after.snapshot.actor == before.snapshot.actor
            and after.session_id == before.session_id and linked and after.seq > minimum
            and (operation != "BRACE" or after.snapshot.defense_active is not True))


@dataclass(frozen=True, slots=True)
class PendingEffectRelease:
    """One attempted effect writer, not a retry or an observed result."""
    ref: Ref
    operation: str
    target: str
    before: MineflayerObservation
    prefix: tuple[MineflayerEffectResult, ...]
    effect: str
    issued: int
    epoch: int
    ack: MineflayerEffectResult | None = None

    def matches(self, after):
        return fresh_release_prefix(
            self.operation, self.before, self.ref, self.prefix,
            self.effect, after, self.issued, self.ack,
        )

    def retire(self, journal, after):
        return journal.retire_released_effect(
            self.ref, self.operation, self.target, self.before,
            self.prefix, after, (self.effect, self.issued, self.ack),
        )


def _observed_scopes(snapshot):
    # No geometry or inventory is inferred from an empty current view. But
    # an explicitly different world/column epoch cannot certify old work.
    return {
        (view.level, view.epoch)
        for view in (snapshot.observed_objects, snapshot.look_focus, snapshot.release)
        if view is not None
    }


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
        if ref.self_id != self.self_id or operation not in (
            "EAT", "ATTACK", "DIG", "SLEEP", "DROP", "LOOK", "SWIM", "BRACE", *CREATION_EFFECT, *EQUIPMENT_EFFECTS,
            *AGRO_EFFECTS, *MENU_EFFECTS,
        ):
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

    def discard_unissued_effect(self, ref, operation, target, before):
        """The same no-send boundary as MOVE; never close an uncertain effect."""
        with self._db() as db, db:
            if ref.self_id != self.self_id or db.execute(
                """DELETE FROM effects WHERE request_id=? AND runtime_session=? AND native_session=?
                   AND run_id=? AND operation=? AND target=? AND before_seq=?
                   AND state='PREPARED_UNRESOLVED' AND evidence IS NULL""",
                (ref.request_id, ref.session_id, before.session_id, ref.run_id,
                 operation, target, before.seq),
            ).rowcount != 1:
                raise MoveHold("unissued effect did not match the reserved operation")
        with self._db() as db:
            if db.execute("SELECT 1 FROM effects WHERE request_id=?", (ref.request_id,)).fetchone():
                raise MoveHold("unissued effect disposal could not be read back")
        if not self.ready():
            raise MoveHold("another unresolved physical reservation remains")

    def retire_released_effect(self, ref, operation, target, before, acks, after, fresh=None):
        """Archive only the exact old reservation, without asserting its effect."""
        native = before.session_id
        actor = before.snapshot.actor
        _probe(before, native, _id(ref, "before"), -1)
        if actor is None or ref.self_id != self.self_id:
            raise MoveHold("unmatched effect authority release")
        if fresh is None:
            if operation == "BRACE":
                raise MoveHold("BRACE requires independently linked release")
            if not released_prefix(operation, before, ref, acks):
                raise MoveHold("unmatched effect authority release")
            ack = acks[-1]
            _probe(after, native, _id(ref, "authority_release"), ack.seq)
        else:
            effect, issued, ack = fresh
            if not fresh_release_prefix(operation, before, ref, acks, effect, after, issued, ack):
                raise MoveHold("unmatched fresh effect authority release")
        previous_scope = _observed_scopes(before.snapshot)
        current_scope = _observed_scopes(after.snapshot)
        # An ordinary ACK + probe still needs the established current-body
        # readiness witness. An exact independent effect_release already
        # certifies this old writer; unknown current hand/water facts limit
        # the next action, not retirement of that demonstrably ended writer.
        if after.snapshot.actor != actor or (fresh is None and (
            after.snapshot.water_state is None if operation == "SWIM" else
            operation != "LOOK" and not after.snapshot.hand_ready
        )) or (previous_scope and current_scope and len(previous_scope | current_scope) != 1):
            raise MoveHold("effect release lacks current same-body evidence")
        with self._db() as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT * FROM effects WHERE request_id=? AND runtime_session=?
                AND native_session=? AND run_id=? AND operation=? AND target=? AND before_seq=?
                AND state='PREPARED_UNRESOLVED' AND evidence IS NULL""",
                (ref.request_id, ref.session_id, native, ref.run_id, operation, target, before.seq)).fetchone()
            if row is None:
                raise MoveHold("effect authority release does not match old reservation")
            expected = self._archive(db, "effects", row, "EFFECT_AUTHORITY_RELEASED", dict(
                actor=asdict(actor), before=before.seq, ack=asdict(ack) if ack else None,
                acks=[asdict(a) for a in acks], probe=after.seq, probe_id=after.request_id,
                **({"effect_release": asdict(after.snapshot.effect_release), "issued": issued,
                    "observation_kind": after.kind} if fresh else {}),
            ))
        if not self._retired_readback(expected) or not self.ready():
            raise MoveHold("unknown effect retirement not confirmed")
        return True

    def confirmed_effect(self, ref, operation, target, before):
        with self._db() as db:
            row = db.execute(
                """SELECT state,evidence FROM effects WHERE request_id=? AND runtime_session=?
                   AND native_session=? AND run_id=? AND operation=? AND target=? AND before_seq=?""",
                (ref.request_id, ref.session_id, before.session_id, ref.run_id, operation, target, before.seq),
            ).fetchone()
        return ref.self_id == self.self_id and row is not None and row[0] == "OBSERVED" and (
            row[1] is not None and self.ready()
        )

    def settle_effect(self, ref, operation, target, before, acknowledgements, after, index, hurt):
        native = before.session_id
        _probe(before, native, _id(ref, "before"), -1)
        expected = {
            "EAT": ("equip_item", "consume_held"),
            "ATTACK": ("attack_entity",),
            "DIG": ("dig_block",),
            "LOOK": (LOOK_EFFECT,),
            "SWIM": ("swim_escape",),
            "BRACE": ("brace_item",),
            "DROP": (DROP_EFFECT,),
            **{kind: (effect,) for kind, effect in (CREATION_EFFECT | EQUIPMENT_EFFECTS | AGRO_EFFECTS | MENU_EFFECTS).items()},
        }[operation]
        if operation in EQUIPMENT_EFFECTS:
            expected = (equipment_effect(operation, before.snapshot.equipment),)
        seq = before.seq
        for effect, ack in zip(expected, acknowledgements, strict=True):
            _ack(ack, native, _id(ref, effect), effect, seq)
            if operation == "SWIM" and ack.authority_released is not True:
                raise MoveHold("aquatic controls release unconfirmed")
            seq = ack.seq
        if operation == "BRACE":
            if not fresh_release_prefix(operation, before, ref, (), "brace_item",
                                        after, before.seq, acknowledgements[0]):
                raise MoveHold("BRACE release not independently proven")
        else:
            _probe(after, native, _id(ref, f"after:{index}"), seq)
        facts = evidence(operation, target, before, after, hurt, seq)
        if ref.self_id != self.self_id or facts is None:
            raise MoveHold("missing physical evidence")
        self._complete_effect(ref, operation, target, before, after, acknowledgements, facts)

    def _complete_effect(self, ref, operation, target, before, after, acknowledgements, facts):
        native = before.session_id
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
    if operation == "BRACE":
        a, b = before.snapshot, after.snapshot
        proof = b.effect_release
        if (target == "self" and a.actor is not None and a.actor == b.actor
                and a.defense_available is True and a.defense_active is not True
                and b.defense_used is True and b.defense_active is False
                and proof is not None and proof.actor == a.actor
                and before.request_id is not None and before.request_id.endswith(":before")
                and proof.action_id == before.request_id[:-7] + ":brace_item"
                and after.request_id == before.request_id[:-7] + ":effect_release:brace_item"
                and before.seq < ack_seq < after.seq
                and len(_observed_scopes(a) | _observed_scopes(b)) <= 1):
            return dict(shield_activated=True, shield_released=True, witness=after.request_id)
        return None
    if operation == "SWIM":
        a,b=before.snapshot.water_state,after.snapshot.water_state
        oxygen = before.snapshot.oxygen_level
        emergency = (target == "surface" and oxygen is not None and 0 <= oxygen < REFLEX_OXYGEN_LIMIT + 1
                     and a is not None and a.in_water is True and a.submerged is True)
        if (a is None or b is None or not emergency and a.escape != target
                or before.snapshot.actor is None or before.snapshot.actor != after.snapshot.actor
                or before.session_id != after.session_id or not before.seq < ack_seq < after.seq
                or len(_observed_scopes(before.snapshot) | _observed_scopes(after.snapshot)) > 1
                or b.submerged is not False):
            return None
        origin,final=before.snapshot.position,after.snapshot.position
        rise=final.y-origin.y
        horizontal=math.hypot(final.x-origin.x,final.z-origin.z)
        if target == "surface" and a.submerged is True and (
                a.escape == "surface" and abs(rise) <= 16 and horizontal <= 8
                or emergency and abs(rise) <= 7 and horizontal <= 2
        ) or target == "shore" and (
                a.in_water is True and b.in_water is False and b.grounded is True and .1 < horizontal <= 2):
            return dict(target=target,submerged=[a.submerged,b.submerged],in_water=[a.in_water,b.in_water],
                        rise_blocks=rise,horizontal_blocks=horizontal)
        return None
    if operation in AGRO_EFFECTS:
        return agro_evidence(operation, target, before, after)
    if operation == "DROP":
        return drop_effect_evidence(target, before, after)
    if operation in EQUIPMENT_EFFECTS:
        bound = equipment_binding(before, operation, target)
        view = equipment_view(after)
        if (
            bound is not None and view is not None and after.snapshot.actor == bound[0]
            and equipment_confirmed(
                operation, target, before.snapshot.equipment, view,
                before.request_id.removesuffix(":before") + ":" + equipment_effect(operation, before.snapshot.equipment),
            )
        ):
            return dict(before=bound[1], after=view.slots, proof=view.proof)
        return None
    if operation in MENU_EFFECTS:
        return menu_evidence(operation,target,before,after)
    if operation in CREATION_EFFECT:
        return creation_effect_evidence(operation, target, before, after)
    if operation == "LOOK":
        return look_evidence(target, before, after)
    if operation == "DIG":
        return gather_evidence(operation, target, before, after)
    if operation == "EAT":
        origin, result = food_binding(before, target), food_binding(after, target)
        if origin is None or result is None:
            return None
        (initial, a), (final, b) = origin, result
        if initial and final == initial - 1 and a < b:
            return dict(count=[initial, final], hunger=[a, b])
    if operation == "ATTACK" and isinstance(hurt, BoundHurt):
        since, hurt = hurt.generation, hurt.event
        mob = hurt.entity_id if any(e.entity_id == hurt.entity_id for e in visible_attack_mobs(before)) else None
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


async def perform_effect(channel, journal, ref, operation, target, valid, *, stopping=lambda: False,
                         emergency=False, release_witness=lambda pending: None):
    """Single issue. Only independently observed effects close a reservation."""
    epoch = channel.epoch
    try:
        before = await channel.probe(epoch, _id(ref, "before"))
    except asyncio.CancelledError:
        raise CancelledBeforeDispatch
    except TimeoutError as error:
        raise PreflightReadTimeout(_id(ref, "before")) from error
    if not valid(before):
        raise StaleTarget
    dispatch_phase(ref, operation, "RESERVING", observed=before.seq)
    await reserve_before_dispatch(joined_io, journal.prepare_effect, journal.discard_unissued_effect,
                                  ref, operation, target, before)
    dispatch_phase(ref, operation, "RESERVED", observed=before.seq)

    async def unissued(error):
        dispatch_phase(ref, operation, error.stage, reason=str(error)[:200])
        await discard_before_dispatch(joined_io, journal.discard_unissued_effect,
                                      ref, operation, target, before)
        raise error

    if stopping():
        await unissued(StoppedBeforeDispatch())
    child = channel.child
    if not valid(channel.latest):
        await unissued(StaleBeforeDispatch("target changed after reservation"))
    if operation == "BRACE":
        steps = (("brace_item", child.send_brace, {}),)
    elif operation == "SWIM":
        steps = (("swim_escape",child.send_swim,dict(target=target, **({"emergency": True} if emergency else {}))),)
    elif operation == "EAT":
        steps = (
            ("equip_item", child.send_equip_item, dict(item_name=target)),
            ("consume_held", child.send_consume_held, {}),
        )
    elif operation in EQUIPMENT_EFFECTS:
        if equipment_binding(before, operation, target) != equipment_binding(
            channel.latest, operation, target
        ):
            await unissued(StaleBeforeDispatch("equipment binding changed after reservation"))
        effect = equipment_effect(operation, before.snapshot.equipment)
        steps = ((effect, child.send_equipment, dict(effect_name=effect, **({"target": target} if before.snapshot.equipment.generalized else {}))),)
    elif operation in MENU_EFFECTS:
        if menu_binding(before,operation,target) != menu_binding(channel.latest,operation,target):
            await unissued(StaleBeforeDispatch("menu binding changed before dispatch"))
        effect=MENU_EFFECTS[operation]
        steps=((effect,child.send_menu,dict(effect_name=effect,target=target)),)
    elif operation in CREATION_EFFECT:
        if creation_binding(before, operation, target) != creation_binding(
            channel.latest, operation, target
        ):
            await unissued(StaleBeforeDispatch("creation binding changed after reservation"))
        effect = CREATION_EFFECT[operation]
        fields = dict(effect_name=effect)
        if before.snapshot.creation.recipes is not None or before.snapshot.creation.sites is not None:
            fields["target"] = target
        steps = ((effect, child.send_creation, fields),)
    elif operation == "DROP":
        if not same_drop_binding(before, channel.latest, target):
            await unissued(StaleBeforeDispatch("DROP binding changed after reservation"))
        steps = ((DROP_EFFECT, child.send_drop, {"target": target} if target.count(":") == 2 else {}),)
    elif operation == "LOOK":
        if not channel.unforced_since(epoch, before.seq):
            await unissued(StaleBeforeDispatch("LOOK pose corrected before dispatch"))
        if look_binding(before, target) != look_binding(channel.latest, target):
            await unissued(StaleBeforeDispatch("LOOK binding changed after reservation"))
        direction = before.snapshot.look_focus.direction_for(target)
        steps = ((LOOK_EFFECT, child.send_observed_look,
                  {"direction": direction} if direction != "forward" else {}),)
    elif operation in AGRO_EFFECTS:
        if (
            not channel.unforced_since(epoch, before.seq) or not same_agro_site(before, channel.latest)
            or agro_binding(before, operation, target) != agro_binding(channel.latest, operation, target)
        ):
            await unissued(StaleBeforeDispatch("agriculture binding changed after reservation"))
        steps = ((AGRO_EFFECTS[operation], child.send_agro,
                  {"target": target} if before.snapshot.agro.alternatives else {}),)
    elif operation == "DIG":
        match = gather_binding(operation, before, target)
        if match is None or match != gather_binding(operation, channel.latest, target):
            await unissued(StaleBeforeDispatch("missing or changed dig binding"))
        steps = (("dig_block", child.send_dig_block, dict(cell=match[1])),)
    else:
        entity, since = map(int, target.split(":"))
        binding = dict(entity_id=entity, seen_since=since)
        steps = (("attack_entity", child.send_attack_entity, binding),)
    issued = channel.sequence
    acks = []

    async def retire_released(receipts):
        if not released_prefix(operation, before, ref, receipts):
            raise MoveHold("effect authority release not proven")
        try:
            release = await _bounded(channel.probe, epoch, _id(ref, "authority_release"))
        except (TimeoutError, asyncio.CancelledError) as error:
            return await recover_observation_loss(receipts, error)
        if (
            not channel.live or channel.epoch != epoch or channel._waiting is not None
            or channel.actor != before.snapshot.actor
        ):
            raise MoveHold("effect authority release crossed body")
        # No ordinary-admission oracle: if this normal read lacks readiness,
        # only a new explicitly correlated release certificate may retire.
        if (release.snapshot.water_state is None if operation == "SWIM" else
                operation != "LOOK" and not release.snapshot.hand_ready):
            if (before.snapshot.actor != release.snapshot.actor or
                    len(_observed_scopes(before.snapshot) | _observed_scopes(release.snapshot)) > 1):
                raise MoveHold("effect release crossed body scope")
            return await retire_last_fresh(receipts)
        # This is a read-only probe + journal retirement, never a new
        # physical dispatch. A cooperative STOP may finish this proof;
        # loss of the receive owner or actor still fails closed.
        retired, cancelled = await _fenced_io(
            joined_io, journal.retire_released_effect, ref, operation, target, before, tuple(receipts), release,
        )
        if retired is not True:
            raise MoveHold("effect authority release not durable")
        dispatch_phase(ref, operation, "EFFECT_AUTHORITY_RELEASED", seq=release.seq,
                       cancelled=cancelled)
        return Receipt(ref, None, "EFFECT_AUTHORITY_RELEASED")

    async def retire_fresh(effect, ack=None, *, prior=None):
        prefix = tuple(acks if prior is None else prior)
        expected = authority_effects(operation, before)
        if (len(prefix) >= len(expected) or effect != expected[len(prefix)]
                or prefix and (not released_prefix(operation, before, ref, prefix)
                               or any(previous.result != "applied" for previous in prefix))):
            raise MoveHold("effect release prefix not proven")
        if (not channel.live or channel.epoch != epoch or channel._waiting is not None
                or channel.actor != before.snapshot.actor):
            raise MoveHold("effect release probe lacks live owner")
        # This proof can also be requested after a caller's timeout/cancel:
        # bounded receive only, and never replay the sent writer operation.
        release = await _bounded(channel.probe, epoch, _id(ref, f"effect_release:{effect}"))
        if (not channel.live or channel.epoch != epoch or channel._waiting is not None
                or channel.actor != before.snapshot.actor
                or not fresh_release_prefix(operation, before, ref, prefix, effect, release, issued, ack)):
            raise MoveHold("fresh effect authority release not proven")
        retired, cancelled = await _fenced_io(
            joined_io, journal.retire_released_effect, ref, operation, target, before,
            prefix, release, (effect, issued, ack),
        )
        if retired is not True:
            raise MoveHold("effect authority release not durable")
        dispatch_phase(ref, operation, "EFFECT_AUTHORITY_RELEASED", seq=release.seq, cancelled=cancelled)
        return Receipt(ref, None, "EFFECT_AUTHORITY_RELEASED")

    async def retire_last_fresh(receipts):
        # An incomplete observation cannot be used as a success or permission.
        # The final issued writer must have a separately attributable proof.
        if not receipts or receipts[-1].dispatch is not None:
            raise MoveHold("last issued effect release not independently proven")
        last = receipts[-1]
        return await retire_fresh(last.effect, last, prior=receipts[:-1])

    async def recover_observation_loss(receipts, error):
        try:
            return await retire_last_fresh(receipts)
        except (MoveHold, TimeoutError) as recovery_error:
            if isinstance(error, asyncio.CancelledError):
                # No positive proof: preserve the original cancellation and
                # the LiveBody's existing genuinely unconfirmed-owner fence.
                raise error from recovery_error
            raise

    for effect, send, fields in steps:
        if operation == "EAT" and (
            not valid(channel.latest)
            or food_binding(channel.latest, target) != food_binding(before, target)
        ):
            if not acks:
                await unissued(StaleBeforeDispatch("food binding changed before first dispatch"))
            if released_prefix(operation, before, ref, acks):
                return await retire_released(acks)
            raise MoveHold("food binding changed before consumption")
        if stopping():
            if not acks:
                await unissued(StoppedBeforeDispatch())
            if released_prefix(operation, before, ref, acks):
                return await retire_released(acks)
            raise MoveHold("prior effect authority not proven at stop")
        if not acks and (not channel.live or channel.epoch != epoch or channel._waiting is not None):
            await unissued(StaleBeforeDispatch("native owner unavailable before first effect"))
        key = _id(ref, effect)
        # Keep this exact send prefix only as a potential authority-release
        # correlation. If the ordinary operation fails, the owner may later
        # accept a separately witnessed terminal without replaying this send.
        pending = PendingEffectRelease(ref, operation, target, before, tuple(acks), effect, issued, epoch)
        release_witness(pending)
        dispatch_phase(ref, operation, "EFFECT_CALLBACK", effect=effect, action_id=key)
        try:
            ack = await channel.exchange(epoch, key, effect, send, witness=before.request_id, **fields)
        except asyncio.CancelledError as error:
            if channel.live and channel.epoch == epoch:
                cancel = (
                    child.cancel_dig if operation == "DIG" else
                    child.cancel_equipment if operation in EQUIPMENT_EFFECTS else None
                )
                # Only release the accepted request. A late ACK cannot
                # settle its durable row or authorize another physical action.
                with suppress(OSError, RuntimeError, TimeoutError):
                    if cancel is not None:
                        await asyncio.wait_for(cancel(key, witness=before.request_id), timeout=0.5)
                    elif operation in AGRO_EFFECTS:
                        await asyncio.wait_for(
                            child.send_agro(key, witness=before.request_id, cancel=True), timeout=0.5,
                        )
                    elif operation == "DROP":
                        await asyncio.wait_for(
                            child.send_drop(key, witness=before.request_id, cancel=True), timeout=0.5,
                        )
            if channel.live and channel.epoch == epoch and effect in authority_effects(operation, before):
                # Cancellation may join the exact native writer even though
                # its reply no longer belongs to this caller. Recover only
                # positive independent release, never a successful effect.
                try:
                    return await retire_fresh(effect)
                except (MoveHold, TimeoutError) as recovery_error:
                    raise error from recovery_error
            raise
        except TimeoutError:
            # The timed-out call is never re-issued. If the receive owner
            # survives, only independently linked terminal evidence can retire it.
            return await retire_fresh(effect)
        release_witness(replace(pending, ack=ack))
        dispatch_phase(ref, operation, "EFFECT_REPLY", effect=effect, action_id=key, seq=ack.seq,
                       result=ack.result, certainty=ack.dispatch, error=ack.error,
                       authority_released=ack.authority_released)
        if not acks and definitely_not_applied(ack, channel.session, key, effect, issued):
            await unissued(NativeNotApplied("native first effect refused before mutation"))
        if ack.result == "rejected" and ack.seq > (acks[-1].seq if acks else issued):
            # The loop exits here; later steps have not been sent. Preserve
            # any actual earlier mutation as UNKNOWN, never NOT_APPLIED.
            receipts = [*acks, ack]
            if operation == "BRACE" and ack.session_id == channel.session and ack.action_id == key and ack.effect == effect:
                return await retire_fresh(effect, ack)
            if released_prefix(operation, before, ref, receipts):
                return await retire_released(receipts)
            if (ack.session_id == channel.session and ack.action_id == key and ack.effect == effect
                    and ack.dispatch is None and effect in authority_effects(operation, before)):
                return await retire_fresh(effect, ack)
        try:
            _ack(ack, channel.session, key, effect, acks[-1].seq if acks else issued)
        except MoveHold as error:
            raise MoveHold("unmatched effect acknowledgement") from error
        if operation == "SWIM" and ack.authority_released is not True:
            return await retire_fresh(effect, ack)
        acks.append(ack)
    if operation == "BRACE":
        # One bounded input. Only the actor/action-correlated terminal
        # observation can settle it; a server ACK does not prove release.
        ack = acks[-1]
        try:
            after = await _bounded(channel.probe, epoch, _id(ref, "effect_release:brace_item"))
        except (TimeoutError, asyncio.CancelledError) as error:
            return await recover_observation_loss(acks, error)
        if (not channel.live or channel.epoch != epoch or channel._waiting is not None
                or channel.actor != before.snapshot.actor
                or not fresh_release_prefix(operation, before, ref, (), "brace_item", after, issued, ack)):
            raise MoveHold("BRACE release not independently observed")
        if evidence(operation, target, before, after, None, ack.seq) is None:
            retired, cancelled = await _fenced_io(
                joined_io, journal.retire_released_effect, ref, operation, target, before,
                (), after, ("brace_item", issued, ack))
            if retired is not True:
                raise MoveHold("BRACE release retirement not durable")
            dispatch_phase(ref, operation, "EFFECT_AUTHORITY_RELEASED", seq=after.seq,
                           cancelled=cancelled)
            return Receipt(ref, None, "EFFECT_AUTHORITY_RELEASED")
        cancelled = await settle_confirmed(
            joined_io, lambda: journal.confirmed_effect(ref, operation, target, before),
            journal.settle_effect, ref, operation, target, before, tuple(acks), after, 0, None)
        dispatch_phase(ref, operation, "SETTLED", seq=after.seq, cancelled=cancelled)
        return ObservedReceipt(ref, after.seq, "OBSERVED_DEFENSE", operation, target,
                               channel.session, before.seq, ack.seq, None, "SUCCESS")
    for index in range(1 if operation == "LOOK" else 5):
        try:
            if index:
                await asyncio.sleep(0.1)
            after = await channel.probe(epoch, _id(ref, f"after:{index}"))
        except (TimeoutError, asyncio.CancelledError) as error:
            # The result read and authority are different: a missing read
            # cannot settle the effect, but can still permit fresh release.
            return await recover_observation_loss(acks, error)
        if operation == "SWIM" and not channel.unforced_since(epoch,before.seq):
            # The controls are released, but a forced correction cannot be
            # attributed to our movement; retire as UNKNOWN, never success.
            return await retire_released(acks)
        if (operation == "LOOK" or operation in AGRO_EFFECTS) and not channel.unforced_since(epoch, before.seq):
            if released_prefix(operation, before, ref, acks):
                return await retire_released(acks)
            kind = "LOOK" if operation == "LOOK" else "agriculture"
            raise MoveHold(f"{kind} pose corrected before observation settled")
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
            cancelled = await settle_confirmed(
                joined_io,
                lambda: journal.confirmed_effect(ref, operation, target, before),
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
            dispatch_phase(ref, operation, "SETTLED", seq=after.seq, cancelled=cancelled)
            return ObservedReceipt(
                ref,
                after.seq,
                {
                    "SWIM": "OBSERVED_BREATHABLE_ESCAPE",
                    "EAT": "OBSERVED_CONSUMPTION", "ATTACK": "OBSERVED_HIT",
                    "DIG": "OBSERVED_BLOCK_REMOVAL", "DROP": DROP_REASON, "LOOK": LOOK_REASON,
                    **CREATE_REASONS, **EQUIPMENT_REASONS, **AGRO_REASONS, **MENU_REASONS,
                }[operation],
                operation,
                target,
                channel.session,
                before.seq,
                acks[-1].seq,
                None,
                "SUCCESS",
            )
    if released_prefix(operation, before, ref, acks):
        return await retire_released(acks)
    if acks and acks[-1].effect in authority_effects(operation, before):
        try:
            return await retire_last_fresh(acks)
        except MoveHold as error:
            raise MoveHold(f"ACK without independently observed effect; {error}") from error
    raise MoveHold("ACK without independently observed effect")


async def observe_pickup(channel, ref, target, valid):
    """Vanilla collision only; this scoped observation sends no game effect."""
    epoch = channel.epoch
    before = await channel.probe(epoch, _id(ref, "before"))
    if not valid(before):
        raise StaleTarget
    for index in range(5):
        await asyncio.sleep(0.15)
        after = await channel.probe(epoch, _id(ref, f"after:{index}"))
        if gather_evidence("ACQUIRE", target, before, after) is not None:
            return ObservedReceipt(
                ref, after.seq, "OBSERVED_PICKUP", "ACQUIRE", target, channel.session,
                before.seq, None, None, "SUCCESS",
            )
    return Receipt(ref, None, "PICKUP_UNCONFIRMED")
