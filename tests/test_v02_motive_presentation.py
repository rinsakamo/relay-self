"""Finite ordinary presentation fairness never supplies Body authority."""
from dataclasses import replace
from types import SimpleNamespace

from relay_v02.decision import (
    AREA_GOAL,
    HUNGER_GOAL,
    RECOVERY_GOAL,
    Candidate,
    Capability,
    Context,
    Schema,
    Skill,
    fit_select_view,
    walk_grant,
)
from relay_v02.perception import Perception, State
from relay_v02.state import Continuity, Soul, Understanding
from relay_v02.walk import MoveIntentDirection
from test_v02_move_intent_cognition import frame


def test_ordinary_l1_acknowledged_motives_rotate_with_live_unknown_directions():
    p = Perception("self", "session")
    c = Capability(p, SimpleNamespace(classified=lambda key: ("bread",) if key == "Food" else (),
                                     classify=lambda key: "Food" if key == "bread" else None),
                   explore_regions=True, frontier_supported=True)
    c.operations = frozenset({"MOVE", "EAT", "REST", "ACQUIRE"})
    c.move_intent_supported = True
    sc = c.exploration = Schema(c.replace, frontier=True)
    p.subscribe(sc.rules, sc.observe)
    p.subscribe_frames(sc.observe_surroundings)
    ctx = Context(SimpleNamespace(soul=Soul("Explore."), continuity=Continuity(),
                                  understanding=Understanding.initial(())), c)
    directions = tuple(MoveIntentDirection(k, v, "UNKNOWN", "FOOT_CLEARANCE", ch * 64)
                       for k, v, ch in (("forward", (0., 1.), "a"), ("left", (-1., 0.), "b"),
                                        ("right", (1., 0.), "c"), ("back", (0., -1.), "d")))
    def publish(seq, ds=directions, *, scope=("minecraft:overworld", 1)):
        row = frame(seq, scope=scope)
        row = replace(row, move_intent_directions=ds, percepts=row.percepts + (
            State("BodyHealth", 10), State("BodyHunger", 18), State("Inventory", 3, "bread"),
            State("Resting", 0), State("Sleeping", 0)))
        assert p.receive(row)
        c.observe_food_reserve()
        c.refresh_target_need()
        c.refresh_area()
    publish(1)
    raw = tuple(c.candidates(goal_limit=None, all_motives=True))
    assert len([x for x in raw if x.move_intent]) == 4
    first = ctx.compile(4096)[1]
    assert {x.goal_id for x in first.values() if x} == {HUNGER_GOAL, RECOVERY_GOAL}
    # A compile/preview without an actual answer cannot spend its opportunity.
    assert ctx.presentable() == tuple(x for x in first.values() if x)
    opening = ctx.motive_presentation(first)
    assert ctx.acknowledge_motive_presentation(opening)
    second = ctx.compile(4096)[1]
    assert len([x for x in second.values() if x and x.move_intent]) == 4
    assert max(x.score for x in second.values() if x) == max(x.score for x in first.values() if x)
    assert AREA_GOAL in c.goals and walk_grant(p) is None
    # Real authority and stale premise constraints still apply.
    ctx.blocked = lambda op: op == "MOVE"
    assert not any(x.move_intent for x in ctx.presentable())
    ctx.blocked = lambda op: False
    assert ctx.note_defer(ctx.deferred_offer(second))
    assert not any(x.move_intent for x in ctx.presentable())
    changed = (replace(directions[0], evidence_key="e" * 64), *directions[1:])
    publish(2, changed)
    assert [x.move_intent for x in ctx.presentable() if x.move_intent] == [changed[0]]
    publish(3, tuple(replace(d, status="BLOCKED", reason="SUPPORT") for d in changed))
    assert not any(x.move_intent for x in ctx.presentable())
    publish(4, scope=("minecraft:overworld", 2))
    assert not ctx.acknowledge_motive_presentation(opening)
    assert {x.goal_id for x in ctx.presentable()} == {HUNGER_GOAL, RECOVERY_GOAL}


def test_single_fitted_slot_with_same_goal_can_show_unpresented_binding():
    choices = (Candidate(Skill("MOVE", "MOVE", "StepOpen", "first"), AREA_GOAL, .7),
               Candidate(Skill("MOVE", "MOVE", "StepOpen", "second"), AREA_GOAL, .6))
    body = dict(current={"stationary": 1}, soul="Explore.", profile="DECISION",
                goals=[dict(goal_id=AREA_GOAL, description="Explore.")],
                active=[], recent=[], understanding=[])
    for limit in range(250, 1100):
        view, options = fit_select_view(body, choices, limit, ranked=(AREA_GOAL,))
        if view and tuple(options.values()) == (choices[0], None):
            other, fit = fit_select_view(body, choices, limit + 1, ranked=(AREA_GOAL,),
                                         previously_presented=(0,))
            if other and tuple(fit.values()) == (choices[1], None):
                break
    else:
        raise AssertionError("no finite one-alternative budget")
