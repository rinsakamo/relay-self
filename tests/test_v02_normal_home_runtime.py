"""Normal WorldBody fixed-place home route through actual Runtime and WAL.

The Native sleep/bed provenance and route planner are covered by pinned Node
fixtures; this test quotes the exact qualified home wire contract, not a
claimed true Minecraft game or a remembered arbitrary coordinate.
"""
import asyncio
import json
from dataclasses import replace

import pytest

from adapters.mineflayer.v02_live import LiveBody
from relay_v02.decision import HOME_GOAL
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_move import rows
from test_v02_c_move_destination_runtime import configured
from test_v02_c_walk_native import WalkOnce


class ChooseHome(WalkOnce):
    async def select(self, prompt, identifiers):
        payload = json.loads(prompt)
        self.decisions.append(payload)
        return next((key for key, option in payload["options"].items()
                     if isinstance(option, dict) and option["goal_id"] == HOME_GOAL), identifiers[-1])


@pytest.mark.parametrize("frontier,all_skills", [(False,False),(True,False),(True,True)])
def test_normal_return_goal_selects_existing_move_and_settles(tmp_path, monkeypatch, frontier, all_skills):
    async def run():
        root, journal, child, world = configured(tmp_path, monkeypatch, "arrival")
        # Replace the fixture's initial synthetic move, preserving its real
        # protocol spawn. Native emits the currently usable home route only.
        spawn = child.inbox.get_nowait()
        child.inbox.get_nowait()
        child.inbox.put_nowait(spawn)
        seq = child.seq + 1
        child.anchor = dict(seq=seq, x=0, y=64, z=2, source="nearby", kind="home")
        child.target = f"place:{seq}:0:64:2"
        child.site = child.offer(seq, destination=dict(seq=seq, x=4, y=64, z=0, source="nearby", kind="trunk"))
        child.site["walk"]["observed"] = dict(source="nearby", kind="trunk")
        child.site["walk"]["fixed_destinations"] = [child.anchor]
        child.day_start = 14000
        child.emit("time")
        child.started.config = replace(child.started.config, life_view="v1")
        world = LiveBody(child.started.config, journal=journal, operations=frozenset({"LOOK", "MOVE"}))
        if all_skills:
            child.started.config = replace(child.started.config, life_view="v1", sleep=True,
                                           gather="both", creation="both", equipment=True,
                                           release=True, agro=True)
            operations = frozenset({"MOVE","EAT","ATTACK","REST","DIG","ACQUIRE","SLEEP","DROP",
                                    "LOOK","CRAFT","PLACE","USE","UNUSE","HARVEST","SOW"})
            world = LiveBody(child.started.config, journal=journal, operations=operations)
        stop, worker, session = await started(root, ChooseHome(), world, explore_regions=frontier)
        try:
            if all_skills:
                assert session.supported_operations == operations
            await until(lambda: bool(events(session, "RUN_ENDED")))
            event, = events(session, "RUN_ENDED")
            assert event["goal_id"] == HOME_GOAL and event["skill_id"] == "MOVE"
            assert (event["outcome"], event["reason"]) == ("SUCCESS", "DESTINATION_ARRIVED")
            assert event["target"] == child.target
            assert journal.ready() and rows(journal.path)[0][1] == "NATIVE_MOVE_SETTLED"
            assert child.sent == ["start", "stop"]
            assert HOME_GOAL not in session.execution.capability.goals
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(run())


@pytest.mark.parametrize("frontier", [False, True])
def test_ordinary_nonhome_route_never_claims_return(tmp_path, monkeypatch, frontier):
    async def run():
        root, journal, child, world = configured(tmp_path, monkeypatch, "arrival")
        stop, worker, session = await started(root, WalkOnce(), world, explore_regions=frontier)
        try:
            await until(lambda: bool(events(session, "RUN_ENDED")) or session.execution.defers)
            assert HOME_GOAL not in session.execution.capability.goals
            assert all(e["goal_id"] != HOME_GOAL for e in events(session, "RUN_ENDED"))
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(run())


def test_daytime_home_is_visible_but_not_a_return_motive(tmp_path, monkeypatch):
    async def run():
        root, journal, child, _ = configured(tmp_path, monkeypatch, "arrival")
        spawn = child.inbox.get_nowait()
        child.inbox.get_nowait()
        child.inbox.put_nowait(spawn)
        seq = child.seq + 1
        child.anchor = dict(seq=seq, x=0, y=64, z=2, source="nearby", kind="home")
        child.target = f"place:{seq}:0:64:2"
        child.site = child.offer(seq, destination=dict(seq=seq, x=4, y=64, z=0, source="nearby", kind="trunk"))
        child.site["walk"]["observed"] = dict(source="nearby", kind="trunk")
        child.site["walk"]["fixed_destinations"] = [child.anchor]
        child.started.config = replace(child.started.config, life_view="v1")
        child.emit("time")
        world = LiveBody(child.started.config, journal=journal, operations=frozenset({"MOVE", "LOOK"}))
        backend = ChooseHome()
        stop, worker, session = await started(root, backend, world, explore_regions=True)
        try:
            await until(lambda: bool(backend.decisions))
            assert session.perception.body_frame.walk.fixed_destinations[0].kind == "home"
            assert HOME_GOAL not in session.execution.capability.goals
            assert child.sent == []
            child.day_start = 14000
            child.emit("time")
            await until(lambda: any(e["goal_id"] == HOME_GOAL for e in events(session, "RUN_ENDED")))
            assert child.sent == ["start", "stop"] and journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())
