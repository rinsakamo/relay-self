import asyncio
import json
from collections import Counter
from itertools import count

import pytest

from adapters.mineflayer import v02_live, v02_move
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import parse_mineflayer_line
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_adjacent import incoming
from test_v02_b2_move import rows
from test_v02_c_walk_native import CONFIGURED, DIAGONAL, WalkChild, WalkOnce, offer


class Shape(WalkChild):
    def __init__(self, journal, distance, follow):
        self.delta, self.follow = distance, follow
        super().__init__(journal, "progress")

    def emit(self, kind, request_id=None):
        self.seq += 1
        row = incoming(self.seq, site=self.site, kind=kind, z=self.coords[1])
        row["snapshot"]["position"]["x"] = self.coords[0]
        row["snapshot"]["time"]["time_of_day"] = 100 + self.tick
        row["snapshot"]["readiness"]["hand"] = True
        if request_id:
            row["request_id"] = request_id
        self.inbox.put_nowait(parse_mineflayer_line(json.dumps(row), move=CONFIGURED.move))

    async def send_observe(self, key, *, settled_step=None):
        self.probes.append(key)
        if settled_step is not None:
            assert settled_step == 2 and key.endswith(":next")
            assert len(rows(self.journal.path)) == 1 and self.journal.ready()
            self.next_reads.append(key)
            if self.follow == "timeout":
                return
            self.site = (offer(self.seq+1, "left", DIAGONAL, DIAGONAL)
                         if self.follow == "positive" else None)
        elif ":after:" in key:
            self.tick += 20
            if not self.began:
                self.began = True
                self.coords = tuple(x + self.delta * DIAGONAL for x in self.coords)
        self.emit("probe", key)

class Census:
    def __init__(self):
        self.events = Counter()
    def block_private_input(self, _sequence):
        raise AssertionError("unexpected private input")
    def emit(self, name, data, *, sensitive=False):
        self.events[name] += 1
        if name == "context.blocked" and data["reason"] == "NO_CONTEXT_OPTIONS":
            self.events["empty"] += 1


@pytest.mark.parametrize("delta, follow", [(0.20, "empty"), (0.64, "empty"), (0.64, "timeout")])
def test_post_move_retirement(tmp_path, monkeypatch, delta, follow):
    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "Observe only.", []))
        child = Shape(journal, delta, follow)
        world = LiveBody(CONFIGURED, journal=journal, operations=frozenset({"MOVE","REST"}))
        async def launch(*_args, **_kwargs):
            return child
        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
        if follow == "timeout":  # Deliberately drop the read-only next response.
            monkeypatch.setattr(v02_live, "_NEXT_PROBE_SECONDS", 0.15)
        backend = WalkOnce()
        # Exercise the original short-pulse profile. Ordinary regional
        # exploration now requests a separately tested frontier MOVE.
        stop, worker, session = await started(root, backend, world, explore_regions=False)
        try:
            child.emit("move")
            await until(lambda: bool(events(session, "RUN_ENDED")))
            event, = events(session, "RUN_ENDED")
            assert (event["outcome"], event["reason"]) == ("SUCCESS", "OBSERVED_PROGRESS")
            assert child.sent == ["start", "stop"] and journal.ready()
            p = session.perception
            assert len(child.next_reads) == 1
            assert not world._hold
            child.site = offer(2, "left", DIAGONAL, DIAGONAL)
            child.emit("move")
            await p.wait_through(child.seq)
            await until(lambda: not session.execution.pending.is_set())
            assert p.get("StepOpen").state.value != 1
            assert len(backend.decisions) == 1
            child.site = offer(child.seq+1, "left", DIAGONAL, DIAGONAL)
            child.emit("move")
            await p.wait_through(child.seq)
            # A fresh Native grant is independent of a lost follow-up read:
            # settled physical authority cannot be retroactively unresolved.
            assert p.get("StepOpen").state.value == 1
            await until(lambda: len(backend.decisions) == 2)
            assert child.sent == ["start", "stop"] and journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())
