"""Ordinary directional MOVE through the real adapter, Runtime, WAL and CPU transport."""

import asyncio
import json
import math
from itertools import count

import pytest

from adapters.mineflayer import v02_live, v02_move
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import parse_mineflayer_line
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody, _Adjacent
from relay_v02.plugins import MockBackend, Ref
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_adjacent import incoming
from test_v02_b2_live_move import ScriptedChild
from test_v02_b2_move import rows
from test_v02_observed_steps import CONFIGURED

DIAGONAL = math.sqrt(0.5)


def offer(seq, control="left", dx=DIAGONAL, dz=DIAGONAL):
    return dict(source_seq=seq, dx=dx, dz=dz, issued=False,
                walk={"control": control, "observed": {"source": "look", "kind": "sheep"}})


def wire(seq, site, **kw):
    return parse_mineflayer_line(json.dumps(incoming(seq, site=site, **kw)), move=CONFIGURED.move)


def test_only_an_unissued_walk_can_rotate_to_a_fresh_direction():
    lane = _Adjacent(relative=True)
    assert lane.project(wire(2, offer(2))).direction == "left"
    assert lane.project(wire(3, None)) is None
    assert lane.project(wire(4, offer(2))) is None
    assert lane.project(wire(5, offer(5, "right", -DIAGONAL, -DIAGONAL))).direction == "right"
    lane.spent = True
    assert lane.project(wire(6, None)) is None
    assert lane.project(wire(7, offer(7))) is None
    assert lane.closed
    # The one-adjacent compatibility contract cannot use a walk grant.
    assert _Adjacent().project(wire(2, offer(2))) is None


class WalkChild(ScriptedChild):
    def __init__(self, journal, case):
        self.coords = (0.24, 0.64)
        self.site = None
        self.began = False
        self.next_reads = []
        self.case = case
        super().__init__(journal)
        self.started.config = CONFIGURED
        self.site = offer(2)
        self.emit("move")

    def emit(self, kind, request_id=None):
        self.seq += 1
        row = incoming(self.seq, site=self.site, kind=kind, z=self.coords[1])
        row["snapshot"]["position"]["x"] = self.coords[0]
        row["snapshot"]["time"]["time_of_day"] = 100 + self.tick
        if request_id:
            row["request_id"] = request_id
        self.inbox.put_nowait(parse_mineflayer_line(json.dumps(row), move=CONFIGURED.move))

    async def send_observe(self, key, *, settled_step=None):
        self.probes.append(key)
        if settled_step is not None:
            assert settled_step == 2 and key.endswith(":next")
            assert len(rows(self.journal.path)) == 1 and self.journal.ready()
            self.next_reads.append(key)
            self.site = (None if self.case == "stalled" else
                         offer(self.seq + 1, "right", -DIAGONAL, -DIAGONAL))
        elif ":after:" in key:
            self.tick += 20
            if not self.began:
                self.began = True
                if self.case == "progress":
                    self.coords = tuple(x + 0.64 * DIAGONAL for x in self.coords)
                if self.case == "revoked":
                    self.site = None
        self.emit("probe", key)

    async def send_set_control(self, key, **fields):
        _, state, stored = rows(self.journal.path)[0]
        assert state == "PREPARED_UNRESOLVED"
        assert json.loads(stored)["footing"] == offer(2)
        assert fields == dict(control="left", state=True, pulse_ms=200, witness=self.probes[-1],
                              step_seq=2, remaining=pytest.approx(1))
        self.site = {**self.site, "issued": True}
        self.sent.append("start")
        self.ack(key, "set_control")

    async def send_clear_controls(self, key, *, witness):
        assert witness == self.probes[-1]
        self.sent.append("stop")
        if self.case != "lost-stop":
            self.ack(key, "clear_controls")


class WalkOnce(MockBackend):
    def __init__(self):
        self.decisions = []

    async def select(self, prompt, identifiers):
        payload = json.loads(prompt)
        self.decisions.append(payload)
        return identifiers[0] if len(self.decisions) == 1 else identifiers[-1]


@pytest.mark.parametrize("case,outcome,reason,count_next", [
    ("progress", "SUCCESS", "OBSERVED_PROGRESS", 1),
    ("revoked", "UNKNOWN", "TARGET_LOST", 1),
    ("stalled", "FAILED", "NO_OBSERVED_PROGRESS", 1),
    ("lost-stop", "UNKNOWN", "HOLD", 0),
])
def test_normal_diagonal_grant_binds_one_start_and_stop_in_the_existing_ledger(
    tmp_path, monkeypatch, case, outcome, reason, count_next,
):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "周囲を見る。", []))
    child = WalkChild(journal, case)
    world = LiveBody(CONFIGURED, journal=journal, operations=frozenset({"MOVE"}))

    async def launch(*_args, **_kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
    monkeypatch.setattr(v02_move, "_RPC_S", 0.15)
    monkeypatch.setattr(v02_live, "_NEXT_PROBE_SECONDS", 0.15)

    async def scenario():
        backend = WalkOnce()
        stop, worker, session = await started(root, backend, world)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            entry, = events(session, "RUN_ENDED")
            assert (entry["outcome"], entry["reason"]) == (outcome, reason)
            assert child.sent == ["start", "stop"] and len(child.next_reads) == count_next
            assert len(child.readers) == 1
            assert len(rows(journal.path)) == 1
            assert journal.ready() == (case != "lost-stop")
            exposed = backend.decisions[0]["current"]
            assert "step_target" not in exposed
            assert exposed["short_move"] == {"direction": "left",
                                             "observed": {"source": "look", "kind": "sheep"}}
            if count_next and case != "stalled":
                await until(lambda: len(backend.decisions) == 2)
                assert backend.decisions[1]["current"]["short_move"]["direction"] == "right"
            else:
                await asyncio.sleep(0)
                assert len(backend.decisions) == 1
            stale = Ref(session.perception.self_id, session.session_id, "stale", "stale")
            assert (await world.operate("MOVE", "step:2", stale)).reason in ("HOLD", "STALE_TARGET")
            assert child.sent == ["start", "stop"]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())
