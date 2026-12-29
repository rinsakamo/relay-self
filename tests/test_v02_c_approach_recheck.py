"""Runtime regression for stale proposals and witnessed approach arrival."""
import asyncio

import pytest

from relay_v02 import dev_trace
from relay_v02.area_exploration import AREA_GOAL
from relay_v02.decision import APPROACH_GOAL
from relay_v02.walk import ApproachSubject
from test_v02_a2 import until
from test_v02_b1_stop import ControlledBackend, events, started
from test_v02_b2_move import rows
from test_v02_c_move_destination_runtime import configured
from test_v02_c_walk_native import WalkOnce


@pytest.mark.parametrize("alternate", [False, True])
def test_stale_offer_reconsideration_is_bounded(tmp_path, monkeypatch, alternate):
    root, journal, child, world = configured(tmp_path, monkeypatch, "arrival", approach=True)
    lost, details = [], []
    def trace(name, **data):
        if name == "execution.not_applied":
            lost.append(data["reason"])
            details.append(data)

    monkeypatch.setattr(dev_trace, "emit", trace)

    async def scenario():
        model = ControlledBackend()
        stop, task, s = await started(root, model, world, explore_regions=True)
        try:
            await until(lambda: len(model.requests) == 1)
            original = s.execution.capability.approach_candidate()
            assert original is not None
            p = s.perception

            async def replace_offer(entity, z):
                anchor = dict(child.anchor, seq=child.seq + 1, z=z,
                              subject=dict(entity_id=entity, born_seq=child.seq+1))
                child.site = child.offer(child.seq + 1, destination=anchor)
                child.emit("move")
                await p.wait_through(child.seq)
                assert s.execution.capability.approach_candidate() is not None
                # Isolate the retry edge from ordinary observation-driven scheduling.
                s.execution.pending.clear()

            if alternate:
                await replace_offer(38, 5)
            else:
                child.site = None
                child.emit("move")
                await p.wait_through(child.seq)
                s.execution.pending.clear()
            model.requests[0].reply.set_result("A")
            await until(lambda: lost == ["RECHECK_UNAVAILABLE"])
            row, = details
            assert row["recheck_reason"] == ("APPROACH_GRANT_MISSING" if alternate else "WALK_GRANT_UNAVAILABLE")
            assert row["recheck_target"] == original.skill.target
            assert row["observed_sequence"] > row["input_sequence"]
            if alternate:
                await until(lambda: len(model.requests) == 2)
                assert model.prompts[1]["options"]["A"]["goal_id"] == APPROACH_GOAL
                await replace_offer(39, 6)
                model.requests[1].reply.set_result("A")
                await until(lambda: len(lost) == 2)
            await until(lambda: s.execution.cognition.phase == "IDLE")
            for _ in range(10):
                await asyncio.sleep(0)
            assert len(model.requests) == (2 if alternate else 1)
            assert original.approach.place.subject not in s.execution.capability.exploration._approached
            assert not events(s, "SELECTED") and not events(s, "RUN_ENDED")
            assert not child.sent and not rows(journal.path)
        finally:
            stop.set()
            await asyncio.wait_for(task, 3)

    asyncio.run(scenario())


@pytest.mark.parametrize(("case", "expected"), [("arrival", True), ("blocked", False)])
def test_approach_only_consumes_on_witnessed_arrival(tmp_path, monkeypatch, case, expected):
    root, _journal, _child, world = configured(tmp_path, monkeypatch, case, approach=True)

    async def scenario():
        stop, task, s = await started(root, WalkOnce(), world, explore_regions=True)
        try:
            await until(lambda: bool(events(s, "RUN_ENDED")))
            end, = events(s, "RUN_ENDED")
            assert end["goal_id"] == APPROACH_GOAL
            assert (end["reason"] == "DESTINATION_ARRIVED") is expected
            spent = set(s.execution.capability.exploration._approached)
            assert (ApproachSubject(37, 2) in spent) is expected
        finally:
            stop.set()
            await asyncio.wait_for(task, 3)

    asyncio.run(scenario())


def test_refreshing_token_retains_the_original_same_animal_intention(tmp_path, monkeypatch):
    root, journal, child, world = configured(tmp_path, monkeypatch, "arrival", approach=True)

    async def scenario():
        model = ControlledBackend()
        stop, task, session = await started(root, model, world, explore_regions=True)
        execution = session.execution
        try:
            await until(lambda: len(model.requests) == 1)
            original = execution.capability.approach_candidate()
            seq = child.seq + 1
            # The new checked authority is for the same subject and place.
            child.anchor = dict(child.anchor, seq=seq)
            child.target = f"place:{seq}:0:64:4"
            child.site = child.offer(seq)
            child.emit("move")
            await session.perception.wait_through(child.seq)
            renewed = execution.capability.approach_candidate()
            assert renewed is not None and renewed.skill.target != original.skill.target
            assert renewed.approach.place.subject == original.approach.place.subject
            assert not execution.pending.is_set()  # no new motive or extra L1
            model.requests[0].reply.set_result("A")
            await until(lambda: bool(events(session, "RUN_ENDED")))
            selected, = events(session, "SELECTED")
            ended, = events(session, "RUN_ENDED")
            assert selected["presented_target"] == original.skill.target
            assert selected["target"] == ended["target"] == child.target == renewed.skill.target
            assert ended["reason"] == "DESTINATION_ARRIVED"
            assert len(model.requests) == 1
            assert child.sent == ["start", "stop"] and journal.ready()
            assert set(execution.capability.exploration._approached) == {ApproachSubject(37, 2)}
        finally:
            stop.set()
            await asyncio.wait_for(task, 3)

    asyncio.run(scenario())


def test_replacement_still_executes_through_normal_native_gate(tmp_path, monkeypatch):
    root, journal, child, world = configured(tmp_path, monkeypatch, "arrival", approach=True)

    async def scenario():
        model = ControlledBackend()
        stop, task, session = await started(root, model, world, explore_regions=True)
        try:
            await until(lambda: len(model.requests) == 1)
            stale = child.target
            seq = child.seq + 1
            child.anchor = dict(child.anchor, seq=seq, x=1, subject={"entity_id": 38, "born_seq": seq})
            child.target = f"place:{seq}:1:64:4"
            child.site = child.offer(seq)
            child.emit("move")
            await session.perception.wait_through(child.seq)
            session.execution.pending.clear()  # Observe only the recovery, not the natural wake.
            model.requests[0].reply.set_result("A")

            await until(lambda: len(model.requests) == 2)
            assert not child.sent and not rows(journal.path)
            options = model.prompts[1]["options"]
            assert options["A"]["skill"]["target"] == child.target != stale
            assert options["B"]["goal_id"] == AREA_GOAL
            assert options["B"]["skill"]["target"] == f"frontier:{seq}:16"
            assert options["C"] == "DEFER"
            model.requests[1].reply.set_result("A")
            await until(lambda: bool(events(session, "RUN_ENDED")))
            selected, = events(session, "SELECTED")
            ended, = events(session, "RUN_ENDED")
            assert selected["target"] == ended["target"] == child.target
            assert ended["reason"] == "DESTINATION_ARRIVED"
            assert child.sent == ["start", "stop"]
            assert set(session.execution.capability.exploration._approached) == {ApproachSubject(38, seq)}
            assert journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(task, 3)

    asyncio.run(scenario())
