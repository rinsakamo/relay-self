"""Typed Context qualification is an observed release, never a fallback action."""
import asyncio
from types import SimpleNamespace

import pytest

from relay_v02.decision import AREA_GOAL, Context, trace, walk_grant
from relay_v02.state import Continuity, Soul, Understanding
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import started
from test_v02_c_walk_runtime import Trace
from test_v02_move_intent_cognition import frame, publish, setup
from test_v02_move_intent_freshness_runtime import UnknownRoutes


def context(cap):
    return Context(SimpleNamespace(soul=Soul("Explore."), continuity=Continuity(),
                                   understanding=Understanding.initial(())), cap)


@pytest.mark.parametrize("reason", ["REFLEX_PRIORITY_PENDING", "REFLEX_PRIORITY_ACTIVE",
    "REFLEX_PRIORITY_RESERVED", "PHYSICAL_AUTHORITY_HELD", "OPERATION_BUSY", "SERIALIZED_BODY_ACTIVE"])
def test_typed_gate_reason_and_observed_release_without_material_change(monkeypatch, reason):
    p, cap = setup()
    ctx = context(cap)
    gate = reason
    ctx.block_reason = lambda op: gate if op == "MOVE" else None
    emitted = []
    monkeypatch.setattr(trace, "active", lambda: True)
    monkeypatch.setattr(trace, "emit", lambda event, **detail: emitted.append((event, detail)))
    publish(p, cap, frame(1))
    assert ctx.observe_body_opportunities(ctx.decision_choices) == ((), False)
    assert ctx.compile(4096) is None
    options = next(data for name, data in reversed(emitted) if name == "capability.options")
    assert {row["reason"] for row in options["exclusions"]} == {reason}
    for i in range(2, 5):
        publish(p, cap, frame(i))
        assert ctx.observe_body_opportunities(ctx.decision_choices) is None
    assert AREA_GOAL in cap.goals and walk_grant(p) is None
    gate = None  # exact current owner predicate reports release
    publish(p, cap, frame(5))
    choices, opened = ctx.observe_body_opportunities(ctx.decision_choices)
    assert opened and len(choices) == 1 and choices[0].move_intent is not None
    assert walk_grant(p) is None
    publish(p, cap, frame(6))
    assert ctx.observe_body_opportunities(ctx.decision_choices) is None


def test_explicit_defer_survives_local_gate_but_not_genuinely_new_evidence():
    p, cap = setup()
    ctx = context(cap)
    gate = None
    ctx.block_reason = lambda op: gate if op == "MOVE" else None
    publish(p, cap, frame(1))
    ctx.observe_body_opportunities(ctx.decision_choices)
    options = ctx.compile(4096)[1]
    assert ctx.note_defer(ctx.deferred_offer(options))
    ctx.observe_body_opportunities(ctx.decision_choices, refresh=True)
    assert not ctx.presentable()
    gate = "REFLEX_PRIORITY_PENDING"
    publish(p, cap, frame(2))
    assert ctx.observe_body_opportunities(ctx.decision_choices) == ((), False)
    gate = None
    publish(p, cap, frame(3))
    assert ctx.observe_body_opportunities(ctx.decision_choices) == ((), False)
    publish(p, cap, frame(4, digest="b"))
    choices, opened = ctx.observe_body_opportunities(ctx.decision_choices)
    assert opened and choices[0].move_intent.evidence_key == "b" * 64


def test_active_binding_release_is_distinct_from_global_owner():
    p, cap = setup()
    ctx = context(cap)
    publish(p, cap, frame(1))
    target = next(c.skill.target for c in cap.candidates(goal_limit=None) if c.move_intent)
    active = [{"operation":"MOVE", "target":target, "skill_id":"MOVE", "run_id":"one"}]
    ctx.active = lambda: active
    assert ctx.observe_body_opportunities(ctx.decision_choices) == ((), False)
    active[0]["run_id"] = "two"
    publish(p, cap, frame(2))
    assert ctx.observe_body_opportunities(ctx.decision_choices) is None
    active.clear()
    publish(p, cap, frame(3))
    choices, opened = ctx.observe_body_opportunities(ctx.decision_choices)
    assert opened and choices[0].move_intent is not None
    assert walk_grant(p) is None


def test_owner_release_does_not_mint_unknown_or_blocked_direction():
    p, cap = setup()
    ctx = context(cap)
    gate = True
    ctx.block_reason = lambda _: "PHYSICAL_AUTHORITY_HELD" if gate else None
    publish(p, cap, frame(1, status="BLOCKED"))
    assert ctx.observe_body_opportunities(ctx.decision_choices) == ((), False)
    gate = False
    publish(p, cap, frame(2, status="BLOCKED"))
    assert ctx.observe_body_opportunities(ctx.decision_choices) == ((), False)
    assert not ctx.presentable() and walk_grant(p) is None


def test_runtime_observes_confirmed_owner_release_once_and_does_not_override_defer(tmp_path):
    async def case():
        world, backend = UnknownRoutes("TERRAIN_UNKNOWN", 1), Trace()
        world.physical_authority_held = True
        root = tmp_path / "self"
        create(root, "探索する。", [])
        stop, worker, session = await started(root, backend, world, explore_regions=True)
        try:
            ctx = session.execution.cognition.context
            ctx.block_reason = session.execution.selection_block_reason
            for _ in range(4):
                await session.perception.wait_through(world.publish())
            await asyncio.sleep(.02)
            assert not backend.prompts and not world.reads
            world.physical_authority_held = False
            await session.perception.wait_through(world.publish())
            await until(lambda: session.execution.defers == 1)
            assert len(backend.prompts) == 1 and not world.reads
            world.physical_authority_held = True
            await session.perception.wait_through(world.publish())
            world.physical_authority_held = False
            await session.perception.wait_through(world.publish())
            await asyncio.sleep(.02)
            assert len(backend.prompts) == 1 and not world.reads
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(case())


def test_held_physical_route_retains_independently_qualified_question():
    from dataclasses import replace

    from relay_v02.decision import ROUTE_REVIEW_GOAL
    from relay_v02.route_construction import RouteObstruction
    from test_v02_move_intent_cognition import SCOPE

    p, cap = setup()
    cap.question_enabled = True
    ctx = context(cap)
    ctx.block_reason = lambda op: "PHYSICAL_AUTHORITY_HELD" if op == "MOVE" else None
    row = frame(1)
    route = RouteObstruction(SCOPE, (0, 64, 0), 1, reason="ROUTE_UNKNOWN",
                             next_walk="UNKNOWN", directions=row.move_intent_directions)
    publish(p, cap, replace(row, route_obstruction=route))
    assert cap.refresh_route_construction()
    choices = ctx.presentable()
    assert any(c.goal_id == ROUTE_REVIEW_GOAL and c.skill.operation == "THINK" for c in choices)
    assert all(c.skill.operation != "MOVE" for c in choices)
    assert AREA_GOAL in cap.goals
