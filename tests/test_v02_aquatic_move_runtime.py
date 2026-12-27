"""Ordinary L1 MOVE across aquatic Native grants with actual host/WAL.

Synthetic wire only: water and shore physics independently proven in Native tests.
The decoder, LiveBody, Capability, Context, Execution and SQLite are real.
"""
import asyncio
import json
from itertools import count
from math import pi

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
from test_v02_c_move_destination_runtime import CONFIG_WITH_LOOK, journal_runs
from test_v02_c_walk_runtime import Trace
from test_v02_directional_frontier_wire import SideChild


class AquaticChild(SideChild):
    """Test-only physical endpoints from a typed current Body grant.

    No unsafe path is inferred from water. Fixture with no grant never writes.
    """

    def __init__(self, journal, mode):
        self.water_test = mode
        self.in_water = True
        super().__init__(journal)

    def offer(self, seq, *, destination=None):
        if self.water_test == "unknown":
            return None
        row = super().offer(seq, destination=destination)
        row["walk"]["route_only"] = True
        row["walk"]["observed"] = None
        return row

    def emit(self, kind, request_id=None):
        self.seq += 1
        row = incoming(self.seq, site=self.site, kind=kind, z=self.z)
        s = row["snapshot"]
        s.update(health=7, food=17, inventory=[], oxygen_level=20,
                 readiness=dict(hand=True, nearby=True),
                 water_state=dict(in_water=True if self.in_water else False,
                                  submerged=False, grounded=False if self.in_water else True,
                                  escape=None))
        s["position"].update(x=.5 + self.lateral,
                             y=64.25 if self.in_water else 65)
        s["look_focus"] = dict(level="minecraft:overworld", epoch=1,
                               yaw=pi, directional=True)
        s["time"]["time_of_day"] = 100 + self.tick
        if self.terminal_status is not None:
            s["destination_status"] = self.terminal_status
            self.terminal_status = None
        if request_id:
            row["request_id"] = request_id
        self.inbox.put_nowait(parse_mineflayer_line(
            json.dumps(row), move=CONFIG_WITH_LOOK.move, look=True,
        ))

    async def send_observe(self, key, *, settled_step=None, destination=None):
        if ":watch:" in key:
            self.watch.append(key)
            self.tick += 20
            self.lateral += 15.5 if self.water_test != "blocked" else 4
            if self.water_test == "shore":
                self.in_water = False
            self.drive_end = "BLOCKED" if self.water_test == "blocked" else "ARRIVED"
            self.terminal_status = dict(target=self.target, status=self.drive_end)
            self.emit("probe", key)
        else:
            await super().send_observe(key, settled_step=settled_step, destination=destination)

    async def send_swim(self, *args, **kwargs):
        raise AssertionError("non-emergency voluntary MOVE cannot issue Reflex SWIM")


@pytest.mark.parametrize("mode", ["shore", "water", "blocked", "unknown"])
def test_ordinary_aquatic_move_l1_and_authority(tmp_path, monkeypatch, mode):
    async def exercise():
        root = tmp_path / "self"
        journal = EffectJournal.create(
            root / "world.sqlite3", create(root, "安全に水から移動する。", []),
        )
        child = AquaticChild(journal, mode)

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
        monkeypatch.setattr(v02_move, "_RPC_S", 0.15)
        monkeypatch.setattr(v02_live, "_NEXT_PROBE_SECONDS", 0.15)

        backend = Trace(choose="MOVE")
        body = LiveBody(CONFIG_WITH_LOOK, journal=journal, operations=frozenset({"LOOK", "MOVE"}))
        stop, worker, session = await started(root, backend, body, explore_regions=True)
        try:
            if mode == "unknown":
                await until(lambda: session.execution.defers == 1)
                for _ in range(8):
                    child.emit("move")
                await session.perception.wait_through(child.seq)
                assert len(child.sent) == 0 and rows(journal.path) == [] and journal.ready()
                assert not any(
                    isinstance(o, dict) and o["skill"]["operation"] == "MOVE"
                    for p in backend.prompts for o in p.values()
                )
                assert any(
                    isinstance(o, dict) and o["skill"]["operation"] == "LOOK"
                    for p in backend.prompts for o in p.values()
                )
                return
            try:
                await until(lambda: any(r["skill_id"] == "MOVE" for r in events(session, "RUN_ENDED")))
            except TimeoutError:
                cap = session.execution.capability
                print("DIAGNOSTIC", mode, backend.prompts, child.sent, child.seq, session.perception.body_frame,
                      cap.goals, cap.area_status, [c.view() for c in cap.candidates(goal_limit=None)])
                raise
            moved, = [r for r in events(session, "RUN_ENDED") if r["skill_id"] == "MOVE"]
            assert any(
                isinstance(o, dict) and o["skill"]["target"] == child.target
                for p in backend.prompts for o in p.values()
            )
            assert moved["target"] == child.target
            assert moved["reason"] == ("DESTINATION_BLOCKED" if mode == "blocked"
                                        else "DESTINATION_ARRIVED")
            assert moved["outcome"] == ("FAILED" if mode == "blocked" else "SUCCESS")
            assert child.sent == ["start", "stop"] and len(child.next_reads) == 1
            assert journal_runs(journal.path, child) == {moved["run_id"]}
            assert journal.ready()
            assert session.perception.get("BodyInWater").state.value == int(mode != "shore")
            assert session.perception.get("BodySubmerged").state.value == 0
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(exercise())
