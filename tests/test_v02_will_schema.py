"""Will is a self-chosen purpose, never a physical action/authority or an extra planner."""
import json
from dataclasses import replace

import pytest

from relay_v02.decision import LONG_GOAL_REVIEW
from relay_v02.llama_think import question_payload
from relay_v02.long_goal import LongGoalBook, LongGoalCondition, LongGoalProposal
from relay_v02.memory import memory
from relay_v02.perception import Frame, State
from relay_v02.plugins import Ref
from relay_v02.state import Soul
from relay_v02.think import QuestionInput, parse_question
from relay_v02.will import WILL_GOAL, WillSchema
from test_v02_long_goal_candidate import setup

SCOPE = ("session", 0, "overworld", 1)
OTHER = ("session", 0, "other", 2)
LOG = LongGoalCondition("inventory", "oak_log", 3)
PLANK = LongGoalCondition("inventory", "oak_planks", 8)
REF = Ref("self", "session", "run", "request")


def frame(seq, hunger=20, *, health=20, stock=None):
    facts = [State("BodyHunger", hunger), State("BodyHealth", health)]
    if stock is not None:
        facts.append(State("Inventory", stock, "oak_log"))
    return Frame("self", "session", seq, seq, tuple(facts))


def wire(purpose, mode="PURPOSE", *, reason="自分の体験を振り返った", importance="MID",
         steps=(), replacement=None):
    proposal = dict(purpose=purpose, reason=reason, will_mode=mode, importance=importance,
                    steps=list(steps), maintain=[])
    if replacement is not None:
        proposal["replace_id"] = replacement
    return json.dumps(dict(result={"question": "これからどうしたい？", "hypotheses": [],
                                   "intent": {"kind": "LONG_GOAL", "proposal": proposal}}))


def choose_source(*, offered=(), existing=None, enabled=True):
    data = {}
    if enabled:
        data = {"will_enabled": True, "goal": {"will_evidence": {"kind": "NEED"}}}
    ids = ()
    if existing is not None:
        ids = (existing["plan_id"],)
        data.update(long_goal_plans=[existing], long_goal_plan_ids=ids, will_plan_ids=ids)
    if offered:
        data["long_goal_options"] = {alias: c.view() for alias, c in offered}
    return QuestionInput(REF, WILL_GOAL if enabled else LONG_GOAL_REVIEW, 1, 2, json.dumps(data),
                         long_goal_options=offered, long_goal_scope=SCOPE, long_goal_plan_ids=ids,
                         will_enabled=enabled, will_plan_ids=ids)


def test_recurrent_episodes_not_ticks_or_unknown():
    schema = WillSchema()
    schema.observe(frame(1, 10), SCOPE)
    for seq in range(2, 500):
        schema.observe(frame(seq, 10), SCOPE)
    assert schema.take() is None
    schema.observe(frame(500, None), SCOPE)
    schema.observe(frame(501, 10), None)
    schema.observe(frame(501, 10), SCOPE)
    assert schema.take() is None
    schema.observe(frame(502, 19), SCOPE)
    schema.observe(frame(503, 10), SCOPE)
    evidence = schema.take()
    assert evidence.view() == dict(kind="NEED", subject="BodyHunger", outcome="RECURRED",
                                  count=2, sequence=503)
    for seq in range(504, 1000):
        schema.observe(frame(seq, 10), SCOPE)
    assert schema.take() is None
    schema.bind(OTHER)
    assert schema.take() is None


def test_distinct_settled_episodes_generic_and_no_think_feedback():
    schema = WillSchema()
    schema.bind(SCOPE)
    for run in ("r1", "r1", "r1"):
        schema.note_terminal("desire:generic", "MOVE", "FAILED", run, 10, SCOPE)
    for run in ("q2", "q3"):
        schema.note_terminal(WILL_GOAL, "THINK", "SUCCESS", run, 11, SCOPE)
    for run in ("p1", "p2"):
        schema.note_terminal("long_goal:CONDITION:fixture", "MOVE", "SUCCESS", run, 11, SCOPE)
    schema.note_terminal("desire:generic", "MOVE", "UNKNOWN", "r2", 12, SCOPE)
    schema.note_terminal("desire:generic", "MOVE", "FAILED", "r2", 12, OTHER)
    assert schema.take() is None
    schema.note_terminal("desire:generic", "MOVE", "FAILED", "r2", 13, SCOPE)
    assert schema.take().outcome == "MOVE:FAILED"
    schema.note_terminal("desire:generic", "MOVE", "FAILED", "r3", 14, SCOPE)
    assert schema.take() is None
    schema.note_terminal("desire:generic", "MOVE", "FAILED", "r4", 15, SCOPE)
    assert schema.take().count == 4
    for n in range(3):
        schema.note_terminal("desire:interest", "LOOK", "SUCCESS", f"s{n}", 20+n, SCOPE)
    assert schema.take() is None
    schema.note_terminal("desire:interest", "LOOK", "SUCCESS", "s3", 23, SCOPE)
    assert schema.take().count == 4


@pytest.mark.parametrize("purpose", ["強くなりたい", "仲間を増やしたい", "遠い場所を知りたい", "同時接続1万人にする！"])
def test_purpose_only_supported_without_steps_or_known_method(purpose):
    source = choose_source()
    reply = parse_question(source, wire(purpose))
    assert reply is not None and reply.long_goal.purpose == purpose
    book = LongGoalBook()
    plan_id = book.accept(reply.long_goal, SCOPE)
    assert plan_id is not None
    for seq in range(1, 100):
        assert not book.observe(frame(seq, stock=100), SCOPE)
    assert book.view()[0]["state"] == "PURPOSE_ONLY"
    assert not book.pending_conditions(SCOPE)
    assert book.view()[0]["reason"] == "自分の体験を振り返った"
    assert book.accept(reply.long_goal, SCOPE) == plan_id
    # New body/world or restart does not invent completion or replay old conditions.
    book.observe(frame(101, stock=100), OTHER)
    assert book.view()[0]["state"] == "REVIEW_REQUIRED"
    restored = LongGoalBook.restore(json.loads(json.dumps(book.export())))
    assert restored.view()[0]["purpose"] == purpose
    assert restored.view()[0]["state"] == "REVIEW_REQUIRED"
    assert not restored.pending_conditions(OTHER)


def test_unbound_wire_cannot_create_or_erase_will():
    assert parse_question(choose_source(enabled=False), wire("自発的な目的")) is None
    source = choose_source()
    assert parse_question(source, wire("方法なし", "PLAN")) is None
    assert parse_question(source, wire("方法なし", "WITHDRAW")) is None
    assert parse_question(source, wire("不正な強度", importance="FORCE")) is None
    assert parse_question(source, wire("架空の手段", "PLAN", steps=({"ref": "lg:9"},))) is None
    invalid = json.loads(wire("雑な出力"))
    invalid["result"]["intent"]["proposal"].pop("reason")
    assert parse_question(source, json.dumps(invalid)) is None
    book = LongGoalBook()
    book.accept(parse_question(source, wire("続けたい")).long_goal, SCOPE)
    row = book.view()[0]
    ordinary = LongGoalProposal("取消", (), replace_id=row["plan_id"])
    assert book.accept(ordinary, SCOPE) is None
    assert book.view()[0]["purpose"] == "続けたい"
    review = choose_source(existing=row, enabled=False)
    # A legacy cancel and an unrelated ID are rejected both by parser and book.
    plain = json.loads(wire("取消", "WITHDRAW", replacement=row["plan_id"]))
    for key in ("will_mode", "reason", "importance"):
        plain["result"]["intent"]["proposal"].pop(key)
    assert parse_question(review, json.dumps(plain)) is None
    assert parse_question(review, wire("取消", "WITHDRAW", replacement="lg:99")) is None
    assert parse_question(review, wire("続けたい", "COMPLETE", replacement=row["plan_id"])) is None
    withdrawn = parse_question(review, wire("取消", "WITHDRAW", replacement=row["plan_id"]))
    assert book.accept(withdrawn.long_goal, SCOPE) == row["plan_id"]
    assert book.view() == ()


def test_plan_strength_condition_failure_review_and_requalification():
    book = LongGoalBook()
    original = parse_question(choose_source(), wire("将来の目的")).long_goal
    ident = book.accept(original, SCOPE)
    row = book.view()[0]
    src = choose_source(offered=(("lg:1", LOG), ("lg:2", PLANK)), existing=row, enabled=False)
    plan = parse_question(src, wire("将来の目的", "PLAN", importance="HIGH",
                                   steps=({"ref": "lg:1"}, {"ref": "lg:2"}), replacement=ident))
    assert book.accept(plan.long_goal, SCOPE) == ident
    book.observe(frame(1, stock=1), SCOPE)
    assert book.pending_conditions(SCOPE) == (LOG,)
    assert book.condition_strength(LOG, SCOPE) == .50
    # Danger and interruption cannot complete or erase a Will.
    book.observe(frame(2, health=2, stock=1), SCOPE)
    assert book.view()[0]["purpose"] == "将来の目的"
    assert book.reconsider(ident)
    assert not book.pending_conditions(SCOPE)
    assert book.view()[0]["state"] == "REVIEW_REQUIRED"
    row = book.view()[0]
    src = choose_source(offered=(("lg:1", LOG),), existing=row, enabled=False)
    lower = parse_question(src, wire("将来の目的", "PLAN", importance="LOW",
                                     steps=({"ref": "lg:1"},), replacement=ident))
    # Resume with a supported revision and weaker strength. Actual observation advances.
    assert book.accept(lower.long_goal, SCOPE) == ident
    book.observe(frame(3, stock=1), SCOPE)
    assert book.condition_strength(LOG, SCOPE) == .20
    book.observe(frame(4, stock=3), SCOPE)
    assert book.view()[0]["state"] == "REVIEW_REQUIRED"
    assert book.view()[0]["last_completed_condition"] == LOG.view()
    assert not book.pending_conditions(SCOPE)
    # The last intermediate condition is not proof of an open-ended purpose.
    src = choose_source(existing=book.view()[0], enabled=False)
    complete = parse_question(src, wire("将来の目的", "COMPLETE", replacement=ident))
    assert complete is not None
    assert book.accept(complete.long_goal, OTHER) is None
    assert book.accept(complete.long_goal, SCOPE) == ident
    assert book.view()[0]["state"] == "COMPLETED"


def test_real_context_will_generation_competes_and_holds_no_method(tmp_path):
    cap, ctx, feed = setup(tmp_path)
    with memory(tmp_path/"self", cap.perception.self_id) as db:
        cap.memory = db
        cap.question_enabled = True
        p = cap.perception
        for hunger in (20, 10, 20, 10, 20):
            feed(hunger=hunger)
            cap.note_motive_frame(p.body_frame)
        opening = cap.curiosity_question(WILL_GOAL)
        assert opening is not None
        assert opening.skill.skill_id == "QUESTION"
        candidates = cap.candidates(goal_limit=None)
        assert opening in candidates
        # Two independent mock interpretations of the same actual context.
        # Not model quality evidence: all path plumbing and accepted aliases are real.
        for soul, purpose in (("私は強さを大切にする。", "強くなりたい"),
                              ("私は仲間と暮らしたい。", "仲間を増やしたい")):
            ctx.state.soul = Soul(soul)
            ref = Ref(p.self_id, p.session_id, "run", "request")
            source = ctx.compile_question(opening, ref, 10000)
            assert source.will_enabled
            data = json.loads(source.prompt)
            assert data["soul"] == soul and data["goal"]["will_evidence"]["count"] == 2
            payload = question_payload(source, model="fixture", max_tokens=256)
            assert "self-chosen future purpose" in payload["messages"][0]["content"]
            reply = parse_question(source, wire(purpose))
            assert reply is not None and reply.long_goal.purpose == purpose
        assert cap.offer_long_goal(reply)
        pid = cap.long_goals.view()[0]["plan_id"]
        cap.finish_question(opening)
        for _ in range(20):
            feed(hunger=20)
            cap.note_motive_frame(p.body_frame)
            cap.refresh_long_goals()
        assert cap.curiosity_question(WILL_GOAL) is None
        assert cap.curiosity_question(LONG_GOAL_REVIEW) is None
        assert cap.long_goals.view()[0]["state"] == "PURPOSE_ONLY"
        assert not cap.long_goal_candidates()
        # Positive new inventory type can justify reconsideration without
        # authorizing a physical action or continuously generating questions.
        feed(hunger=20, stock=0)
        updated = replace(p.body_frame, sequence=p.sequence+1, observed_at=p.body_frame.observed_at+1,
                          percepts=(*p.body_frame.percepts, State("Inventory", 1, "stick")))
        assert p.receive(updated)
        cap.note_motive_frame(p.body_frame)
        cap.refresh_long_goals()
        candidate = cap.curiosity_question(LONG_GOAL_REVIEW)
        # Feed the test frame with an additional witnessed type even if stock
        # does not carry Stick. No physical action is issued.
        assert candidate is not None
        source = ctx.compile_question(candidate, ref, 10000)
        assert source.will_plan_ids == (pid,) and not source.will_enabled
        alias = next(key for key, condition in source.long_goal_options if condition.subject=="oak_planks")
        revised = parse_question(source, wire("仲間を増やしたい", "PLAN", steps=({"ref": alias, "count": 8},),
                                              replacement=pid, importance="MID"))
        assert revised is not None
        assert cap.offer_long_goal(revised)
        assert cap.long_goals.view()[0]["state"] == "ACTIVE"
        assert cap.long_goal_candidates()


def test_identical_qualified_revision_resumes_unmet_step_without_replaying_old_step():
    book = LongGoalBook()
    plan = LongGoalProposal("道具の準備", (), reason="経験", importance="MID", will_mode="PURPOSE")
    ident = book.accept(plan, SCOPE)
    revision = LongGoalProposal("道具の準備", (LOG, PLANK), replace_id=ident,
                                reason="経験", importance="MID", will_mode="PLAN")
    assert book.accept(revision, SCOPE) == ident
    book.observe(frame(1, stock=3), SCOPE)
    assert book.view()[0]["index"] == 1
    assert book.reconsider(ident)
    assert book.accept(revision, SCOPE) == ident
    assert book.pending_conditions(SCOPE) == (PLANK,)
    assert book.view()[0]["index"] == 1


def test_review_cannot_acknowledge_unpresented_will(tmp_path):
    cap, _, feed = setup(tmp_path)
    feed()
    for purpose in ("将来の目的1", "将来の目的2"):
        key = cap.long_goals.accept(LongGoalProposal(purpose, (), reason="経験",
                                    importance="MID", will_mode="PURPOSE"), cap.long_goal_scope())
        cap._will_bases[key] = 0
    cap.will.revision = 2
    rows = cap.long_goals.view()
    source = choose_source(existing=rows[0], enabled=False)
    cap.acknowledge_will_review(source)
    assert cap._will_bases == {rows[0]["plan_id"]: 2, rows[1]["plan_id"]: 0}
    assert cap.long_goal_review_basis() == ((rows[1]["plan_id"], 0, "NEW_WILL_EVIDENCE", 2),)
    assert cap.long_goals.reconsider(rows[0]["plan_id"])
    assert cap.long_goal_review_basis() == ((rows[1]["plan_id"], 0, "NEW_WILL_EVIDENCE", 2),)
    cap.will.revision = 3  # Later genuine positive observation can reopen both.
    assert cap.long_goal_review_basis() == ((rows[0]["plan_id"], 0, "REVALIDATE_WILL", 3),
                                            (rows[1]["plan_id"], 0, "NEW_WILL_EVIDENCE", 3))


@pytest.mark.parametrize("calibrated", [False, True])
def test_mock_runtime_forms_one_will_without_action(tmp_path, calibrated):
    import asyncio

    from relay_v02.budget import BudgetTargets
    from relay_v02.plugins import MockBackend, MockInference
    from relay_v02.profile import Measurements, Sample
    from relay_v02.storage import create
    from test_v02_a2 import until
    from test_v02_b1_stop import events, started
    from test_v02_choice_restoration import Body, unchanged

    class Model(MockBackend):
        def __init__(self):
            self.will_requests = []
            self.prompts = []

        async def select(self, prompt, identifiers):
            data = json.loads(prompt)
            self.prompts.append(data)
            return next((key for key, candidate in data["options"].items()
                         if candidate != "DEFER" and candidate["goal_id"] == WILL_GOAL),
                        next(key for key, candidate in data["options"].items() if candidate == "DEFER"))

        def begin_question(self, request, *, admit, max_tokens=None):
            async def think():
                if not admit():
                    return ""
                assert request.will_enabled
                self.will_requests.append((request, max_tokens))
                return wire("自分の未来を広げたい")
            return MockInference(asyncio.create_task(think()))

    async def scenario():
        root = tmp_path/"self"
        create(root, "私は自分の世界を広げたい。", [])
        body, model = Body((), health=20, hunger=20), Model()
        stop, task, session = await started(root, model, body)
        try:
            if calibrated:
                session.execution.cognition.configure_budgets(BudgetTargets(5, 12, 256).resolve(
                    Measurements(8192, ("A", "B"), (
                        Sample("SELECT", 4096, 700, 1000), Sample("THINK", 4096, 800, 1000),
                        Sample("QUESTION", 4096, 900, 2000),
                        Sample("STRUCTURED_QUESTION", 2048, 800, 15000),
                    ), 8192),
                ))
            for hunger in (10, 20, 10, 20):
                body.hunger = hunger
                await session.perception.wait_through(body.publish())
            cap = session.execution.capability
            await until(lambda: bool(cap.long_goals.view()))
            assert cap.long_goals.view()[0]["purpose"] == "自分の未来を広げたい"
            await until(lambda: any(row["skill_id"] == "QUESTION" for row in events(session, "RUN_ENDED")))
            assert len(model.will_requests) == 1
            (request, reserved), = model.will_requests
            assert request.structured_output and reserved == 512
            assert session.execution.cognition.latest_think["budget"] == {
                "max_input_chars": 2048 if calibrated else 4096,
                "max_inference_time": 20, "max_output_tokens": 512,
            }
            assert cap.long_goals.view()[0]["state"] == "PURPOSE_ONLY"
            await unchanged(session, body)
            assert len(model.will_requests) == 1
            assert not body.writes
        finally:
            stop.set()
            await asyncio.wait_for(task, 3)
    asyncio.run(scenario())


def test_same_terminal_review_covers_action_evidence_without_covering_other_desires():
    from types import SimpleNamespace

    schema = WillSchema()
    schema.bind(SCOPE)
    goal = "desire:some_strategy"
    schema.note_terminal(goal, "MOVE", "FAILED", "a", 10, SCOPE)
    schema.note_terminal(goal, "MOVE", "FAILED", "b", 11, SCOPE)
    review = SimpleNamespace(reversal=None, strategy=SimpleNamespace(goal_id=goal),
                             first=SimpleNamespace(sequence=10), second=SimpleNamespace(sequence=11))
    assert schema.cover_review(review) == {(goal,10),(goal,11)}
    assert schema.take() is None
    # A subsequent duplicate terminal after review formation is still covered.
    schema.note_terminal(goal, "MOVE", "FAILED", "b2", 11, SCOPE)
    assert schema.take() is None
    # A distinct future failure sequence can create a genuine new interest.
    schema.note_terminal(goal, "MOVE", "FAILED", "c", 12, SCOPE)
    schema.note_terminal(goal, "MOVE", "FAILED", "d", 13, SCOPE)
    assert schema.take().sequence == 13
    # An independent recurrent need is never consumed by tactical review.
    for seq, hunger in ((14,10),(15,20),(16,10)):
        schema.observe(frame(seq,hunger), SCOPE)
    schema.cover_review(review)
    assert schema.take().kind == "NEED"


def test_separate_considered_tactical_episodes_can_motivate_a_future_purpose():
    from types import SimpleNamespace

    schema = WillSchema()
    schema.bind(SCOPE)
    strategy = SimpleNamespace(goal_id="desire:repeated", skill="MOVE",
                               session_id=SCOPE[0], body_generation=SCOPE[1], world_scope=SCOPE[2:])
    def review(a,b):
        return SimpleNamespace(strategy=strategy, reversal=None, first=SimpleNamespace(sequence=a),
                               second=SimpleNamespace(sequence=b))
    prior = review(1,2)
    schema.cover_review(prior)
    schema.note_reviewed(prior, SCOPE)
    schema.note_reviewed(prior, SCOPE)
    assert schema.take() is None
    next_review = review(3,4)
    schema.cover_review(next_review)
    schema.note_reviewed(next_review, OTHER)
    assert schema.take() is None
    schema.note_reviewed(next_review, SCOPE)
    assert schema.take().view() == {"kind":"REVIEW", "subject":strategy.goal_id, "outcome":"MOVE:REVIEWED",
                                    "count":2, "sequence":4}
    schema.note_reviewed(next_review, SCOPE)
    assert schema.take() is None


@pytest.mark.parametrize("change", ["routing", "reason", "importance", "metadata", "maintain", "conditions", "purpose", "scope"])
def test_plan_metadata_revision_preserves_only_same_qualified_progress(change):
    book = LongGoalBook()
    previous = LongGoalProposal("木材加工", (LOG, PLANK), reason="最初の経験",
                                importance="MID", will_mode="PLAN")
    ident = book.accept(previous, SCOPE)
    book.observe(frame(1, stock=3), SCOPE)
    assert book.view()[0]["index"] == 1
    assert book.reconsider(ident)
    revised = replace(previous, replace_id=ident,
                      reason="改めて経験を評価" if change in ("reason", "metadata") else previous.reason,
                      importance="HIGH" if change in ("importance", "metadata") else previous.importance,
                      maintain=("危険には注意",) if change == "maintain" else previous.maintain,
                      conditions=(LOG, LongGoalCondition("inventory", "oak_planks", 12))
                      if change == "conditions" else previous.conditions,
                      purpose="異なる目的" if change == "purpose" else previous.purpose)
    scope = OTHER if change == "scope" else SCOPE
    assert book.accept(revised, scope) == ident
    # The first milestone has since been consumed in ordinary work. A revised
    # motivation must not replay it; a changed contract must requalify it.
    book.observe(frame(2, stock=0), scope)
    row = book.view()[0]
    if change in ("routing", "reason", "importance", "metadata"):
        assert row["index"] == 1 and row["current"] == PLANK.view()
        assert row["reason"] == revised.reason and row["importance"] == revised.importance
        assert book.condition_strength(PLANK, scope) == revised.strength
    else:
        assert row["index"] == 0 and row["current"] == LOG.view()
    assert row["state"] != "COMPLETED"


def test_completed_plan_metadata_revision_never_reactivates_conditions():
    book = LongGoalBook()
    previous = LongGoalProposal("木材加工", (LOG,), reason="経験", importance="MID", will_mode="PLAN")
    ident = book.accept(previous, SCOPE)
    book.observe(frame(1, stock=3), SCOPE)
    complete = LongGoalProposal(previous.purpose, (), replace_id=ident, reason="達成を確認",
                                importance="MID", will_mode="COMPLETE")
    assert book.accept(complete, SCOPE) == ident
    assert book.view()[0]["state"] == "COMPLETED"
    assert book.accept(replace(previous, replace_id=ident, reason="再評価", importance="HIGH"), SCOPE) == ident
    book.observe(frame(2, stock=0), SCOPE)
    assert book.view()[0]["state"] == "COMPLETED"
    assert book.view()[0]["index"] == 1
    assert not book.pending_conditions(SCOPE)


def test_restored_legacy_review_required_focus_and_current_inventory_alias(tmp_path):
    cap, ctx, feed = setup(tmp_path)
    with memory(tmp_path/"self", cap.perception.self_id) as db:
        cap.memory = db
        cap.question_enabled = True
        p = cap.perception
        feed(stock=4)
        wanted = LongGoalCondition("inventory", "birch_planks", 8)
        previous = LongGoalBook()
        plan = previous.accept(LongGoalProposal("確かめながら材料を用意する", (wanted,)), SCOPE)
        assert plan is not None
        cap.long_goals = LongGoalBook.restore(json.loads(json.dumps(previous.export())))
        feed(stock=4)
        assert cap.long_goals.view()[0]["state"] == "REVIEW_REQUIRED"
        assert not cap.long_goal_candidates()
        opened = cap.curiosity_question(LONG_GOAL_REVIEW)
        assert opened is not None
        ref = Ref(p.self_id, p.session_id, "run", "request")
        # Required focus survives compact recompilation. Unlike a Will, this
        # legacy plan may not acquire Will proposal/withdrawal authority.
        for minimum in (False, True):
            source = ctx.compile_question(opened, ref, 4096, minimum=minimum)
            assert source.long_goal_plan_ids == (plan,)
            assert source.will_plan_ids == () and not source.will_enabled
            data = json.loads(source.prompt)
            assert data["long_goal_plans"][0]["state"] == "REVIEW_REQUIRED"
            assert data["long_goal_plans"][0]["current"] == wanted.view()
            assert any(row.subject == "birch_planks" for _, row in source.long_goal_options)
        # Currently observed empty inventory is a legitimate future need,
        # but neither a completed step nor an execution grant.
        alias = next(key for key, row in source.long_goal_options if row.subject == "birch_planks")
        result = parse_question(source, json.dumps({"result": {
            "question":"今の条件でどうする？", "hypotheses":[],
            "long_goal":{"purpose":"確かめながら材料を用意する",
                         "steps":[{"ref":alias,"count":8}], "maintain":[], "replace_id":plan}}}))
        assert result is not None and result.long_goal is not None
        assert cap.offer_long_goal(result)
        row = cap.long_goals.view()[0]
        assert row["index"] == 0 and row["state"] == "ACTIVE"
        assert cap.long_goals.pending_conditions(cap.long_goal_scope()) == (wanted,)
        assert all(r["scope"] != list(cap.long_goal_scope()) for r in cap.long_goals.progress_history(plan))
