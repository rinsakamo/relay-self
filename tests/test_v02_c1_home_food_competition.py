"""Compose simultaneous fixed HOME and tracked drop offers with real Runtime."""

import asyncio
import json
from dataclasses import replace

import pytest

from adapters.mineflayer.python_protocol import (
    MineflayerEntityFact,
    MineflayerInventoryItem,
    MineflayerObservation,
)
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.decision import HOME_GOAL
from relay_v02.observations import ObservedDrop, ObservedObjects
from relay_v02.plugins import MockBackend
from relay_v02.storage import prepare_world_classification
from relay_v02.survival import HUNGER_GOAL
from relay_v02.walk import ApproachSubject, WalkDestination
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c_move_destination_runtime import configured


class OnlyHome(MockBackend):
    def __init__(self, choose_home):
        self.menus = []
        self.choose_home = choose_home

    async def select(self, prompt, identifiers):
        options = json.loads(prompt)["options"]
        self.menus.append(options)
        return next(
            (
                k
                for k, v in options.items()
                if self.choose_home and isinstance(v, dict) and v["goal_id"] == HOME_GOAL
            ),
            next(k for k, v in options.items() if v == "DEFER"),
        )


@pytest.mark.parametrize("stocked", (True, False))
def test_home_and_food_offers_coexist(tmp_path, monkeypatch, stocked):
    async def run():
        root, journal, child, _ = configured(tmp_path, monkeypatch, "arrival", route_only=True)
        prepare_world_classification(root, "minecraft")
        # Native diagnostic independently proved this exact route priority.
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
        present = True
        receive = child.receive
        send = child.send_set_control
        last_before = None

        async def read():
            nonlocal last_before
            row = await receive()
            if not isinstance(row, MineflayerObservation):
                return row
            s = row.snapshot
            drops = (ObservedDrop(41, 1, "porkchop"),) if present else ()
            near = (
                (
                    MineflayerEntityFact(
                        41, "item", "other", abs(s.position.z - 4), replace(s.position, z=4), born_seq=1
                    ),
                )
                if present
                else ()
            )
            s = replace(
                s,
                food=20 if stocked else 10,
                inventory=(MineflayerInventoryItem("bread", 2, 9),) if stocked else (),
                hand_ready=True,
                nearby_entities=near,
                nearby_entities_coverage=replace(
                    s.nearby_entities_coverage, candidate_count=len(near)
                ),
                observed_objects=ObservedObjects("minecraft:overworld", 1, (), drops)
                if drops
                else None,
            )
            if s.footing and s.footing.walk and not s.footing.issued and present:
                dest = WalkDestination(
                    row.seq, 0, 64, 4, "nearby", "item", ApproachSubject(41, 1), True
                )
                s = replace(
                    s, footing=replace(s.footing, walk=replace(s.footing.walk, approaches=(dest,)))
                )
                if row.request_id and row.request_id.endswith(":before"):
                    last_before = dict(
                        seq=dest.seq,
                        x=dest.x,
                        y=dest.y,
                        z=dest.z,
                        source=dest.source,
                        kind=dest.kind,
                        subject=dict(entity_id=41, born_seq=1),
                    )
            return replace(row, snapshot=s)

        async def send_with_approach(key, **fields):
            assert last_before is not None
            # The test transport's WAL assertion compares the exact issued before footing.
            child.site["walk"]["approaches"] = [last_before]
            return await send(key, **fields)

        monkeypatch.setattr(child, "receive", read)
        monkeypatch.setattr(child, "send_set_control", send_with_approach)
        child.started.config = replace(
            child.started.config,
            life_view="v1",
            sleep=True,
            gather="both",
            creation="both",
            equipment=True,
            release=True,
            agro=True,
        )
        operations = frozenset(
            {
                "MOVE",
                "EAT",
                "ATTACK",
                "REST",
                "DIG",
                "ACQUIRE",
                "SLEEP",
                "DROP",
                "LOOK",
                "CRAFT",
                "PLACE",
                "USE",
                "UNUSE",
                "HARVEST",
                "SOW",
            }
        )
        body = LiveBody(child.started.config, journal=journal, operations=operations)
        backend = OnlyHome(stocked)
        stop, worker, sess = await started(root, backend, body, explore_regions=True)
        try:
            cap = sess.execution.capability
            if stocked:
                await until(
                    lambda: any(e["goal_id"] == HOME_GOAL for e in events(sess, "RUN_ENDED"))
                )
                home_end = next(e for e in events(sess, "RUN_ENDED") if e["goal_id"] == HOME_GOAL)
                assert home_end["reason"] == "DESTINATION_ARRIVED"
                assert journal.ready() and child.sent == ["start", "stop"]
                assert body._hold is False
            else:
                await until(lambda: HOME_GOAL in cap.goals and HUNGER_GOAL in cap.goals)
                offered = cap.candidates(goal_limit=None)
                offered = list(offered)
                assert any(c.goal_id == HOME_GOAL for c in offered)
                assert any(
                    c.goal_id == HUNGER_GOAL and c.skill.target == "subject:41:1" for c in offered
                )
                assert child.sent == []
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(run())
