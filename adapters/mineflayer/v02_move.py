"""B2 bounded MOVE transaction for exclusive DEV or a single-reader Runtime binding."""

import asyncio
import json
import math
import os
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from time import monotonic_ns
from typing import Protocol

from adapters.mineflayer.process_session import (
    MineflayerProcessSession,
    NativeDisconnectReceipt,
    NativeShutdownReceipt,
)
from adapters.mineflayer.python_protocol import (
    MineflayerAttackCue,
    MineflayerEffectResult,
    MineflayerEntityHurt,
    MineflayerObservation,
    MineflayerSelfDamage,
)
from relay_v02 import dev_trace as trace
from relay_v02.persistence import joined_io
from relay_v02.plugins import Ref
from relay_v02.storage import sync_dir
from relay_v02.walk import ROUTE_START_REFUSALS, valid_route_key

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,103}")
_CONTROLS = frozenset({"forward", "back", "left", "right"})
_PULSE_MS = 200
_SETTLE_TICKS = 8
_SETTLE_NS = 400_000_000
_DRIFT_METRES = 0.06
_RPC_S = 1.5
# update_time can advance in 20-tick jumps. Keep the historical 60-probe DEV cap;
# never interpolate ticks or use the host clock as a substitute for either window.
_MAX_PROBES = 60
_SETTLING_NS = 3_500_000_000
# L22 observed ~0.24 blocks of coast. Bound this DEV pulse's transition separately
# from quiet drift; these are guardrails, not a general Minecraft stopping model.
_COAST_NS = 500_000_000
_MAX_COAST_METRES = 0.40


class MoveHold(RuntimeError):
    """This journal/operation cannot safely admit another MOVE."""


class PoseUnsettled(MoveHold):
    """Position did not settle; this does not itself dispute control release."""


class NotDispatched(RuntimeError):
    """Positive local proof the physical callback was never attempted."""
    stage = "NOT_DISPATCHED"


class PreflightReadTimeout(NotDispatched):
    """A read-only preflight timed out before reservation or physical dispatch."""
    stage = "PRE_START_READ_TIMEOUT"

    def __init__(self, key):
        super().__init__("read-only observation timed out before reservation")
        self.key = key


class StoppedBeforeDispatch(NotDispatched):
    """The local stop fence refused the operation before any START/send."""


class StaleBeforeDispatch(NotDispatched):
    """A current, definite prerequisite loss before invoking the send callback."""


class NativeNotApplied(StaleBeforeDispatch):
    """A correlated Native response positively proves no mutation was attempted."""
    stage = "NOT_APPLIED"

    def __init__(self, message, *, route_reason=None, route_key=None):
        super().__init__(message)
        self.route_reason = route_reason if route_reason in ROUTE_START_REFUSALS else None
        self.route_key = route_key if valid_route_key(route_key) else None


class CancelledBeforeDispatch(asyncio.CancelledError):
    """Cancellation with the exact unissued reservation durably removed."""


async def _fenced_io(io, fn, *args, **kwargs):
    """Wait for the actual durable writer even across repeated cancellation."""
    task = asyncio.create_task(io(fn, *args, **kwargs))
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    # A cancelled/failed writer does not establish commit or absence.
    if task.cancelled():
        raise MoveHold("physical journal writer completion unknown")
    return task.result(), cancelled


async def discard_before_dispatch(io, discard, *args, **kwargs):
    _, cancelled = await _fenced_io(io, discard, *args, **kwargs)
    if cancelled:
        raise CancelledBeforeDispatch


async def reserve_before_dispatch(io, reserve, discard, *args, **kwargs):
    _, cancelled = await _fenced_io(io, reserve, *args, **kwargs)
    if cancelled:
        # No callback can be reached by this coroutine until the joined
        # writer has positively returned and the exact row is removed.
        await discard_before_dispatch(io, discard, *args, **kwargs)
        raise CancelledBeforeDispatch


async def settle_confirmed(io, confirm, settle, *args, **kwargs):
    """Commit already observed effects even if the caller is now cancelled.

    Only callers with a complete matching observation use this boundary.
    A failed write or missing readback is still unresolved, never a success.
    """
    _, cancelled = await _fenced_io(io, settle, *args, **kwargs)
    if cancelled:
        ready, _ = await _fenced_io(io, confirm)
        if ready is not True:
            raise MoveHold("confirmed settlement could not be read back")
    return cancelled


def definitely_not_applied(receipt, native, request, effect, sequence):
    return (
        isinstance(receipt, MineflayerEffectResult)
        and receipt.session_id == native and receipt.action_id == request
        and receipt.effect == effect and receipt.seq > sequence
        and receipt.result == "rejected" and receipt.dispatch == "NOT_APPLIED"
    )


def uncertain_rejected_start(receipt, native, request, sequence):
    """Exact START rejection; effect/authority may still be unconfirmed."""
    return (
        isinstance(receipt, MineflayerEffectResult)
        and receipt.session_id == native and receipt.action_id == request
        and receipt.effect == "set_control" and receipt.seq > sequence
        and receipt.result == "rejected" and receipt.dispatch is None
    )


def dispatch_phase(ref, operation, phase, **detail):
    trace.emit("world.dispatch_phase", ref=ref, operation=operation, phase=phase, **detail)


class MoveTransport(Protocol):
    """Single native owner; pulse release must be bounded within the child itself."""

    async def probe(self, request_id: str) -> MineflayerObservation: ...
    async def pulse(
        self, action_id: str, control: str, milliseconds: int
    ) -> MineflayerEffectResult: ...
    async def stop(self, action_id: str) -> MineflayerEffectResult: ...


class ExclusiveMineflayerMoveTransport:
    """Requires dedicated child ownership; never share its reader with Runtime."""

    def __init__(self, child: MineflayerProcessSession):
        self.child = child
        self.native_session = child.started.session_id
        self._io = asyncio.Lock()

    async def _exchange(self, send, request, *args, expected, late_start=None, **kwargs):
        async with self._io:
            await send(request, *args, **kwargs)
            for _ in range(128):
                item = await self.child.receive()
                if item.session_id != self.native_session:
                    raise MoveHold("native MOVE attachment changed")
                if isinstance(item, (MineflayerEntityHurt, MineflayerSelfDamage, MineflayerAttackCue)):
                    continue
                if isinstance(item, MineflayerObservation):
                    if item.kind in ("death", "respawn", "spawn"):
                        raise MoveHold("native MOVE body changed")
                    if item.kind != "probe":
                        continue
                    if expected == "probe" and item.request_id == request:
                        return item
                elif isinstance(item, MineflayerEffectResult):
                    if item.effect == expected and item.action_id == request:
                        return item
                    if item.effect == "set_control" and item.action_id == late_start:
                        late_start = None
                        continue
                raise MoveHold("unexpected native MOVE response")
        raise MoveHold("native MOVE response horizon exceeded")

    async def probe(self, request_id):
        return await self._exchange(self.child.send_observe, request_id, expected="probe")

    async def pulse(self, action_id, control, milliseconds):
        return await self._exchange(
            self.child.send_set_control,
            action_id,
            control=control,
            state=True,
            pulse_ms=milliseconds,
            expected="set_control",
        )

    async def stop(self, action_id):
        return await self._exchange(
            self.child.send_clear_controls,
            action_id,
            expected="clear_controls",
            late_start=action_id[:-5] + ":start" if action_id.endswith(":stop") else None,
        )


@dataclass(frozen=True)
class MoveEvidence:
    before: MineflayerObservation
    start: MineflayerEffectResult
    stop: MineflayerEffectResult
    after: tuple[MineflayerObservation, ...]
    observed_ns: tuple[int, ...]
    stop_ack_ns: int
    cancelled_after_settlement: bool = field(default=False, compare=False)
    released_without_pose: bool = field(default=False, compare=False)

    @property
    def displacement(self):
        return math.dist(_position(self.before), _position(self.after[-1]))


class MoveJournal:
    """One private per-Self ledger; explicit creation, never recreate on open."""

    def __init__(self, path: Path, self_id: str):
        self.path, self.self_id = path, self_id

    @classmethod
    def create(cls, path: Path, self_id: str):
        # Exclusive creation is a separate provisioning step, not a recovery fallback.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
        journal = cls(path, self_id)
        with journal._db(check_identity=False) as db, db:
            db.execute("CREATE TABLE identity (self_id TEXT NOT NULL)")
            db.execute("INSERT INTO identity VALUES (?)", (self_id,))
            db.execute("""CREATE TABLE moves (
                request_id TEXT PRIMARY KEY, runtime_session TEXT NOT NULL,
                native_session TEXT NOT NULL, run_id TEXT NOT NULL, direction TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('PREPARED_UNRESOLVED', 'NATIVE_MOVE_SETTLED')),
                evidence TEXT)""")
            db.execute("""CREATE UNIQUE INDEX one_unresolved ON moves(state)
                          WHERE state='PREPARED_UNRESOLVED'""")
        sync_dir(path.parent)
        return journal

    @contextmanager
    def _db(self, *, check_identity=True) -> Iterator[sqlite3.Connection]:
        if self.path.is_symlink():
            raise MoveHold("MOVE journal must not be a symlink")
        with closing(
            sqlite3.connect(self.path.absolute().as_uri() + "?mode=rw", uri=True, timeout=0.5)
        ) as db:
            db.execute("PRAGMA synchronous=FULL")
            if check_identity and db.execute("SELECT self_id FROM identity").fetchall() != [
                (self.self_id,)
            ]:
                raise MoveHold("foreign MOVE journal")
            yield db

    @staticmethod
    def _operation_tables(db):
        names = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return ("moves", "effects") if "effects" in names else ("moves",)

    def _archive(self, db, table, row, reason, proof):
        # Additive migration: old journals need no table rewrite, and old
        # outcomes keep their historical CHECK and evidence semantics.
        db.execute("""CREATE TABLE IF NOT EXISTS retired_operations (
            request_id TEXT PRIMARY KEY, table_name TEXT NOT NULL
            CHECK(table_name IN ('moves','effects')), original_json TEXT NOT NULL,
            outcome TEXT NOT NULL CHECK(outcome='UNKNOWN'), reason TEXT NOT NULL,
            proof_json TEXT NOT NULL)""")
        for name in self._operation_tables(db):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS guard_retired_{name}
                        BEFORE INSERT ON {name}
                        WHEN EXISTS(SELECT 1 FROM retired_operations WHERE request_id=NEW.request_id)
                        BEGIN SELECT RAISE(ABORT,'retired request'); END""")
        encoded = json.dumps(tuple(row), allow_nan=False)
        receipt = json.dumps(proof, allow_nan=False)
        expected = (row[0], table, encoded, "UNKNOWN", reason, receipt)
        db.execute("INSERT INTO retired_operations VALUES (?,?,?,?,?,?)", expected)
        if db.execute(f"DELETE FROM {table} WHERE request_id=? AND state='PREPARED_UNRESOLVED'",
                      (row[0],)).rowcount != 1:
            raise MoveHold("retirement did not own unresolved row")
        return expected

    def _retired_readback(self, expected):
        with self._db() as db:
            row = db.execute("SELECT * FROM retired_operations WHERE request_id=?", (expected[0],)).fetchone()
            return row == expected and all(
                db.execute(f"SELECT 1 FROM {t} WHERE request_id=?", (expected[0],)).fetchone() is None
                for t in self._operation_tables(db)
            )

    def retire_move_after_stop(self, ref, native_session, control, before, start, stop, release_probe):
        from .python_protocol import MineflayerControlRelease

        if ref.self_id != self.self_id or control not in _CONTROLS:
            raise MoveHold("foreign control retirement")
        _probe(before, native_session, _id(ref, "before"), -1)
        rejected = uncertain_rejected_start(start, native_session, _id(ref, "start"), before.seq)
        if not rejected:
            _ack(start, native_session, _id(ref, "start"), "set_control", before.seq)
        _ack(stop, native_session, _id(ref, "stop"), "clear_controls", start.seq)
        request = release_probe.request_id if isinstance(release_probe, MineflayerObservation) else None
        prefix = _id(ref, "after") + ":"
        if not isinstance(request, str) or not request.startswith(prefix) or not request[len(prefix):].isdigit():
            raise MoveHold("unmatched control release probe")
        _probe(release_probe, native_session, request, stop.seq)
        release = release_probe.snapshot.control_release
        actor = before.snapshot.actor
        if (
            actor is None or release_probe.snapshot.actor != actor
            or type(release) is not MineflayerControlRelease
            or release.actor != actor or release.action_id != _id(ref, "stop")
        ):
            raise MoveHold("control release not independently proven")
        binding = _binding(ref, native_session, control, before)
        if binding is None:
            raise MoveHold("missing original MOVE binding")
        with self._db() as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT * FROM moves WHERE request_id=? AND runtime_session=?
                AND native_session=? AND run_id=? AND direction=?
                AND state='PREPARED_UNRESOLVED' AND evidence IS ?""",
                (ref.request_id, ref.session_id, native_session, ref.run_id, control, binding)).fetchone()
            if row is None:
                raise MoveHold("control release does not match old reservation")
            proof = dict(before=before.seq, start=start.seq, stop=stop.seq, probe=release_probe.seq,
                         probe_id=request, release=asdict(release))
            if rejected:
                proof["start_result"] = "rejected"
            expected = self._archive(db, "moves", row, "CONTROL_RELEASED", proof)
        if not self._retired_readback(expected) or not self.ready():
            raise MoveHold("unknown MOVE retirement not confirmed")
        return True

    def _owned_unresolved(self, db, runtime_session, native_session, old_actor, terminal_seq, expected_ref):
        """The only row eligible for retirement by the exact ended writer."""
        rows = [(table, row) for table in self._operation_tables(db)
                for row in db.execute(f"SELECT * FROM {table} WHERE state='PREPARED_UNRESOLVED'")]
        if not rows:
            return None
        if len(rows) != 1:
            raise MoveHold("ambiguous unresolved physical operation")
        table, row = rows[0]
        if row[1:3] != (runtime_session, native_session):
            raise MoveHold("unresolved operation belongs to another session")
        if expected_ref is not None and (
            type(expected_ref) is not Ref or expected_ref.self_id != self.self_id
            or expected_ref.session_id != runtime_session or expected_ref.run_id != row[3]
            or row[0] not in ((expected_ref.request_id, expected_ref.request_id + ":part:0")
                               if table == "moves" else (expected_ref.request_id,))
        ):
            raise MoveHold("retirement does not own expected run")
        if table == "moves":
            binding = json.loads(row[6]) if row[6] is not None else None
            if type(binding) is not dict or binding.get("actor") != asdict(old_actor):
                raise MoveHold("old MOVE actor not bound")
            before_seq = binding.get("seq")
        else:
            # Effects already pin before_seq to the native stream. The
            # verified old actor's epoch wholly contains this sequence.
            before_seq = row[6]
        if type(before_seq) is not int or not old_actor.spawn_seq < before_seq < terminal_seq:
            raise MoveHold("reservation not from retired body")
        return table, row, before_seq

    def retire_body(self, runtime_session, native_session, old_actor, death_seq, fresh_spawn, *, expected_ref=None):
        from .python_protocol import MineflayerActor, MineflayerRetiredBody

        if (
            type(old_actor) is not MineflayerActor or type(death_seq) is not int
            or not isinstance(fresh_spawn, MineflayerObservation)
            or fresh_spawn.kind != "spawn" or fresh_spawn.session_id != native_session
            or fresh_spawn.snapshot.health <= 0
            or fresh_spawn.snapshot.actor != MineflayerActor(old_actor.entity_id, fresh_spawn.seq)
            or not old_actor.spawn_seq < death_seq < fresh_spawn.seq
        ):
            raise MoveHold("unverified replacement body")
        receipt = fresh_spawn.snapshot.retired_body
        if type(receipt) is not MineflayerRetiredBody or (
            receipt.entity_id, receipt.spawn_seq, receipt.death_seq
        ) != (old_actor.entity_id, old_actor.spawn_seq, death_seq):
            raise MoveHold("missing old-body retirement receipt")
        with self._db() as db, db:
            db.execute("BEGIN IMMEDIATE")
            owned = self._owned_unresolved(db, runtime_session, native_session, old_actor, death_seq, expected_ref)
            if owned is None:
                return False
            table, row, before_seq = owned
            expected = self._archive(db, table, row, "BODY_RETIRED", dict(
                retired_body=asdict(receipt), replacement=asdict(fresh_spawn.snapshot.actor),
                before_seq=before_seq, spawn_sequence=fresh_spawn.seq,
            ))
        if not self._retired_readback(expected) or not self.ready():
            raise MoveHold("unknown body retirement not confirmed")
        return True

    def retire_native_shutdown(self, ref, native_session, old_actor, receipt):
        """A clean, joined terminal owns the exact unresolved old request.

        Never infer an outcome from a shutdown, and never clear a foreign
        or unbound reservation. This method is not an offline log importer.
        """
        if type(receipt) is not NativeShutdownReceipt:
            raise MoveHold("unmatched native shutdown authority")
        return self._retire_native_owner(ref, native_session, old_actor, receipt, receipt.ack_seq, "shutdown")

    def retire_native_disconnect(self, ref, native_session, old_actor, receipt):
        """Retire a disconnected, fully reaped Native session as UNKNOWN."""
        if type(receipt) is not NativeDisconnectReceipt:
            raise MoveHold("unmatched native disconnect authority")
        return self._retire_native_owner(ref, native_session, old_actor, receipt,
                                         receipt.connection_end_seq, "disconnect")

    def _retire_native_owner(self, ref, native_session, old_actor, receipt, terminal_seq, source):
        from .python_protocol import MineflayerActor

        if (type(ref) is not Ref or ref.self_id != self.self_id
                or type(old_actor) is not MineflayerActor or receipt.session_id != native_session):
            raise MoveHold("unmatched native owner authority")
        reason = "NATIVE_SESSION_RETIRED" if source == "shutdown" else "NATIVE_DISCONNECTED_RETIRED"
        with self._db() as db, db:
            db.execute("BEGIN IMMEDIATE")
            owned = self._owned_unresolved(db, ref.session_id, native_session, old_actor, terminal_seq, ref)
            if owned is None:
                return False
            table, row, before_seq = owned
            expected = self._archive(db, table, row, reason, dict(
                actor=asdict(old_actor), before_seq=before_seq, **{source: asdict(receipt)},
            ))
        if not self._retired_readback(expected) or not self.ready():
            raise MoveHold("native session retirement not durable")
        return True

    def ready(self):
        with self._db() as db:
            archive = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='retired_operations'").fetchone()
            if archive and any(db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name=?", ("guard_retired_" + table,)
            ).fetchone() is None for table in self._operation_tables(db)):
                return False
            return db.execute(
                "SELECT 1 FROM moves WHERE state != 'NATIVE_MOVE_SETTLED' OR evidence IS NULL LIMIT 1"
            ).fetchone() is None

    def reserve(self, ref: Ref, native_session: str, control: str, *, step=None):
        if ref.self_id != self.self_id:
            raise MoveHold("foreign MOVE operation")
        with self._db() as db, db:
            try:
                db.execute(
                    "INSERT INTO moves VALUES (?,?,?,?,?,'PREPARED_UNRESOLVED',?)",
                    (ref.request_id, ref.session_id, native_session, ref.run_id, control,
                     _binding(ref, native_session, control, step)),
                )
            except sqlite3.IntegrityError as exc:
                raise MoveHold("unresolved or repeated MOVE") from exc

    def discard_unissued(self, ref: Ref, native_session: str, control: str, *, step=None):
        """Release only the exact speculative reservation that never reached send.

        No native motion or settlement is claimed. The caller must establish
        the pre-dispatch stop refusal; an attempted or uncertain send is HOLD.
        """
        with self._db() as db, db:
            if ref.self_id != self.self_id or db.execute(
                """DELETE FROM moves WHERE request_id=? AND runtime_session=? AND native_session=?
                   AND run_id=? AND direction=? AND state='PREPARED_UNRESOLVED'
                   AND evidence IS ?""",
                (ref.request_id, ref.session_id, native_session, ref.run_id, control,
                 _binding(ref, native_session, control, step)),
            ).rowcount != 1:
                raise MoveHold("unissued MOVE did not match the reserved operation")
        with self._db() as db:
            if db.execute("SELECT 1 FROM moves WHERE request_id=?", (ref.request_id,)).fetchone():
                raise MoveHold("unissued MOVE disposal could not be read back")
        if not self.ready():
            raise MoveHold("another unresolved physical reservation remains")

    def confirmed_move(self, ref, native_session, control):
        with self._db() as db:
            row = db.execute(
                """SELECT state,evidence FROM moves WHERE request_id=? AND runtime_session=?
                   AND native_session=? AND run_id=? AND direction=?""",
                (ref.request_id, ref.session_id, native_session, ref.run_id, control),
            ).fetchone()
        return ref.self_id == self.self_id and row is not None and row[0] == "NATIVE_MOVE_SETTLED" and (
            row[1] is not None and self.ready()
        )

    def settle(self, ref: Ref, native_session: str, control: str, proof: MoveEvidence):
        direct = proof.before.snapshot.reflex_input is not None
        if direct:
            _validate_direct_release(ref, native_session, proof, control)
            windows = None
        else:
            windows = _validate_evidence(ref, native_session, proof, control)
        step = proof.before if direct or proof.before.snapshot.footing is not None else None
        evidence = json.dumps(
            {
                "before": _record(proof.before, require_clock=not direct),
                "start": proof.start.seq,
                "stop": proof.stop.seq,
                "after": [_record(item, require_clock=not direct) for item in proof.after],
                "observed_monotonic_ns": proof.observed_ns,
                "stop_ack_ns": proof.stop_ack_ns,
            } | ({"reflex_input_released": True,
                  "control_release": asdict(proof.after[0].snapshot.control_release)} if direct else {
                "quiet_start_seq": windows.anchor_seq, "quiet_mid_seq": windows.mid_seq,
            }),
            allow_nan=False,
        )
        with self._db() as db, db:
            changed = db.execute(
                """UPDATE moves SET state='NATIVE_MOVE_SETTLED', evidence=?
                   WHERE request_id=? AND runtime_session=? AND native_session=?
                   AND run_id=? AND direction=? AND state='PREPARED_UNRESOLVED'
                   AND evidence IS ?""",
                (evidence, ref.request_id, ref.session_id, native_session, ref.run_id, control,
                 _binding(ref, native_session, control, step)),
            ).rowcount
            if changed != 1 or ref.self_id != self.self_id:
                raise MoveHold("MOVE proof did not match the reserved operation")


def _position(observation):
    p = observation.snapshot.position
    return p.x, p.y, p.z


def _tick(observation):
    clock = observation.snapshot.time
    if clock is None:
        raise MoveHold("World clock unavailable")
    return clock.day * 24000 + clock.time_of_day


def _binding(ref, native, control, step):
    if step is None:
        return None
    _probe(step, native, _id(ref, "before"), -1)
    direct = step.snapshot.reflex_input
    if direct is not None:
        if (step.snapshot.actor is None or direct.source_seq != step.seq
                or not direct.valid(step.seq) or direct.control != control or step.snapshot.footing is not None):
            raise MoveHold("unbound reflex input")
        return json.dumps(_record(step, require_clock=False), allow_nan=False)
    site = step.snapshot.footing
    if site is None or (control != site.control and not (site.walk and any(
        d.control == control for d in site.walk.frontiers))) or site.issued or site.source_seq > step.seq:
        raise MoveHold("unbound adjacent MOVE")
    # A correlated :before probe itself may have established a fresh short
    # observed walking grant. This never admits a new route, an independent
    # frontier direction, or a legacy source from the same sequence.
    if site.source_seq == step.seq and (
            site.walk is None or site.walk.route_only or control != site.walk.control):
        raise MoveHold("unbound adjacent MOVE")
    return json.dumps(_record(step), allow_nan=False)


def _record(observation, *, require_clock=True):
    data = {
        "id": observation.request_id,
        "seq": observation.seq,
        "tick": _tick(observation) if require_clock or observation.snapshot.time is not None else None,
        "position": _position(observation),
    }
    if observation.snapshot.footing is not None:
        data["footing"] = {
            key: value for key, value in asdict(observation.snapshot.footing).items()
            if value is not None
        }
        walk = data["footing"].get("walk")
        if walk is not None:
            if not walk.get("route_only"):
                walk.pop("route_only", None)  # Preserve the earlier WAL representation.
            checked = walk.pop("frontiers_checked", False)
            if not walk.get("frontiers") and not checked:
                walk.pop("frontiers", None)
            else:
                walk["frontiers"] = [{"control": d["control"], "dx": d["direction_xz"][0],
                                       "dz": d["direction_xz"][1]} for d in walk["frontiers"]]
            if not walk.get("approaches"):
                walk.pop("approaches", None)
            if not walk.get("fixed_destinations"):
                walk.pop("fixed_destinations", None)
            else:
                for fixed in walk["fixed_destinations"]:
                    fixed.pop("subject", None)
                    if fixed.get("drop_height") is None:
                        fixed.pop("drop_height", None)
                    if fixed.get("route_key") is None:
                        fixed.pop("route_key", None)
                    fixed.pop("tracked_identity", None)
            dest = walk.get("destination")
            if dest is None:
                walk.pop("destination", None)
            else:
                if dest.get("subject") is None:
                    dest.pop("subject", None)  # Keep the previous WAL representation.
                if dest.get("drop_height") is None:
                    dest.pop("drop_height", None)
                if dest.get("route_key") is None:
                    dest.pop("route_key", None)
                dest.pop("tracked_identity", None)
            for approach in walk.get("approaches", ()):
                if approach.get("drop_height") is None:
                    approach.pop("drop_height", None)
                if approach.get("route_key") is None:
                    approach.pop("route_key", None)
                approach.pop("tracked_identity", None)  # Derived from the wire list, not a wire field.
        data["actor"] = asdict(observation.snapshot.actor)
    if observation.snapshot.reflex_input is not None:
        data["reflex_input"] = asdict(observation.snapshot.reflex_input)
        data["actor"] = asdict(observation.snapshot.actor)
    return data


def _probe(observation, native, request, sequence):
    if (
        not isinstance(observation, MineflayerObservation)
        or observation.kind != "probe"
        or observation.session_id != native
        or observation.request_id != request
        or observation.seq <= sequence
        or observation.snapshot.health <= 0
    ):
        raise MoveHold("unmatched MOVE observation")


def _ack(receipt, native, request, effect, sequence):
    if (
        not isinstance(receipt, MineflayerEffectResult)
        or receipt.session_id != native
        or receipt.action_id != request
        or receipt.effect != effect
        or receipt.result != "applied"
        or receipt.seq <= sequence
    ):
        raise MoveHold("unmatched MOVE acknowledgement")


def _id(ref, suffix):
    return f"{ref.request_id}:{suffix}"


class _Settling:
    """Replay the same bounded probe stream before committing as during collection."""

    def __init__(self, before, stop_ack_ns):
        if type(stop_ack_ns) is not int or stop_ack_ns < 0:
            raise MoveHold("invalid MOVE stop time")
        self.stop_ns = stop_ack_ns
        self.last_ns = stop_ack_ns
        self.tick = _tick(before)
        self.position = None
        self.coast = self.late = 0.0
        self.anchor_seq = self.mid_seq = None
        self.anchor = self.mid = None

    def add(self, probe, now_ns):
        if type(now_ns) is not int or now_ns <= self.last_ns:
            raise MoveHold("invalid monotonic MOVE witness")
        elapsed = now_ns - self.stop_ns
        tick = _tick(probe)
        if tick < self.tick:
            raise MoveHold(
                f"MOVE settling clock regressed at seq {probe.seq}: {self.tick} → {tick}"
            )
        position = _position(probe)
        if not all(map(math.isfinite, position)):
            raise MoveHold("invalid MOVE position")
        if elapsed > _SETTLING_NS:
            raise PoseUnsettled("MOVE settling deadline exceeded")
        delta = math.dist(self.position, position) if self.position is not None else 0.0
        self.tick, self.position, self.last_ns = tick, position, now_ns
        if elapsed <= _COAST_NS:
            self.coast += delta
            if self.coast > _MAX_COAST_METRES:
                raise PoseUnsettled(f"MOVE coast exceeded at seq {probe.seq}: {self.coast:.6g} blocks")
        else:
            self.late += delta
            if self.late > _DRIFT_METRES:
                raise PoseUnsettled(f"MOVE settling drift at seq {probe.seq}: {self.late:.6g} blocks")
        # No movement, even sub-threshold creep, earns quiet time. Any change
        # starts both windows over, without replenishing either global budget.
        if self.anchor is None or delta:
            self.anchor, self.anchor_seq = (tick, now_ns), probe.seq
            self.mid = self.mid_seq = None
        elif self.mid is None:
            if _window(*self.anchor, tick, now_ns):
                self.mid, self.mid_seq = (tick, now_ns), probe.seq
        elif _window(*self.mid, tick, now_ns):
            return True
        return False


def _issued_footings(site, control):
    if site.walk is None:
        return (replace(site, issued=True),)
    base = replace(site, issued=True, walk=replace(site.walk, frontiers=(), frontiers_checked=False))
    allowed = [base] if control == site.control else []
    for direction in site.walk.frontiers:
        if direction.control == control:
            dx, dz = direction.direction_xz
            allowed.append(replace(base, dx=dx, dz=dz, walk=replace(
                base.walk, control=control, observed=None, destination=None,
                route_only=False, approaches=(),
            )))
    return tuple(allowed)


def _validate_direct_release(ref, native, evidence, control):
    """An applied bounded input and independent release; no quiet pose or arrival."""
    _binding(ref, native, control, evidence.before)
    _ack(evidence.start, native, _id(ref, "start"), "set_control", evidence.before.seq)
    _ack(evidence.stop, native, _id(ref, "stop"), "clear_controls", evidence.start.seq)
    if (len(evidence.after) != 1 or len(evidence.observed_ns) != 1
            or type(evidence.stop_ack_ns) is not int or type(evidence.observed_ns[0]) is not int
            or not 0 <= evidence.stop_ack_ns < evidence.observed_ns[0]):
        raise MoveHold("invalid reflex input release observation")
    probe = evidence.after[0]
    _probe(probe, native, _id(ref, "after:0"), evidence.stop.seq)
    release = probe.snapshot.control_release
    actor = evidence.before.snapshot.actor
    if (actor is None or probe.snapshot.actor != actor or release is None
            or release.actor != actor or release.action_id != _id(ref, "stop")):
        raise MoveHold("reflex input release not independently proven")


def _validate_evidence(ref, native, evidence, control=None):
    _probe(evidence.before, native, _id(ref, "before"), -1)
    _ack(evidence.start, native, _id(ref, "start"), "set_control", evidence.before.seq)
    _ack(evidence.stop, native, _id(ref, "stop"), "clear_controls", evidence.start.seq)
    times = evidence.observed_ns
    if not 3 <= len(evidence.after) <= _MAX_PROBES or len(times) != len(evidence.after):
        raise MoveHold("missing MOVE settling evidence")
    windows = _Settling(evidence.before, evidence.stop_ack_ns)
    sequence = evidence.stop.seq
    for index, probe in enumerate(evidence.after):
        _probe(probe, native, _id(ref, f"after:{index}"), sequence)
        start = evidence.before.snapshot
        if start.footing is not None and (
            probe.snapshot.actor != start.actor
            or probe.snapshot.footing not in (None, *_issued_footings(start.footing, control or start.footing.control))
        ):
            raise MoveHold("adjacent target or actor changed")
        if windows.add(probe, times[index]):
            if index != len(times) - 1:
                raise MoveHold("extra MOVE probes after settlement")
            return windows
        sequence = probe.seq
    raise MoveHold("MOVE settling observation windows incomplete")


def _window(old_tick, old_ns, new_tick, new_ns):
    return new_tick - old_tick >= _SETTLE_TICKS and new_ns - old_ns >= _SETTLE_NS


async def _bounded(call, *args):
    async with asyncio.timeout(_RPC_S):
        return await call(*args)


async def issue_move_dev(
    transport: MoveTransport,
    journal: MoveJournal,
    ref: Ref,
    *,
    runtime_session: str,
    native_session: str,
    control: str,
    release_ms: int = _PULSE_MS,
    wait_for_release=None,
    interrupt: asyncio.Event | None = None,
) -> MoveEvidence:
    if (
        ref.self_id != journal.self_id
        or ref.session_id != runtime_session
        or not isinstance(ref.request_id, str)
        or not _ID.fullmatch(ref.request_id)
        or control not in _CONTROLS
        or type(release_ms) is not int
        or release_ms not in (100, 150, _PULSE_MS)
        or not native_session
    ):
        raise MoveHold("MOVE request is outside the current attachment")
    try:
        before = await _bounded(transport.probe, _id(ref, "before"))
    except asyncio.CancelledError:
        raise CancelledBeforeDispatch
    except TimeoutError as error:
        # The runtime has a sole, independently correlated observation reader.
        # The direct DEV reader cannot safely consume a timed-out reply later.
        if getattr(transport, "correlated_preflight_reads", False) is not True:
            raise
        raise PreflightReadTimeout(_id(ref, "before")) from error
    _probe(before, native_session, _id(ref, "before"), -1)
    direct = before.snapshot.reflex_input is not None
    if not direct:
        _tick(before)
    scope = {"step": before} if direct or before.snapshot.footing is not None else {}
    dispatch_phase(ref, "MOVE", "RESERVING", observed=before.seq)
    await reserve_before_dispatch(joined_io, journal.reserve, journal.discard_unissued,
                                  ref, native_session, control, **scope)
    dispatch_phase(ref, "MOVE", "RESERVED", observed=before.seq)
    # Attempt STOP once even if START was dispatched but its ACK was lost.
    # An exception/cancellation leaves the durable reservation unresolved.
    unissued = False
    watch_error = None
    interrupted_wait = False
    try:
        try:
            started = await _bounded(transport.pulse, _id(ref, "start"), control, _PULSE_MS)
            dispatch_phase(ref, "MOVE", "START_REPLY", action_id=_id(ref, "start"),
                           seq=started.seq, result=started.result,
                           certainty=started.dispatch, native_reason=(started.error if started.error and
                               re.fullmatch(r"move_start_[A-Z_]{1,64}", started.error) else
                               "UNKNOWN" if started.result == "rejected" else None),
                           before_seq=before.seq)
            # A rejection without the typed positive proof is still uncertain.
            if definitely_not_applied(started, native_session, _id(ref, "start"), "set_control", before.seq):
                # Only a validated same-request NOT_APPLIED reply may carry
                # the reason; keep exact before-probe proof, not a later frame.
                reason = started.error.removeprefix("move_start_") if (
                    isinstance(started.error, str) and started.error.startswith("move_start_")) else None
                walk = before.snapshot.footing.walk if before.snapshot.footing is not None else None
                destination = getattr(transport, "destination", None)
                binding = next((d for d in (*walk.approaches, walk.destination) if d is not None
                                and d.target == destination), None) if walk is not None else None
                raise NativeNotApplied("native START refused before mutation", route_reason=reason,
                                       route_key=binding.route_key if binding is not None else None)
        except NotDispatched as error:
            unissued = True
            dispatch_phase(ref, "MOVE", error.stage, reason=str(error)[:200])
            await discard_before_dispatch(joined_io, journal.discard_unissued,
                                           ref, native_session, control, **scope)
            raise
        if uncertain_rejected_start(started, native_session, _id(ref, "start"), before.seq):
            # An exact rejection is neither an applied START nor proof of
            # no effect. Stop immediately; only correlated independent
            # control release can retire its unknown durable reservation.
            if not callable(getattr(transport, "release_current", None)):
                raise MoveHold("rejected START lacks current release checker")
            watch_error = MoveHold("rejected START with uncertain physical effect")
        else:
            _ack(started, native_session, _id(ref, "start"), "set_control", before.seq)
            # START acknowledges admission. A continuous destination has its own
            # bounded Native watchdog; waiting for its result never substitutes for STOP.
            try:
                if wait_for_release is None:
                    if interrupt is None:
                        await asyncio.sleep(release_ms / 1000)
                    else:
                        try:
                            async with asyncio.timeout(release_ms / 1000):
                                await interrupt.wait()
                        except TimeoutError:
                            pass
                else:
                    await wait_for_release()
            except asyncio.CancelledError:
                # Only a positively applied START on a correlated Runtime
                # transport reaches this boundary. A cancelled wait is not
                # a cancelled physical owner: drain the same STOP and
                # independent readback exactly once before returning.
                if not callable(getattr(transport, "release_current", None)):
                    raise
                interrupted_wait = True
            except (TimeoutError, MoveHold) as error:
                # A drive result is missing, not necessarily the STOP proof.
                # Continue only through the ordinary exact STOP/readback path.
                watch_error = error
    finally:
        if not unissued:
            dispatch_phase(ref, "MOVE", "STOP_REQUEST", action_id=_id(ref, "stop"))
            stopped = await _bounded(transport.stop, _id(ref, "stop"))
            dispatch_phase(ref, "MOVE", "STOP_REPLY", action_id=_id(ref, "stop"),
                           seq=stopped.seq, result=stopped.result,
                           certainty=stopped.dispatch)
    _ack(stopped, native_session, _id(ref, "stop"), "clear_controls", started.seq)
    stop_ack_ns = monotonic_ns()
    windows = None if direct else _Settling(before, stop_ack_ns)
    proofs, observed_ns = [], []

    # Bound Runtime retains a single read owner across read-only timeouts.
    # The exclusive DEV transport cannot prove that correlation survived a
    # cancelled receive, so it cannot reuse an older STOP witness.
    release_current = getattr(transport, "release_current", None)

    async def retire_unknown(probe, error):
        release = probe.snapshot.control_release
        if (release is None or release.action_id != _id(ref, "stop")
                or release.actor != before.snapshot.actor or probe.snapshot.actor != release.actor
                or release_current is not None and not release_current(probe)):
            raise error
        retired, cancelled = await _fenced_io(
            joined_io, journal.retire_move_after_stop, ref, native_session,
            control, before, started, stopped, probe,
        )
        if retired is not True:
            raise MoveHold("released MOVE could not be durably retired") from error
        if release_current is not None and not release_current(probe):
            # The old release remains archived; do not admit follow-up reads
            # or motion on a changed/uncertain attachment.
            raise MoveHold("MOVE body changed during control retirement") from error
        dispatch_phase(ref, "MOVE", "CONTROL_RELEASED_POSE_UNKNOWN", seq=probe.seq,
                       reason=str(error)[:200], cancelled=cancelled)
        return MoveEvidence(before, started, stopped, tuple(proofs), tuple(observed_ns),
                            stop_ack_ns, cancelled_after_settlement=cancelled or interrupted_wait,
                            released_without_pose=True)

    retirement = None
    try:
        async with asyncio.timeout(_SETTLING_NS / 1e9):
            for index in range(_MAX_PROBES):
                probe = await _bounded(transport.probe, _id(ref, f"after:{index}"))
                _probe(
                    probe,
                    native_session,
                    _id(ref, f"after:{index}"),
                    proofs[-1].seq if proofs else stopped.seq,
                )
                proofs.append(probe)
                observed_ns.append(monotonic_ns())
                if watch_error is not None:
                    retirement = (probe, watch_error)
                    break
                if direct:
                    # The short input never waits for a grounded/quiet pose.
                    # The exact same-body STOP release remains mandatory.
                    if release_current is None or not release_current(probe):
                        raise MoveHold("reflex control release not current")
                    break
                try:
                    settled = windows.add(probe, observed_ns[-1])
                except PoseUnsettled as error:
                    # Separate release from pose proof, never infer release
                    # from the STOP ACK alone.
                    retirement = (probe, error)
                    break
                if settled:
                    break
                if index + 1 < _MAX_PROBES:
                    await asyncio.sleep(0.05)
            else:
                if not proofs:
                    raise MoveHold("MOVE settling observation windows incomplete")
                retirement = (proofs[-1], MoveHold("MOVE settling observation windows incomplete"))
    except TimeoutError as error:
        # Missing a later read-only observation does not revoke the last
        # independently accepted, still-current physical release witness.
        # No proof, contradictory evidence, or a lost owner stays HOLD.
        if not proofs or release_current is None or not release_current(proofs[-1]):
            raise
        retirement = (proofs[-1], error)
    # Retire outside the pose sampling deadline. The durable writer must
    # finish/read back independently of that deadline, never be retried.
    if retirement is not None:
        return await retire_unknown(*retirement)
    def confirm_interrupt_release():
        if not direct and not interrupted_wait and (interrupt is None or not interrupt.is_set()):
            return
        # Preemption hands physical authority to a different intention.
        # A stationary pose under an obstruction is not alone evidence
        # that old controls are gone. Require the exact independent release.
        final = proofs[-1]
        release = final.snapshot.control_release
        if (release is None or release.action_id != _id(ref, "stop")
                or release_current is None or not release_current(final)):
            raise MoveHold("interrupted MOVE control release not independently proven")

    confirm_interrupt_release()
    proof = MoveEvidence(before, started, stopped, tuple(proofs), tuple(observed_ns), stop_ack_ns)
    cancelled = await settle_confirmed(joined_io,
                                       lambda: journal.confirmed_move(ref, native_session, control),
                                       journal.settle, ref, native_session, control, proof)
    # The durable write did not transfer permission to a replacement actor.
    # Recheck even when an interrupt arrived during that write.
    confirm_interrupt_release()
    dispatch_phase(ref, "MOVE", "SETTLED", seq=proof.after[-1].seq, cancelled=cancelled or interrupted_wait)
    return replace(proof, cancelled_after_settlement=cancelled or interrupted_wait)
