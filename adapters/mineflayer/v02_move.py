"""B2 bounded MOVE transaction for exclusive DEV or a single-reader Runtime binding."""

import asyncio
import json
import math
import os
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from time import monotonic_ns
from typing import Protocol

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerEffectResult,
    MineflayerEntityHurt,
    MineflayerObservation,
    MineflayerSelfDamage,
)
from relay_v02.persistence import joined_io
from relay_v02.plugins import Ref
from relay_v02.storage import sync_dir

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
                if isinstance(item, (MineflayerEntityHurt, MineflayerSelfDamage)):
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

    def ready(self):
        with self._db() as db:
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

    def settle(self, ref: Ref, native_session: str, control: str, proof: MoveEvidence):
        windows = _validate_evidence(ref, native_session, proof)
        step = proof.before if proof.before.snapshot.footing is not None else None
        evidence = json.dumps(
            {
                "before": _record(proof.before),
                "start": proof.start.seq,
                "stop": proof.stop.seq,
                "after": [_record(item) for item in proof.after],
                "observed_monotonic_ns": proof.observed_ns,
                "stop_ack_ns": proof.stop_ack_ns,
                "quiet_start_seq": windows.anchor_seq,
                "quiet_mid_seq": windows.mid_seq,
            },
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
    site = step.snapshot.footing
    if control != "forward" or site is None or site.issued or site.source_seq >= step.seq:
        raise MoveHold("unbound adjacent MOVE")
    return json.dumps(_record(step), allow_nan=False)


def _record(observation):
    data = {
        "id": observation.request_id,
        "seq": observation.seq,
        "tick": _tick(observation),
        "position": _position(observation),
    }
    if observation.snapshot.footing is not None:
        data["footing"] = asdict(observation.snapshot.footing)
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
        if elapsed > _SETTLING_NS:
            raise MoveHold("MOVE settling deadline exceeded")
        tick = _tick(probe)
        if tick < self.tick:
            raise MoveHold(
                f"MOVE settling clock regressed at seq {probe.seq}: {self.tick} → {tick}"
            )
        position = _position(probe)
        if not all(map(math.isfinite, position)):
            raise MoveHold("invalid MOVE position")
        delta = math.dist(self.position, position) if self.position is not None else 0.0
        self.tick, self.position, self.last_ns = tick, position, now_ns
        if elapsed <= _COAST_NS:
            self.coast += delta
            if self.coast > _MAX_COAST_METRES:
                raise MoveHold(f"MOVE coast exceeded at seq {probe.seq}: {self.coast:.6g} blocks")
        else:
            self.late += delta
            if self.late > _DRIFT_METRES:
                raise MoveHold(f"MOVE settling drift at seq {probe.seq}: {self.late:.6g} blocks")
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


def _validate_evidence(ref, native, evidence):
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
            or probe.snapshot.footing not in (None, replace(start.footing, issued=True))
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
    before = await _bounded(transport.probe, _id(ref, "before"))
    _probe(before, native_session, _id(ref, "before"), -1)
    _tick(before)
    scope = {"step": before} if before.snapshot.footing is not None else {}
    await joined_io(journal.reserve, ref, native_session, control, **scope)
    # Attempt STOP once even if START was dispatched but its ACK was lost.
    # An exception/cancellation leaves the durable reservation unresolved.
    try:
        started = await _bounded(transport.pulse, _id(ref, "start"), control, _PULSE_MS)
        _ack(started, native_session, _id(ref, "start"), "set_control", before.seq)
        # START acknowledges admission, not an elapsed movement opportunity.
        # The child watchdog is separate; cancellation skips this wait to STOP.
        # Approach may release earlier, but never extend the native watchdog.
        await asyncio.sleep(release_ms / 1000)
    finally:
        stopped = await _bounded(transport.stop, _id(ref, "stop"))
    _ack(stopped, native_session, _id(ref, "stop"), "clear_controls", started.seq)
    stop_ack_ns = monotonic_ns()
    windows = _Settling(before, stop_ack_ns)
    proofs, observed_ns = [], []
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
            if windows.add(probe, observed_ns[-1]):
                break
            if index + 1 < _MAX_PROBES:
                await asyncio.sleep(0.05)
        else:
            raise MoveHold("MOVE settling observation windows incomplete")
    proof = MoveEvidence(before, started, stopped, tuple(proofs), tuple(observed_ns), stop_ack_ns)
    await joined_io(journal.settle, ref, native_session, control, proof)
    return proof
