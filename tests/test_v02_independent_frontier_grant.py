"""A safe direct lane remains an independent direction, even after animal interest ends."""

import asyncio
import json
import math
from dataclasses import replace
from types import SimpleNamespace

import pytest

from adapters.mineflayer.python_protocol import MineflayerEntityFact, MineflayerObservation
from relay_v02.area_exploration import AREA_GOAL
from relay_v02.decision import APPROACH_GOAL, Capability, Schema, Skill, walk_grant
from relay_v02.perception import Perception
from relay_v02.think import NeedTargetType
from relay_v02.walk import ApproachSubject, frontier_target
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_move import rows
from test_v02_c_approach import SHEEP, publish
from test_v02_c_move_destination_runtime import configured, journal_runs
from test_v02_c_walk_native import WalkOnce


class ApproachThenFrontier(WalkOnce):
    async def select(self, prompt, identifiers):
        data = json.loads(prompt)
        self.decisions.append(data)
        preferred = APPROACH_GOAL if len(self.decisions) == 1 else AREA_GOAL
        return next(
            (key for key, row in data["options"].items()
             if row != "DEFER" and row["skill"]["skill_id"] == "MOVE"
             and row["goal_id"] == preferred),
            identifiers[-1],
        )


def test_top_two_keep_stronger_survival_when_two_moves_share_a_direct_lane():
    memory = SimpleNamespace(classify=lambda name: NeedTargetType.FOOD if name == "bread" else None,
                             classified=lambda category: ("bread",) if category == "Food" else ())
    p = Perception("self", "session")
    cap = Capability(p, memory, explore_regions=True, frontier_supported=True)
    cap.operations = frozenset({"MOVE", "EAT", "REST"})
    cap.exploration = Schema(cap.replace, frontier=cap.frontier)
    p.subscribe(Schema.rules, cap.exploration.observe)
    publish(cap, 2, SHEEP, hunger=8, health=12)
    cap.refresh_area()
    assert {c.goal_id for c in cap.candidates(goal_limit=None) if c.skill.operation == "MOVE"} == {
        APPROACH_GOAL, AREA_GOAL
    }
    assert {c.skill.skill_id for c in cap.candidates()} == {"EAT", "REST"}


def test_actual_runtime_uses_a_new_direct_grant_after_same_subject_arrival(tmp_path, monkeypatch):
    root, journal, child, body = configured(tmp_path, monkeypatch, "arrival", approach=True)
    receive = child.receive
    current_subject = None

    async def nearby():
        row = await receive()
        if current_subject is None or not isinstance(row, MineflayerObservation):
            return row
        snap = row.snapshot
        entity, z = current_subject
        mob = MineflayerEntityFact(
            entity, "sheep", "mob", abs(z - snap.position.z),
            replace(snap.position, z=z),
        )
        return replace(row, snapshot=replace(
            snap, nearby_entities=(mob,),
            nearby_entities_coverage=replace(snap.nearby_entities_coverage, candidate_count=1),
        ))

    child.receive = nearby

    async def exercise():
        nonlocal current_subject
        backend = ApproachThenFrontier()
        stop, worker, session = await started(root, backend, body, explore_regions=True)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            execution = session.execution
            cap = execution.capability
            first, = events(session, "RUN_ENDED")
            assert first["goal_id"] == APPROACH_GOAL and first["reason"] == "DESTINATION_ARRIVED"
            assert set(cap.exploration._approached) == {ApproachSubject(37, 2)}
            assert len(backend.decisions) == 1
            offered = {row["goal_id"]: row for row in backend.decisions[0]["options"].values()
                       if row != "DEFER"}
            assert set(offered) == {APPROACH_GOAL, AREA_GOAL}
            assert offered[AREA_GOAL]["skill"]["target"] == "frontier:2:16"
            current_subject = (37, math.floor(child.z) + 6)

            def regrant(*, route_only):
                source = child.seq + 1
                old = child.anchor
                dest = old | {"seq": source, "source": "nearby", "z": current_subject[1]}
                child.site = child.offer(source, destination=dest)
                child.site["walk"]["observed"]["source"] = "nearby"
                if route_only:
                    child.site["walk"]["route_only"] = True
                return source

            # Negative: the owner reports only a target-specific adaptive route.
            source = regrant(route_only=True)
            child.emit("move")
            await session.perception.wait_through(child.seq)
            p = session.perception
            assert walk_grant(p) == source and p.body_frame.walk.route_only
            assert p.body_frame.walk.destination.subject == ApproachSubject(37, 2)
            assert cap.approach_candidate() is None and not tuple(cap.candidates())
            target = frontier_target(source)
            denied = await execution.action.run(Skill("MOVE", "MOVE", "StepOpen", target), execution._ref())
            assert denied.reason == "STALE_BINDING"
            body_denied = await body.operate("MOVE", target, execution._ref())
            assert body_denied.reason == "STALE_TARGET"
            assert len(backend.decisions) == 1 and len(rows(journal.path)) == 1

            # Positive: the same observed animal is now only a cue on a direct
            # lane. The fresh direction is available without re-approaching it.
            source = regrant(route_only=False)
            target = frontier_target(source)
            child.target = target
            # Script the subsequent independent Native frontier settle just
            # like the existing FrontierChild fixture. The grant still carries
            # the old animal incarnation. Only its receipt is a frontier.
            child.anchor = {k: v for k, v in child.anchor.items() if k != "subject"}
            send_observe = child.send_observe

            async def frontier_observe(key, *, settled_step=None, destination=None):
                if ":watch:" not in key:
                    return await send_observe(key, settled_step=settled_step, destination=destination)
                child.watch.append(key)
                child.tick += 20
                child.z += 15.5
                child.drive_end = "ARRIVED"
                child.terminal_status = dict(target=target, status="ARRIVED")
                child.emit("probe", key)

            child.send_observe = frontier_observe
            child.emit("move")
            await session.perception.wait_through(child.seq)
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            first, second = events(session, "RUN_ENDED")
            assert (second["goal_id"], second["target"], second["reason"]) == (
                AREA_GOAL, target, "DESTINATION_ARRIVED",
            )
            assert second["native_evidence"]["progress_blocks"] == pytest.approx(15.5)
            assert len(backend.decisions) == 2
            assert set(cap.exploration._approached) == {ApproachSubject(37, 2)}
            assert child.sent == ["start", "stop", "start", "stop"]
            assert len(rows(journal.path)) == 2
            assert journal_runs(journal.path, child) == {first["run_id"], second["run_id"]}
            assert journal.ready() and not body._hold
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(exercise())
