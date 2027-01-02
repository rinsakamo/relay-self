"""V35: learn nearby no-information search without inventing a blocked route."""

import asyncio
from dataclasses import replace
from math import floor

import pytest

from relay_v02.area_exploration import AREA_GOAL, AreaExploration
from relay_v02.plugins import FrontierMoveReceipt
from relay_v02.storage import create
from relay_v02.walk import frontier_target
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_open_frontier_area import by_heading, frame, known_carpet
from test_v02_open_frontier_matched import OrdinaryChoices, SurveyedWorld, survey

FORWARD = (0, 1000)


@pytest.mark.parametrize("offset", [-2, -1, 0, 1, 2])
@pytest.mark.parametrize("repeat", [1, 3, 20])
def test_local_no_gain_softens_shifted_directions_but_not_other_grants(offset, repeat):
    area = AreaExploration()
    current = known_carpet(area)
    seq = current.sequence
    for i in range(repeat):
        start = frame(seq + 2*i + 1, x=i % 2, z=0)
        area.observe(start, 1, track_location=True)
        attempt = by_heading(area, start)[FORWARD]
        terminal = frame(start.sequence + 1, x=i % 2, z=1, walk=False)
        area.observe(terminal, 1, track_location=True)
        observed = area.observe_search_outcome(attempt, terminal, AREA_GOAL,
                                               coverage_gain=0, purpose_progress=False)
        assert observed.departure.cell == (i % 2, 64, 0)
        assert observed.landing.cell == (i % 2, 64, 1)
        assert observed.weight >= 1
    current = frame(seq + repeat*2 + 1, x=(repeat-1) % 2 + offset, z=1)
    area.observe(current, 1, track_location=True)
    rows = by_heading(area, current)
    assert len(rows) == 4  # learned preference is never a route prohibition
    assert area.local_search_weight(rows[FORWARD], AREA_GOAL) > .9
    assert area.local_search_weight(rows[(1000, 0)], AREA_GOAL) == 0
    assert area.local_search_weight(rows[(0, -1000)], AREA_GOAL) == 0
    assert area.local_search_weight(rows[FORWARD], "unrelated") == 0
    assert area.local_search_weight(rows[FORWARD], AREA_GOAL, basis="changed") == 0


@pytest.mark.parametrize("coverage,purpose,expected", [(None,False,None),(0,None,None),
    (0,False,1),(1,False,0),(0,True,0)])
def test_distinct_measured_progress_only(coverage, purpose, expected):
    area = AreaExploration()
    start = known_carpet(area)
    attempt = by_heading(area, start)[FORWARD]
    terminal = frame(start.sequence + 1, x=1, walk=False)
    area.observe(terminal, 1, track_location=True)
    assert area.observe_search_outcome(attempt, start, AREA_GOAL, coverage_gain=0,
                                       purpose_progress=False) is None
    row = area.observe_search_outcome(attempt, terminal, AREA_GOAL,
                                     coverage_gain=coverage, purpose_progress=purpose)
    assert (row.weight if row else None) == expected
    assert area.observe_search_outcome(attempt, terminal, AREA_GOAL,
                                     coverage_gain=coverage, purpose_progress=purpose) is None
    if row:
        assert row.coverage_gain == coverage and row.purpose_progress == purpose
    reset = frame(terminal.sequence + 1, scope=("other", 1))
    area.observe(reset, 2, track_location=True)
    assert not area._local_outcomes


def test_relevant_material_change_and_actual_useful_move_reopen_preference():
    from relay_v02.observations import ObservedBlock, ObservedObjects

    area = AreaExploration()
    first = known_carpet(area)
    start = replace(frame(first.sequence + 1), observed_objects=ObservedObjects(
        *first.observed_objects.scope, (ObservedBlock(0,63,0,"stone"),), ()))
    area.observe(start, 1, track_location=True)
    attempt = by_heading(area, start)[FORWARD]
    end = replace(start, sequence=start.sequence+1, observed_at=start.observed_at+10, walk=None)
    area.observe(end, 1, track_location=True)
    assert area.observe_search_outcome(attempt, end, AREA_GOAL,
                                       coverage_gain=0, purpose_progress=False)
    renewed = replace(start, sequence=end.sequence+1, observed_at=end.observed_at+10)
    area.observe(renewed, 1, track_location=True)
    old = by_heading(area, renewed)[FORWARD]
    assert area.local_search_weight(old, AREA_GOAL) > .9
    changed = replace(renewed, sequence=renewed.sequence+1, observed_at=renewed.observed_at+10,
        observed_objects=ObservedObjects(*first.observed_objects.scope,(ObservedBlock(0,63,0,"dirt"),),()))
    area.observe(changed, 1, track_location=True)
    assert area.local_search_weight(by_heading(area, changed)[FORWARD], AREA_GOAL) == 0
    area.observe(replace(renewed, sequence=changed.sequence+1, observed_at=changed.observed_at+10), 1,
                 track_location=True)
    before = by_heading(area, area._frame)[FORWARD]
    assert area.local_search_weight(before, AREA_GOAL) > .9
    after = replace(area._frame, sequence=before.sequence+1, observed_at=before.observed_at+10, walk=None)
    area.observe(after, 1, track_location=True)
    area.observe_search_outcome(before, after, AREA_GOAL, coverage_gain=1, purpose_progress=False)
    current = replace(start, sequence=after.sequence+1, observed_at=after.observed_at+10)
    area.observe(current, 1, track_location=True)
    assert area.local_search_weight(by_heading(area, current)[FORWARD], AREA_GOAL) == 0


class ShortStoppedWorld(SurveyedWorld):
    async def operate(self, operation, target, ref):
        if not self.handler_calls:
            assert operation == "MOVE" and target == frontier_target(self.source, "forward")
            self.operations.append((operation, target))
            self.handler_calls.append("forward")
            self.z += 1.2
            self.source = self.walk = None
            seq = self.publish(probe=f"{ref.request_id}:part:0:next")
            return FrontierMoveReceipt(ref, seq, "DESTINATION_NO_PROGRESS", target,
                self.native_session, outcome="FAILED", segments=1, forward=1.2,
                horizontal_distance=1.2, cause="PLAN_NO_PROGRESS")
        return await super().operate(operation, target, ref)


def test_ordinary_runtime_partial_move_records_value_and_other_grants_compete(tmp_path):
    async def exercise():
        home = tmp_path / "self"
        create(home, "未知の場所を慎重に確かめたい。", [])
        body, model = ShortStoppedWorld(), OrdinaryChoices(moves=2)
        stop, worker, session = await started(home, model, body, explore_regions=True)
        try:
            cap = await survey(session, body)
            marker = cap.area.coverage_marker
            await session.perception.wait_through(body.grant())
            await until(lambda: len(events(session, "RUN_ENDED")) == 1 and bool(cap.area._local_outcomes))
            assert cap.area.coverage_marker == marker
            assert events(session, "RUN_ENDED")[0]["reason"] == "DESTINATION_NO_PROGRESS"
            outcomes = list(cap.area._local_outcomes.values())
            assert all(o.departure.cell == (0,64,0) and o.landing.cell == (0,64,1) and o.weight >= 1
                       for o in outcomes)
            # Shift by one cell; still same local unproductive direction.
            body.x = 1.
            await session.perception.wait_through(body.grant())
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            assert body.handler_calls[1] != "forward"
            assert floor(body.z) != 2 or floor(body.x) != 1
            assert events(session, "RUN_ENDED")[-1]["reason"] == "DESTINATION_ARRIVED"
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(exercise())


def test_correlated_terminal_coverage_survives_later_tick_without_using_later_gain():
    area = AreaExploration()
    start = known_carpet(area)
    attempt = by_heading(area, start)[FORWARD]
    before = area.coverage_marker
    terminal = replace(frame(start.sequence+1, z=1, walk=False),
                       native_probe="move:part:0:next")
    area.observe(terminal, 1, track_location=True)
    assert area.coverage_at(terminal) == before
    later = frame(terminal.sequence+1, x=200, walk=False)
    area.observe(later, 1, track_location=True)
    assert area.coverage_marker > before and area.coverage_at(terminal) == before
    assert area.coverage_at(replace(terminal, native_probe="unmatched:next")) is None
    row = area.observe_search_outcome(attempt, terminal, AREA_GOAL,
                                     coverage_gain=0, purpose_progress=False)
    assert row and row.weight == 1 and row.coverage_gain == 0
    next_scope = frame(later.sequence+1, scope=("other", 1))
    area.observe(next_scope, 2, track_location=True)
    assert area.coverage_at(terminal) is None and not area._local_outcomes
