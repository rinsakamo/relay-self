"""Adaptive-only entrances do not mint authority for old direct-pulse skills."""

import asyncio
import json
from dataclasses import replace
from itertools import count

import pytest

from adapters.mineflayer import v02_live, v02_move
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerAdapterProtocolError
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody, _Adjacent
from relay_v02.decision import Skill, adjacent_target, walk_destination, walk_grant
from relay_v02.storage import create
from relay_v02.walk import WalkView, valid_walk_view
from test_v02_a2 import until
from test_v02_b1_stop import started
from test_v02_b2_adjacent import incoming
from test_v02_b2_move import rows
from test_v02_c_move_destination_runtime import CONFIG_WITH_LOOK, DestinationChild
from test_v02_c_walk_native import offer
from test_v02_c_walk_native import wire as walk_wire
from test_v02_destination_move_wire import add_step, parse, wire
from test_v02_frontier_move_wire import TARGET, RoutedFrontierChild, WaitBackend


class CaptureWait(WaitBackend):
    def __init__(self):
        super().__init__()
        self.prompts = []

    async def select(self, prompt, identifiers):
        self.prompts.append(json.loads(prompt))
        return identifiers[-1]


class RouteOnly:
    def offer(self, *args, **kwargs):
        site = super().offer(*args, **kwargs)
        site["walk"]["route_only"] = True
        return site


class RoutedDirection(RouteOnly, RoutedFrontierChild):
    pass


class RoutedPlace(RouteOnly, DestinationChild):
    pass


def test_route_only_wire_true_is_distinct_from_omission_and_checked_before_projection():
    row = wire()
    add_step(row)
    walk = row["snapshot"]["footing"]["walk"]
    assert parse(row).snapshot.footing.walk.route_only is False
    walk["route_only"] = True
    assert parse(row).snapshot.footing.walk.route_only is True
    for bad in (False, 1, 0, None, "true", {}, []):
        walk["route_only"] = bad
        with pytest.raises(MineflayerAdapterProtocolError, match="route_only"):
            parse(row)
    walk["route_only"] = True
    frame = WalkView("forward", origin_xz=(0., 0.), direction_xz=(0., 1.), route_only=True)
    assert valid_walk_view(frame)
    assert not valid_walk_view(replace(frame, retreat_clearance=True))
    assert not valid_walk_view(replace(frame, route_only=1))


def test_old_route_token_cannot_be_upgraded_or_revived_by_changing_route_only():
    lane = _Adjacent(relative=True)
    ordinary = offer(2)
    routed = offer(2)
    routed["walk"]["route_only"] = True
    assert lane.project(walk_wire(2, ordinary)) is not None
    assert lane.project(walk_wire(3, routed)) is None
    assert lane.retired_source == 2 and not lane.closed
    assert lane.project(walk_wire(4, routed)) is None
    assert lane.project(walk_wire(5, offer(5))) is not None
    lane = _Adjacent(relative=True)
    assert lane.project(walk_wire(2, routed)) is not None
    assert lane.project(walk_wire(3, ordinary)) is None
    assert lane.retired_source == 2 and not lane.closed
    assert lane.project(walk_wire(4, ordinary)) is None
    assert lane.project(walk_wire(5, offer(5))) is not None


def setup_trial(tmp_path, monkeypatch, mode):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "Explore.", []))
    if mode == "frontier":
        child = RoutedDirection(journal, 15.5, 1.5, 1)
    elif mode in ("fixed", "tracked"):
        child = RoutedPlace(journal, "arrival", approach=mode == "tracked")
    else:
        raise AssertionError(mode)

    async def launch(*_args, **_kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
    monkeypatch.setattr(v02_move, "_RPC_S", 0.15)
    monkeypatch.setattr(v02_live, "_NEXT_PROBE_SECONDS", 0.15)
    return root, journal, child


@pytest.mark.parametrize("mode", ("frontier", "fixed", "tracked"))
def test_runtime_route_only_has_only_executable_adaptive_move_and_one_real_wal(
    tmp_path, monkeypatch, mode,
):
    root, journal, child = setup_trial(tmp_path, monkeypatch, mode)

    async def scenario():
        body = LiveBody(CONFIG_WITH_LOOK, journal=journal, operations=frozenset({"LOOK", "MOVE"}))
        model = CaptureWait()
        stop, worker, session = await started(root, model, body, explore_regions=True)
        try:
            p, execution = session.perception, session.execution
            assert p.body_frame.walk.route_only
            assert p.body_frame.adjacent_direction is None
            assert not p.body_frame.walk.retreat_clearance
            assert walk_grant(p) == 2 and adjacent_target(p) is None
            assert p.get("StepOpen").state.value == 1
            if mode == "frontier":
                assert walk_destination(p) is None
            else:
                assert walk_destination(p).target == child.target
            moves = [c.skill.target for c in execution.capability.candidates(goal_limit=None)
                     if c.skill.operation == "MOVE"]
            assert moves == [child.target]  # No stale frontier alias on a place-labelled grant.
            await until(lambda: len(model.prompts) == 1)
            current = model.prompts[0]["current"]
            assert current["route_move"]["route_only"] is True
            assert "short_move" not in current and "step_target" not in current and "step_open" not in current
            assert execution.capability.inspection_candidate() is None
            assert execution.capability.retreat_candidate() is None
            action = execution.action
            for meter in ("StepOpen", "ReturnMargin"):
                direct = Skill("MOVE", "MOVE", meter, "step:2")
                assert (await action.run(direct, execution._ref())).reason == "STALE_BINDING"
            for kwargs in ({}, {"inspection_current": lambda: True},
                           {"inspection_current": lambda: True, "retreat": True}):
                denied = await body.operate("MOVE", "step:2", execution._ref(), **kwargs)
                assert denied.reason == "STALE_TARGET"
            denied = await action.run(Skill("MOVE", "MOVE", "StepOpen", child.target),
                                      execution._ref(), inspection_current=lambda: True, retreat=True)
            assert denied.reason == "STALE_BINDING"
            assert not child.sent and not rows(journal.path)
            ref = execution._ref()
            result = await action.run(Skill("MOVE", "MOVE", "StepOpen", child.target), ref)
            assert (result.outcome, result.reason) == ("SUCCESS", "DESTINATION_ARRIVED")
            assert child.sent == ["start", "stop"] and len(child.next_reads) == 1
            assert journal.ready() and len(rows(journal.path)) == 1
            assert p.body_frame.walk is None
            # An old receipt does not reopen the old route token.
            child.site = child.offer(2)
            child.emit("move")
            await p.wait_through(child.seq)
            assert walk_grant(p) is None
            # A fresh independently observed route token is still not a short step.
            child.site = child.offer(child.seq + 1)
            child.emit("move")
            await p.wait_through(child.seq)
            assert p.body_frame.walk.route_only and walk_grant(p) == child.seq
            assert adjacent_target(p) is None
            denied = await body.operate("MOVE", f"step:{child.seq}", execution._ref())
            assert denied.reason == "STALE_TARGET"
            assert child.sent == ["start", "stop"]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


@pytest.mark.parametrize("idle", (None, 2.0))
def test_nonadaptive_or_explicit_idle_has_no_short_candidate_from_route_only(
    tmp_path, monkeypatch, idle,
):
    root, journal, child = setup_trial(tmp_path, monkeypatch, "frontier")

    async def scenario():
        body = LiveBody(CONFIG_WITH_LOOK, journal=journal, operations=frozenset({"LOOK", "MOVE"}))
        stop, worker, session = await started(
            root, WaitBackend(), body, explore_regions=idle is not None, idle_explore_seconds=idle,
        )
        try:
            cap, p = session.execution.capability, session.perception
            assert not cap.frontier and p.body_frame.walk.route_only
            assert walk_grant(p) == 2 and adjacent_target(p) is None
            assert not any(c.skill.operation == "MOVE" for c in cap.candidates(goal_limit=None))
            assert not rows(journal.path) and not child.sent
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


def test_forced_observation_withdraws_route_only_and_stale_source_cannot_move(tmp_path, monkeypatch):
    root, journal, child = setup_trial(tmp_path, monkeypatch, "frontier")

    async def scenario():
        body = LiveBody(CONFIG_WITH_LOOK, journal=journal, operations=frozenset({"LOOK", "MOVE"}))
        stop, worker, session = await started(root, WaitBackend(), body, explore_regions=True)
        try:
            p = session.perception
            assert walk_grant(p) == 2
            child.emit("forcedMove")
            await p.wait_through(child.seq)
            assert walk_grant(p) is None
            child.site = child.offer(2)
            child.emit("move")
            await p.wait_through(child.seq)
            assert walk_grant(p) is None
            result = await body.operate("MOVE", TARGET, session.execution._ref())
            assert result.reason == "STALE_TARGET"
            assert not rows(journal.path) and not child.sent
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


def test_route_only_revalidation_before_start_withdraws_legacy_direct_authority(tmp_path, monkeypatch):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "Explore.", []))

    class ChangesBefore(RoutedFrontierChild):
        async def send_observe(self, key, **kwargs):
            if key.endswith(":before"):
                self.site["walk"]["route_only"] = True
            await super().send_observe(key, **kwargs)

    child = ChangesBefore(journal, 15.5, 1.5, 1)

    async def launch(*_args, **_kwargs):
        return child
    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)

    async def scenario():
        body = LiveBody(CONFIG_WITH_LOOK, journal=journal, operations=frozenset({"LOOK", "MOVE"}))
        stop, worker, session = await started(root, WaitBackend(), body)
        try:
            assert adjacent_target(session.perception) == "step:2"
            result = await body.operate("MOVE", "step:2", session.execution._ref())
            assert result.reason == "STALE_TARGET"
            assert not child.sent and not rows(journal.path)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())



def test_route_only_suppresses_retreat_even_when_legacy_direction_looks_safe(tmp_path, monkeypatch):
    root, journal, child = setup_trial(tmp_path, monkeypatch, "frontier")

    async def scenario():
        body = LiveBody(CONFIG_WITH_LOOK, journal=journal, operations=frozenset({"LOOK", "MOVE"}))
        stop, worker, session = await started(root, WaitBackend(), body, explore_regions=True)
        try:
            p = session.perception
            child.seq += 1
            child.site = child.offer(child.seq)
            row = incoming(child.seq, site=child.site, z=child.z)
            snap = row["snapshot"]
            snap["nearby_entities"] = [
                dict(id=21, name="creeper", type="hostile", distance=2.0,
                     position=dict(x=.5, y=64, z=child.z - 2)),
            ]
            snap["nearby_entities_coverage"]["candidate_count"] = 1
            native = parse(row)
            assert v02_live._retreat_clearance(native.snapshot, native.snapshot.footing)
            child.inbox.put_nowait(native)
            await p.wait_through(child.seq)
            assert p.get("Threat").state.value == 1
            assert p.body_frame.walk.route_only and not p.body_frame.walk.retreat_clearance
            assert session.execution.capability.retreat_candidate() is None
            result = await body.operate_retreat(f"step:{child.seq}", session.execution._ref(), lambda: True)
            assert result.reason == "STALE_TARGET"
            assert not rows(journal.path) and not child.sent
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())
