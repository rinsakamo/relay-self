"""One observed adjacent travel estimate, separate from current shelter evidence."""

import json
import math
import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path

from .python_protocol import MineflayerActor, MineflayerFooting
from .v02_return import ShelterReadback, ShelterReturn, TravelEstimate


@dataclass(frozen=True)
class AdjacentTiming:
    world: str
    level: str
    native_session: str
    actor: MineflayerActor
    origin: tuple[float, float, float]
    pad: tuple[int, int, int]
    after_sequence: int
    after_tick: int
    ticks: int
    evidence_ref: str


def settled_adjacent_timing(
    journal, self_id, runtime_session, native_session, request_id, *, world, level,
):
    """Read one own settled MOVE for this independently identified calibration world.

    The owner supplies the recorded world/level scope of the journal; the ledger
    does not contain a world ID. The measured upper bound includes settling.
    """
    if not world or not level or journal.is_symlink() or not journal.is_file():
        return None
    try:
        with closing(sqlite3.connect(journal.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.1)) as db:
            if db.execute("SELECT self_id FROM identity").fetchall() != [(self_id,)]:
                return None
            found = db.execute(
                """SELECT evidence FROM moves WHERE request_id=? AND runtime_session=?
                   AND native_session=? AND direction='forward' AND state='NATIVE_MOVE_SETTLED'""",
                (request_id, runtime_session, native_session),
            ).fetchone()
        if found is None:
            return None
        proof = json.loads(found[0])
        before, after = proof["before"], proof["after"][-1]
        footing = MineflayerFooting(**before["footing"])
        actor = MineflayerActor(**before["actor"])
        if (
            footing.issued or MineflayerFooting(**after["footing"]) != replace(footing, issued=True)
            or MineflayerActor(**after["actor"]) != actor
            or any(type(row[key]) is not int for row in (before, after) for key in ("seq", "tick"))
            or after["tick"] <= before["tick"] or after["seq"] <= before["seq"]
        ):
            return None
        origin = tuple(before["position"])
        x, y, z = map(math.floor, origin)
        pad = (x + footing.dx, y, z + footing.dz)
        arrived = tuple(after["position"])
        if origin[1] != arrived[1] or tuple(map(math.floor, arrived)) != pad:
            return None
        return AdjacentTiming(
            world, level, native_session, actor, origin, pad, after["seq"], after["tick"],
            after["tick"] - before["tick"], f"adjacent-move:{request_id}",
        )
    except (ValueError, TypeError, KeyError, IndexError, OverflowError, sqlite3.Error):
        return None


def adjacent_readback(read_site, timing):
    """Build the existing ShelterReturn read function, not a parallel authority.

    read_site(row) supplies (current ShelterReadback, registered feet cell,
    independently observed clear and matching forward step) or None. Usability,
    presence and the current actor/heading/clearance still come from that read,
    not from the timing receipt, even when the timing comes from an older attachment.
    """

    def read(row):
        report = read_site(row)
        if type(report) is not tuple or len(report) != 3:
            return None
        witness, pad, forward_clear = report
        if type(witness) is not ShelterReadback:
            return None
        clock = row.snapshot.time
        p = row.snapshot.position
        travel = None
        if (
            timing is not None and witness.usable is True and witness.present is False
            and (witness.world, witness.level) == (timing.world, timing.level)
            and forward_clear is True and type(pad) is tuple
            and all(type(cell) is int for cell in pad) and pad == timing.pad
            and (p.x, p.y, p.z) == timing.origin
            and (row.session_id != timing.native_session or (
                row.snapshot.actor == timing.actor and row.seq > timing.after_sequence
            )) and clock is not None
            and clock.day * 24000 + clock.time_of_day >= timing.after_tick
        ):
            remaining = math.hypot(p.x - pad[0] - 0.5, p.z - pad[2] - 0.5)
            travel = TravelEstimate(witness.site, "forward", remaining, timing.ticks,
                                    timing.evidence_ref)
        return witness, travel

    return read


def native_probe_return(world, level, dusk_tick, ticks_per_unit, timing=None):
    """Use only the Native's *current* qualified pad read on its existing row."""

    def read_site(row):
        access = row.home_access
        if access is None or access.level != level or row.snapshot.actor is None:
            return None
        site = "pad:" + ":".join(map(str, access.pad))
        witness = ShelterReadback(
            world, access.level, row.session_id, row.seq, row.request_id, row.snapshot.actor,
            site, True, access.present,
        )
        return witness, access.pad, access.forward_clear

    return ShelterReturn(world, level, dusk_tick, ticks_per_unit, adjacent_readback(read_site, timing))


@dataclass(frozen=True)
class NativeReturnBinding:
    """Trial-owner reference to its existing, independently scoped MOVE recording."""

    journal: Path
    runtime_session: str
    native_session: str
    request_id: str
    world: str
    level: str
    dusk_tick: int
    ticks_per_unit: int

    def for_self(self, self_id):
        timing = settled_adjacent_timing(
            self.journal, self_id, self.runtime_session, self.native_session, self.request_id,
            world=self.world, level=self.level,
        )
        if timing is None:
            raise ValueError("return requires the Self's settled adjacent travel record")
        return native_probe_return(self.world, self.level, self.dusk_tick, self.ticks_per_unit, timing)
