"""The L1 heading choice is not a physical grant (CPU only)."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace

from relay_v02.decision import AREA_GOAL, Capability, Goal, walk_grant
from relay_v02.execution import Action, Result
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, Perception, State
from relay_v02.plugins import Receipt, Ref
from relay_v02.walk import FrontierDirection, MoveIntentDirection, WalkView, frontier_target

SCOPE = ("minecraft:overworld", 1)
REF = Ref("self", "session", "run", "request")


def frame(seq, *, digest="a", status="UNKNOWN", actual=False, scope=SCOPE):
    return Frame("self", "session", seq, seq,
                 (State("Threat", 0), State("Stationary", 1), State("HandReady", 1),
                  State("NearbyReady", 1), State("PositionX", 0), State("PositionY", 64),
                  State("PositionZ", 0), State("StepOpen", 1 if actual else None),
                  State("StepTarget", seq if actual else None), State("AtStep", 0 if actual else None)),
                 observed_objects=ObservedObjects(*scope, (ObservedBlock(1,63,0,"stone"),), ()),
                 subject_origin=(.5, 64., .5), subject_scope=scope,
                 nearby_subjects=(), nearby_subjects_complete=True, nearby_subjects_range=16,
                 move_intent_directions=() if actual else (MoveIntentDirection(
                     "left", (1., 0.), status, "TERRAIN_UNKNOWN" if status == "UNKNOWN" else "SUPPORT", digest*64),),
                 walk=WalkView("left", origin_xz=(.5,.5), direction_xz=(1.,0.),
                               frontiers=(FrontierDirection("left", (1.,0.)),),
                               frontiers_checked=True) if actual else None)


def setup():
    p = Perception("self", "session")
    cap = Capability(p, SimpleNamespace(classified=lambda _: (), classify=lambda _: None),
                     explore_regions=True, frontier_supported=True)
    cap.operations = frozenset({"MOVE"})
    cap.move_intent_supported = True
    cap.replace(Goal(AREA_GOAL, .7, "explore", 1))
    return p, cap


def offers(cap):
    return tuple(c for c in cap.candidates(goal_limit=None) if c.move_intent is not None)


def publish(p, cap, row):
    assert p.receive(row)
    cap.refresh_area()


def test_static_unknown_is_intent_once_not_grant_then_new_evidence_eligible():
    p, cap = setup()
    publish(p, cap, frame(1))
    candidate, = offers(cap)
    assert candidate.view()["exploration_move"]["first_step"] == "UNCONFIRMED"
    assert walk_grant(p) is None
    assert cap.admit_move_intent(candidate)
    for i in range(2, 2091):
        publish(p, cap, frame(i))
        assert not offers(cap)
    publish(p, cap, frame(2091, digest="b", status="BLOCKED"))
    assert not offers(cap)
    publish(p, cap, frame(2092, digest="b"))
    assert offers(cap)
    publish(p, cap, frame(2093, actual=True))
    assert not offers(cap)
    assert walk_grant(p) == 2093
    assert any(c.frontier is not None for c in cap.candidates(goal_limit=None))


def test_read_only_resolution_requires_fresh_same_heading_authority():
    async def case():
        p, cap = setup()
        publish(p, cap, frame(1))
        candidate, = offers(cap)
        assert cap.admit_move_intent(candidate)

        async def refuse(target, ref):
            assert target == candidate.skill.target
            return Receipt(ref, None, "MOVE_INTENT_TERRAIN_UNKNOWN")

        out = await Action(SimpleNamespace(resolve_move_intent=refuse), cap).resolve_move_intent(
            candidate, REF, current=lambda: cap.move_intent_current_scope(candidate))
        assert out == Result(REF, None, "MOVE_INTENT_TERRAIN_UNKNOWN", 1)
        assert walk_grant(p) is None

        async def fresh(target, ref):
            assert target == candidate.skill.target
            publish(p, cap, frame(2, actual=True))
            return frontier_target(2, "left")

        out = await Action(SimpleNamespace(resolve_move_intent=fresh), cap).resolve_move_intent(
            candidate, REF, current=lambda: cap.move_intent_current_scope(candidate))
        assert out.frontier is not None
        assert out.skill.target == frontier_target(2, "left")
        assert out.move_intent is None

    asyncio.run(case())


def test_pending_intent_is_bounded_by_current_direction_and_new_material():
    p, cap = setup()
    for i in range(1, 71):
        row = frame(i)
        direction, = row.move_intent_directions
        publish(p, cap, replace(row, move_intent_directions=(
            replace(direction, evidence_key=f"{i:064x}"),
        )))
        intent, = offers(cap)
        assert cap.admit_move_intent(intent)
        assert not offers(cap)
    assert len(cap._pending_move_intents) == 1
    row = frame(71)
    direction, = row.move_intent_directions
    publish(p, cap, replace(row, move_intent_directions=(
        replace(direction, evidence_key=f"{70:064x}"),
    )))
    assert not offers(cap)


def test_independent_unknown_direction_is_not_dropped_when_another_frontier_exists():
    p, cap = setup()
    actual = frame(1, actual=True)
    unknown = MoveIntentDirection("forward", (0., 1.), "UNKNOWN", "TERRAIN_UNKNOWN", "d"*64)
    publish(p, cap, replace(actual, move_intent_directions=(unknown,)))
    assert walk_grant(p) == 1
    choices = cap.candidates(goal_limit=None)
    assert any(c.frontier is not None and c.frontier.control == "left" for c in choices)
    candidate, = offers(cap)
    assert candidate.move_intent == unknown
    assert cap.admit_move_intent(candidate)
    assert not offers(cap)
    assert any(c.frontier is not None for c in cap.candidates(goal_limit=None))


def test_route_review_stable_under_exact_vector_jitter_with_same_semantic_key():
    from relay_v02.decision import ROUTE_REVIEW_GOAL
    from relay_v02.route_construction import RouteObstruction

    p, cap = setup()
    cap.question_enabled = True
    row = frame(1)
    direction, = row.move_intent_directions
    route = RouteObstruction(SCOPE, (0, 64, 0), 1, reason="ROUTE_UNKNOWN",
                             next_walk="UNKNOWN", directions=(direction,))
    publish(p, cap, replace(row, route_obstruction=route))
    assert cap.refresh_route_construction()
    question = cap.curiosity_question(ROUTE_REVIEW_GOAL)
    assert question is not None
    cap.finish_question(question)
    for seq in range(2, 18):
        jittered = replace(direction, direction_xz=(1., seq/1e10))
        same_meaning = replace(route, sequence=seq, directions=(jittered,))
        publish(p, cap, replace(frame(seq), route_obstruction=same_meaning,
                                move_intent_directions=(jittered,)))
        assert same_meaning.meaning == route.meaning
        assert not cap.refresh_route_construction()
        assert cap.curiosity_question(ROUTE_REVIEW_GOAL) is None
    changed = replace(direction, evidence_key="b"*64)
    updated = replace(route, sequence=18, directions=(changed,))
    publish(p, cap, replace(frame(18), route_obstruction=updated, move_intent_directions=(changed,)))
    assert cap.refresh_route_construction()
    assert cap.curiosity_question(ROUTE_REVIEW_GOAL) is not None


def test_mixed_new_material_direction_wakes_normal_context_without_timer():
    from relay_v02.decision import Context
    from relay_v02.state import Continuity, Soul, Understanding

    p, cap = setup()
    ctx = Context(SimpleNamespace(soul=Soul("Explore."), continuity=Continuity(),
                                  understanding=Understanding.initial(())), cap)

    def keys(choices):
        return tuple((c.goal_id, c.skill.target.split(":")[0], c.move_intent.target if c.move_intent else None)
                     for c in choices)

    publish(p, cap, frame(1, actual=True))
    assert ctx.observe_body_opportunities(keys) is not None
    direction = MoveIntentDirection("forward", (0., 1.), "UNKNOWN", "TERRAIN_UNKNOWN", "d"*64)
    publish(p, cap, replace(frame(2, actual=True), move_intent_directions=(direction,)))
    result = ctx.observe_body_opportunities(keys)
    assert result is not None and result[1]
    publish(p, cap, replace(frame(3, actual=True), move_intent_directions=(
        replace(direction, direction_xz=(1e-10, 1.)),
    )))
    assert ctx.observe_body_opportunities(keys) is None


def test_pose_only_can_offer_intent_without_relaxing_normal_motive_scope():
    p, cap = setup()
    publish(p, cap, replace(frame(1), observed_objects=None))
    assert cap.motive_scope() is None
    assert len(offers(cap)) == 1
    assert walk_grant(p) is None


def test_danger_is_l1_choice_not_ordinary_route_veto():
    from relay_v02.decision import THREAT_GOAL, Context, Schema
    from relay_v02.perception import NearbySubject
    from relay_v02.state import Continuity, Soul, Understanding

    p, cap = setup()
    cap.exploration = Schema(cap.replace, frontier=True, danger_known=lambda _, hint: hint)
    p.subscribe_frames(cap.exploration.observe_surroundings)
    ctx = Context(SimpleNamespace(soul=Soul("Explore."), continuity=Continuity(),
                                  understanding=Understanding.initial(())), cap)
    subject = NearbySubject(7,1,"zombie",(-4.,0.,0.),True)
    def threat(row):
        return replace(row, nearby_subjects=(subject,),
                       percepts=tuple(replace(s,value=1) if s.type == "Threat" else s for s in row.percepts))
    publish(p, cap, threat(frame(1)))
    candidates = cap.candidates(goal_limit=None, all_motives=True)
    intents = [c for c in candidates if c.move_intent is not None]
    assert {c.goal_id for c in intents} == {AREA_GOAL, THREAT_GOAL}
    retreat = next(c for c in intents if c.goal_id == THREAT_GOAL)
    assert retreat.retreat_scope[1] == (7,1,"zombie")
    assert retreat.view()["exploration_move"]["first_step"] == "UNCONFIRMED"
    assert walk_grant(p) is None
    assert any(c.move_intent is not None for c in ctx.presentable())
    assert cap.admit_move_intent(retreat)
    assert cap.move_intent_current_scope(retreat)
    # Exact resolved grant must still exist and face a non-inward direction.
    publish(p, cap, threat(frame(2, actual=True)))
    assert any(c.goal_id == AREA_GOAL and c.frontier is not None for c in cap.candidates(goal_limit=None))
    assert any(c.goal_id == THREAT_GOAL and c.frontier is not None for c in cap.candidates(goal_limit=None))


def test_selected_read_only_intent_rejects_new_danger_at_same_pose():
    from relay_v02.decision import Schema
    from relay_v02.perception import NearbySubject

    p, cap = setup()
    cap.exploration = Schema(cap.replace, frontier=True, danger_known=lambda _,hint:hint)
    p.subscribe_frames(cap.exploration.observe_surroundings)
    publish(p, cap, frame(1))
    chosen, = offers(cap)
    assert cap.admit_move_intent(chosen)
    publish(p, cap, replace(frame(2), nearby_subjects=(NearbySubject(7,2,"zombie",(1.,0.,0.),True),)))
    assert cap.threat_active()
    assert not cap.move_intent_current_scope(chosen)
    assert walk_grant(p) is None


def test_retreat_intent_rebind_keeps_original_danger_when_nearest_changes():
    from relay_v02.decision import THREAT_GOAL, Schema
    from relay_v02.perception import NearbySubject

    async def scenario():
        p, cap = setup()
        cap.exploration = Schema(cap.replace, frontier=True, danger_known=lambda _, hint: hint)
        p.subscribe_frames(cap.exploration.observe_surroundings)
        a = NearbySubject(7, 1, "zombie", (-4.,0.,0.), True)
        b = NearbySubject(8, 1, "zombie", (-6.,0.,0.), True)

        def danger(row, subjects):
            return replace(row, nearby_subjects=subjects,
                           percepts=tuple(replace(s, value=1) if s.type == "Threat" else s for s in row.percepts))

        publish(p, cap, danger(frame(1), (a,b)))
        candidate = next(c for c in offers(cap) if c.goal_id == THREAT_GOAL)
        assert candidate.retreat_scope[1] == (7,1,"zombie") and cap.admit_move_intent(candidate)

        async def fresh(target, ref):
            assert target == candidate.skill.target
            # Same independently observed danger identities; another has
            # become nearer, but the exact selected direction remains non-inward
            # relative to both. Do not silently change the selected subject.
            nearer = replace(b, relative_position=(-3.,0.,0.))
            publish(p, cap, danger(frame(2, actual=True), (a,nearer)))
            assert next(cap.retreat_candidates()).retreat_scope[1] == (8,1,"zombie")
            return frontier_target(2,"left")

        result = await Action(SimpleNamespace(resolve_move_intent=fresh), cap).resolve_move_intent(
            candidate, REF, current=lambda: cap.move_intent_current_scope(candidate))
        assert result.frontier is not None and result.move_intent is None
        assert result.retreat_scope == candidate.retreat_scope
        assert result.retreat_heading == candidate.retreat_heading

    asyncio.run(scenario())


def test_anonymous_intent_screen_discloses_gates_without_repeated_events(monkeypatch):
    from relay_v02.decision import Context, trace
    from relay_v02.state import Continuity, Soul, Understanding

    p, cap = setup()
    ctx = Context(SimpleNamespace(soul=Soul("Explore."), continuity=Continuity(),
                                  understanding=Understanding.initial(())), cap)
    emitted = []
    monkeypatch.setattr(trace, "active", lambda: True)
    monkeypatch.setattr(trace, "emit", lambda event, **detail:
                        emitted.append(detail) if event == "context.move_intent_screen" else None)
    publish(p,cap,frame(1))
    ctx.observe_body_opportunities(ctx.decision_choices)
    assert len(emitted) == 1 and emitted[-1]["intent_presentable"] == 1
    assert emitted[-1]["unknown"] == 1 and emitted[-1]["scoped"]
    publish(p,cap,frame(2))
    ctx.observe_body_opportunities(ctx.decision_choices)
    assert len(emitted) == 1  # no time/sequence-only spam
    ctx.blocked = lambda op: op == "MOVE"
    publish(p,cap,frame(3))
    ctx.observe_body_opportunities(ctx.decision_choices, authority_held=True)
    assert len(emitted) == 2 and emitted[-1]["intent_presentable"] == 0
    assert emitted[-1]["authority_held"] and emitted[-1]["move_blocked"]
    assert not {"subject", "actor", "target", "coordinates", "evidence"}.intersection(emitted[-1])


def test_deferred_retreat_intent_is_not_a_deferred_physical_grant():
    from relay_v02.decision import THREAT_GOAL, Context, Schema
    from relay_v02.perception import NearbySubject
    from relay_v02.state import Continuity, Soul, Understanding

    p, cap = setup()
    cap.exploration = Schema(cap.replace, frontier=True, danger_known=lambda _, hint: hint)
    p.subscribe_frames(cap.exploration.observe_surroundings)
    ctx = Context(SimpleNamespace(soul=Soul("Explore."), continuity=Continuity(),
                                  understanding=Understanding.initial(())), cap)
    subject = NearbySubject(7, 1, "zombie", (-4., 0., 0.), True)

    def feed(row):
        row = replace(row, nearby_subjects=(subject,),
                      percepts=tuple(replace(s, value=1) if s.type == "Threat" else s
                                     for s in row.percepts))
        publish(p, cap, row)

    def defer_current():
        compiled = ctx.compile(4096)
        assert compiled is not None
        _, options, _ = compiled
        retreat = next(c for c in options.values() if c is not None and c.goal_id == THREAT_GOAL)
        assert retreat.move_intent is not None and walk_grant(p) is None
        assert ctx.note_defer(ctx.deferred_offer(options))
        return retreat

    feed(frame(1))
    first = defer_current()
    # Same semantic evidence and tiny vector jitter is still the same
    # intentionally deferred read-only question, no renewed inference.
    for seq in range(2, 6):
        row = frame(seq)
        direction, = row.move_intent_directions
        feed(replace(row, move_intent_directions=(
            replace(direction, direction_xz=(1., seq / 1e10)),
        )))
        assert not ctx.presentable()

    # A new material observation is a real new candidate. The heading alone
    # is not the same decision opportunity as the previously deferred intent.
    feed(frame(6, digest="b"))
    second = defer_current()
    assert second.skill.target != first.skill.target
    assert second.retreat_heading == first.retreat_heading
    assert second.retreat_scope == first.retreat_scope
    assert not ctx.presentable()

    # A real current grant to the same direction is not the probe which was
    # deferred: L1 can now choose a physically qualified retreat.
    feed(frame(7, actual=True))
    assert walk_grant(p) == 7
    current = next(c for c in ctx.presentable() if c.goal_id == THREAT_GOAL)
    assert current.move_intent is None and current.frontier is not None
    assert current.skill.target == frontier_target(7, "left")
    assert current.retreat_scope == first.retreat_scope
    assert current.retreat_heading == first.retreat_heading


def test_deferred_retreat_intent_fresh_grant_without_intermediate_digest_change():
    from relay_v02.decision import THREAT_GOAL, Context, Schema
    from relay_v02.perception import NearbySubject
    from relay_v02.state import Continuity, Soul, Understanding

    p, cap = setup()
    cap.exploration = Schema(cap.replace, frontier=True, danger_known=lambda _, hint: hint)
    p.subscribe_frames(cap.exploration.observe_surroundings)
    ctx = Context(SimpleNamespace(soul=Soul("Explore."), continuity=Continuity(),
                                  understanding=Understanding.initial(())), cap)
    subject = NearbySubject(7, 1, "zombie", (-4., 0., 0.), True)

    def feed(row):
        publish(p, cap, replace(row, nearby_subjects=(subject,),
                                percepts=tuple(replace(s, value=1) if s.type == "Threat" else s
                                               for s in row.percepts)))

    feed(frame(1))
    ctx.observe_body_opportunities(ctx.decision_choices)
    _, options, _ = ctx.compile(4096)
    unknown = next(c for c in options.values() if c is not None and c.goal_id == THREAT_GOAL)
    assert unknown.move_intent is not None and walk_grant(p) is None
    assert ctx.note_defer(ctx.deferred_offer(options))
    ctx.observe_body_opportunities(ctx.decision_choices, refresh=True)
    assert not ctx.presentable()
    feed(frame(2, actual=True))
    assert walk_grant(p) == 2
    rows, opened = ctx.observe_body_opportunities(ctx.decision_choices)
    qualified = next(c for c in rows if c.goal_id == THREAT_GOAL)
    assert opened
    assert qualified.move_intent is None and qualified.frontier is not None
    assert qualified.retreat_scope == unknown.retreat_scope
    assert qualified.retreat_heading == unknown.retreat_heading



def test_recheck_diagnostics_distinguish_intent_from_physical_grant():
    from relay_v02.execution import Execution

    p, cap = setup()
    diagnostic = SimpleNamespace(capability=cap, selection_block_reason=lambda _: None)
    publish(p, cap, frame(1))
    intent, = offers(cap)
    # Material evidence changed while pose/scope remains current. The previous
    # intent is no longer admitted; a missing walking grant is not its cause.
    publish(p, cap, frame(2, digest="b"))
    assert not cap.current_move_intent(intent) and walk_grant(p) is None
    assert Execution.move_recheck_reason(diagnostic, intent) == "CURRENT_INTENT_NOT_ADMISSIBLE"
    diagnostic.selection_block_reason = lambda _: "BLOCKED_OPERATION"
    assert Execution.move_recheck_reason(diagnostic, intent) == "BLOCKED_OPERATION"
    diagnostic.selection_block_reason = lambda _: None
    publish(p, cap, frame(3, scope=("minecraft:overworld", 2)))
    assert Execution.move_recheck_reason(diagnostic, intent) == "MOVE_INTENT_SCOPE_CHANGED"

    # An already qualified physical candidate can truly lose its prior grant.
    publish(p, cap, frame(4, actual=True))
    physical = next(c for c in cap.candidates(goal_limit=None) if c.frontier is not None)
    publish(p, cap, frame(5))
    assert Execution.move_recheck_reason(diagnostic, physical) == "WALK_GRANT_UNAVAILABLE"


def test_selected_escape_requalifies_grant_loss_as_current_read_only_and_back():
    from relay_v02.decision import THREAT_GOAL, Schema
    from relay_v02.execution import Execution
    from relay_v02.perception import NearbySubject

    p, cap = setup()
    cap.exploration = Schema(cap.replace, frontier=True, danger_known=lambda _, hint: hint)
    p.subscribe_frames(cap.exploration.observe_surroundings)
    subject = NearbySubject(7, 1, "zombie", (-4., 0., 0.), True)
    execution = Execution.__new__(Execution)
    execution.capability = cap
    execution.action = SimpleNamespace(world=SimpleNamespace(physical_authority_held=False))

    def feed(row, enemy=subject):
        publish(p, cap, replace(row, nearby_subjects=(enemy,),
            percepts=tuple(replace(s, value=1) if s.type == "Threat" else s for s in row.percepts)))

    feed(frame(1, actual=True))
    selected = next(c for c in cap.retreat_candidates() if c.goal_id == THREAT_GOAL)
    assert selected.frontier is not None and selected.skill.profile == "AUTOMATIC"
    feed(frame(2))
    # Old admission rejected this selected physical lane. New admission binds
    # the same scoped desire to a read-only current uncertainty, never a grant.
    assert execution.current_move(selected) is None
    current = execution.current_retreat_choice(selected)
    assert current is not None and current.move_intent is not None
    assert current.retreat_scope == selected.retreat_scope
    assert current.retreat_heading == selected.retreat_heading
    assert walk_grant(p) is None
    assert cap.admit_move_intent(current)
    # Consumed identical evidence cannot be requested again.
    assert execution.current_retreat_choice(selected) is None
    feed(frame(3, actual=True))
    renewed = execution.current_retreat_choice(current)
    assert renewed is not None and renewed.move_intent is None
    assert renewed.skill.target == frontier_target(3, "left")
    assert renewed.retreat_scope == selected.retreat_scope


def test_selected_escape_never_restores_blocked_changed_or_held_route():
    from relay_v02.decision import Schema
    from relay_v02.execution import Execution
    from relay_v02.perception import NearbySubject

    p, cap = setup()
    cap.exploration = Schema(cap.replace, frontier=True, danger_known=lambda _, hint: hint)
    p.subscribe_frames(cap.exploration.observe_surroundings)
    subject = NearbySubject(7, 1, "zombie", (-4., 0., 0.), True)
    execution = Execution.__new__(Execution)
    execution.capability = cap
    execution.action = SimpleNamespace(world=SimpleNamespace(physical_authority_held=False))

    def feed(row, enemy=subject):
        publish(p, cap, replace(row, nearby_subjects=(enemy,),
            percepts=tuple(replace(s, value=1) if s.type == "Threat" else s for s in row.percepts)))

    feed(frame(1, actual=True))
    selected = next(cap.retreat_candidates())
    feed(frame(2, status="BLOCKED"))
    assert execution.current_retreat_choice(selected) is None
    row = frame(3)
    direction, = row.move_intent_directions
    feed(replace(row, move_intent_directions=(replace(direction, direction_xz=(0.,1.)),)))
    assert execution.current_retreat_choice(selected) is None
    feed(frame(4), replace(subject, born_seq=4))
    assert execution.current_retreat_choice(selected) is None
    feed(frame(5, scope=("minecraft:overworld", 2)))
    assert execution.current_retreat_choice(selected) is None
    feed(frame(6))
    execution.action.world.physical_authority_held = True
    assert execution.current_retreat_choice(selected) is None


def test_selected_automatic_escape_does_not_rebind_as_direct_in_water_or_hold():
    from relay_v02.decision import THREAT_GOAL, Schema
    from relay_v02.execution import Execution
    from relay_v02.perception import NearbySubject

    p, cap = setup()
    cap.exploration = Schema(cap.replace, frontier=True, danger_known=lambda _, hint: hint)
    p.subscribe_frames(cap.exploration.observe_surroundings)
    subject = NearbySubject(7, 1, "zombie", (-4., 0., 0.), True)
    execution = Execution.__new__(Execution)
    execution.capability = cap
    world = SimpleNamespace(physical_authority_held=False)
    execution.action = SimpleNamespace(world=world)

    def feed(seq, water):
        row = frame(seq, actual=True)
        publish(p, cap, replace(row, nearby_subjects=(subject,),
            percepts=(*(replace(r, value=1) if r.type == "Threat" else r for r in row.percepts),
                      State("BodyInWater", water))))

    feed(1, 0)
    selected = next(c for c in cap.retreat_candidates() if c.goal_id == THREAT_GOAL)
    assert selected.skill.profile == "AUTOMATIC"
    feed(2, 0)
    world.physical_authority_held = True
    assert execution.current_retreat_choice(selected) is None
    world.physical_authority_held = False
    feed(3, 1)
    physical = execution.current_move(selected)
    assert physical is not None and physical.skill.profile == "DIRECT"
    assert execution.current_retreat_choice(selected) is None


def test_automatic_escape_admission_blocks_additional_body_writer_before_first_child():
    from relay_v02.decision import Skill, active_target
    from relay_v02.execution import Execution

    run = SimpleNamespace(action_started=False, intent_reading=False,
        reflex_pause=None, reflex_paused=False,
        detail={"run_id":"escape", "operation":"MOVE", "target":"frontier:1:left:16",
                "automatic_escape_scope": (("self","session",0,SCOPE),(7,1,"zombie"))})
    execution = Execution.__new__(Execution)
    execution.busy = {}
    execution.runs = {"escape": run}
    execution.action = SimpleNamespace(world=SimpleNamespace(serialized_operations={"MOVE", "ATTACK"}))
    execution.capability = SimpleNamespace(operations={"MOVE", "ATTACK", "THINK"})
    assert execution.selection_block_reason("MOVE") == "SERIALIZED_BODY_ACTIVE"
    assert execution.selection_block_reason("ATTACK") == "SERIALIZED_BODY_ACTIVE"
    assert execution.selection_block_reason("THINK") is None
    other = Skill("MOVE", "MOVE", "StepOpen", "frontier:2:left:16")
    assert active_target((run.detail,), other)
    assert not active_target((run.detail,), other, exclude_run_id="escape")
    execution.runs.clear()
    assert execution.selection_block_reason("MOVE") is None



def test_selected_unknown_escape_positive_grant_keeps_original_danger_when_nearest_changes():
    from relay_v02.decision import THREAT_GOAL, Schema
    from relay_v02.execution import Execution
    from relay_v02.perception import NearbySubject

    p, cap = setup()
    cap.exploration = Schema(cap.replace, frontier=True, danger_known=lambda _, hint: hint)
    p.subscribe_frames(cap.exploration.observe_surroundings)
    a = NearbySubject(7, 1, "zombie", (-4., 0., 0.), True)
    b = NearbySubject(8, 1, "zombie", (-6., 0., 0.), True)
    execution = Execution.__new__(Execution)
    execution.capability = cap
    execution.action = SimpleNamespace(world=SimpleNamespace(physical_authority_held=False))

    def feed(row, subjects):
        publish(p, cap, replace(row, nearby_subjects=subjects,
            percepts=tuple(replace(s, value=1) if s.type == "Threat" else s for s in row.percepts)))

    feed(frame(1), (a, b))
    selected = next(c for c in offers(cap) if c.goal_id == THREAT_GOAL)
    assert selected.retreat_scope[1] == (7, 1, "zombie")
    feed(frame(2, actual=True), (a, replace(b, relative_position=(-3., 0., 0.))))
    assert cap.retreat_scope()[1] == (8, 1, "zombie")
    qualified = execution.current_retreat_choice(selected)
    assert qualified is not None and qualified.move_intent is None
    assert qualified.retreat_scope == selected.retreat_scope
    assert qualified.skill.target == frontier_target(2, "left")


def test_exact_unknown_read_waits_for_new_material_not_a_confidence_crossing():
    p, cap = setup()
    start = 100_000
    publish(p, cap, replace(frame(1), observed_at=start))
    candidate, = offers(cap)
    assert cap.admit_move_intent(candidate)
    cap.finish_move_intent(candidate, "MOVE_INTENT_TERRAIN_UNKNOWN")
    # Age, backwards clocks and repeated observations are not new material.
    for seq, at in ((2, start-1), (3, start), (4, start+1000),
                    (5, start+60000), (6, start+6000000)):
        publish(p, cap, replace(frame(seq), observed_at=at))
        assert not offers(cap) and walk_grant(p) is None
    # Changed material creates a new read-only possibility, never a grant.
    publish(p, cap, replace(frame(7, digest="b"), observed_at=start+6000001))
    retry, = offers(cap)
    assert retry.skill.target != candidate.skill.target
    assert retry.view()["exploration_move"]["first_step"] == "UNCONFIRMED"
    assert cap.admit_move_intent(retry)
    cap.finish_move_intent(retry, "MOVE_INTENT_TERRAIN_UNKNOWN")
    # Positive blockage cannot be revived by age.
    publish(p, cap, replace(frame(8, status="BLOCKED"), observed_at=start+6000002))
    assert not offers(cap)
    # A subsequent independent positive observation is immediately eligible.
    publish(p, cap, replace(frame(9, actual=True), observed_at=start+6000003))
    assert walk_grant(p) == 9
    assert any(c.frontier is not None for c in cap.candidates(goal_limit=None))


def test_observed_material_change_wakes_normal_context_without_timer_or_physical_grant():
    from relay_v02.decision import Context
    from relay_v02.state import Continuity, Soul, Understanding

    p, cap = setup()
    ctx = Context(SimpleNamespace(soul=Soul("Explore."), continuity=Continuity(),
                                  understanding=Understanding.initial(())), cap)
    publish(p, cap, replace(frame(1), observed_at=1000))
    assert ctx.observe_body_opportunities(ctx.decision_choices) is not None
    candidate, = offers(cap)
    assert cap.admit_move_intent(candidate)
    publish(p, cap, replace(frame(2), observed_at=1001))
    close = ctx.observe_body_opportunities(ctx.decision_choices)
    assert close == ((), False)
    for seq, at in ((3, 20_000), (4, 60_999), (5, 61_000), (6, 600_000)):
        publish(p, cap, replace(frame(seq), observed_at=at))
        assert ctx.observe_body_opportunities(ctx.decision_choices) is None
    publish(p, cap, replace(frame(7, digest="b"), observed_at=600001))
    choices, opened = ctx.observe_body_opportunities(ctx.decision_choices)
    assert opened and len(choices) == 1 and choices[0].move_intent is not None
    assert walk_grant(p) is None
    options = ctx.compile(4096)[1]
    assert ctx.note_defer(ctx.deferred_offer(options))
    publish(p, cap, replace(frame(8, digest="b"), observed_at=600001+7500))
    assert not ctx.presentable()
    publish(p, cap, replace(frame(9, digest="b"), observed_at=600001+600000))
    assert not ctx.presentable()
    publish(p, cap, replace(frame(10, actual=True), observed_at=600002+600000))
    assert ctx.presentable() and walk_grant(p) == 10
