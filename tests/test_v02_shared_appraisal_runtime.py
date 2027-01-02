"""CPU real Runtime appraisal integration: scripted physical samples, deterministic DEFER."""
import asyncio
import json
from dataclasses import replace

from relay_v02.decision import THREAT_GOAL
from relay_v02.perception import NearbySubject, State
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import started
from test_v02_c_walk_runtime import Trace
from test_v02_choice_restoration import ordinary_context_fit
from test_v02_subject_route_efficiency import Subjects
from test_v02_subjective_danger import RiskBody


class FullTrace(Trace):
    """Record actual issued SELECT prompts; choose DEFER, never force movement."""

    def __init__(self):
        super().__init__()
        self.full_prompts = []

    async def select(self, prompt, identifiers):
        self.full_prompts.append(json.loads(prompt))
        return await super().select(prompt, identifiers)


class AppraisalBody(RiskBody):
    def __init__(self, *, kind="unknown_kind", hint=None):
        super().__init__()
        self.hunger = 6
        self.health = 20
        self.skeleton = NearbySubject(17, 1, kind, (12., 0., 0.), hint)
        self.complete = True
        self.visible = True
        self.origin = (0., 64., 0.)

    def publish(self, **kwargs):
        seq = super().publish(**kwargs)
        f = self.frames.get_nowait()
        states = tuple(State("BodyHealth", self.health) if s.type == "BodyHealth" else
                       State("Threat", int(self.skeleton.danger_hint is True))
                       if s.type == "Threat" else s for s in f.percepts)
        self.frames.put_nowait(replace(
            f, percepts=states, observed_at=1000 * seq,
            nearby_subjects=(self.skeleton,) if self.visible else (),
            nearby_subjects_complete=self.complete,
            subject_origin=self.origin, subject_scope=("minecraft:overworld", 1),
        ))
        return seq


async def let_runtime_settle(session, body):
    await session.perception.wait_through(body.publish())
    # DEFER is intentionally immediate, and all writes stay within the in-process
    # mocked WorldBody. Wait for the wake/decision path to finish its microtasks.
    await asyncio.sleep(.025)


def test_unknown_closing_changes_l1_once_without_new_candidate_or_fake_threat(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        create(root, "安全に探索しながら食料を確保する。", [], world="minecraft")
        body, model = AppraisalBody(), FullTrace()
        stop, worker, session = await started(root, model, body, explore_regions=False)
        try:
            await until(lambda: session.execution.defers >= 1)
            cap = session.execution.capability
            initial = {(c.skill.skill_id, c.goal_id) for c in ordinary_context_fit(session.execution.cognition.context)}
            assert initial
            assert cap.exploration.danger_status is None
            await let_runtime_settle(session, body)
            count = len(model.full_prompts)
            body.skeleton = replace(body.skeleton, relative_position=(2., 0., 0.))
            await session.perception.wait_through(body.publish())
            await until(lambda: len(model.full_prompts) > count)
            await asyncio.sleep(.025)
            assert len(model.full_prompts) == count + 1
            assert cap.exploration.danger_status is None
            assert cap.exploration.appraisal.view()
            assert "subject_appraisal" in json.dumps(model.full_prompts[-1], ensure_ascii=False)
            assert THREAT_GOAL not in cap.goals
            current = {(c.skill.skill_id, c.goal_id) for c in ordinary_context_fit(session.execution.cognition.context)}
            assert current == initial
            # A further observed second of stillness may retire motion evidence once.
            count = len(model.full_prompts)
            await let_runtime_settle(session, body)
            assert len(model.full_prompts) <= count + 1
            count = len(model.full_prompts)
            # Remain within the observed-time DEFER preference band.
            for i in range(5):
                body.skeleton = replace(body.skeleton, relative_position=(2. + (-1)**i * .02, 0., 0.))
                await session.perception.wait_through(body.publish())
            await let_runtime_settle(session, body)
            assert len(model.full_prompts) == count
            assert not body.operations
            print("APPRAISAL_RUNTIME_UNKNOWN", json.dumps(model.full_prompts, ensure_ascii=False))
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


def test_known_danger_scope_damage_and_health_preserve_independent_choices(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        create(root, "状況を評価して安全な手段を選ぶ。", [], world="minecraft")
        body, model = AppraisalBody(kind="skeleton", hint=True), FullTrace()
        stop, worker, session = await started(root, model, body, explore_regions=False)
        try:
            await until(lambda: session.execution.defers >= 1)
            cap = session.execution.capability
            goals = cap.goals
            first = goals[THREAT_GOAL].strength
            assert 0 < first < .95
            body.skeleton = replace(body.skeleton, relative_position=(2., 0., 0.))
            await let_runtime_settle(session, body)
            near = goals[THREAT_GOAL].strength
            assert near > first
            # A large injury changes relative risk but does not authorize action.
            body.health = 2
            await let_runtime_settle(session, body)
            assert goals[THREAT_GOAL].strength > first
            body.visible = False
            body.complete = False
            await let_runtime_settle(session, body)
            assert cap.exploration.danger_status is None
            assert not cap.witnessed_danger()
            assert not cap.danger_clear()
            body.visible = True
            body.complete = True
            body.skeleton = NearbySubject(17, body.sequence + 1, "unknown_kind", (2., 0., 0.), None)
            await let_runtime_settle(session, body)
            assert cap.exploration.danger_status is None
            assert not cap.witnessed_danger()
            assert not body.operations
            print("APPRAISAL_RUNTIME_KNOWN", json.dumps(model.full_prompts, ensure_ascii=False))
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


class QualifiedMovingSubject(Subjects):
    def __init__(self):
        super().__init__()
        self.qualified = (7,)
        self.distance = 7.

    def publish(self, **kwargs):
        seq = super().publish(**kwargs)
        f = self.frames.get_nowait()
        self.frames.put_nowait(replace(
            f, nearby_subjects=(NearbySubject(7, 1, "salmon", (0., 0., self.distance), False),),
            nearby_subjects_complete=True, nearby_subjects_range=16,
            subject_origin=(0., 64., 0.), subject_scope=("minecraft:overworld", 1),
            observed_at=1000 * seq,
        ))
        return seq


def test_fast_food_target_keeps_current_physical_candidate_and_no_forced_action(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        create(root, "食料と安全の両方を重視する。", [], world="minecraft")
        body, model = QualifiedMovingSubject(), FullTrace()
        stop, worker, session = await started(root, model, body, explore_regions=True)
        try:
            await until(lambda: session.execution.defers >= 1)
            cap = session.execution.capability
            ctx = session.execution.cognition.context
            assert any(c.skill.target == "subject:7:1" for c in cap.candidates(goal_limit=None))
            for distance in (10., 13., 9., 14.):
                body.distance = distance
                await let_runtime_settle(session, body)
            # The Body still proved the route. Observed mobility/estimate cannot
            # make a physically possible, non-dangerous food candidate illegal.
            assert cap.exploration.danger_status == 0
            assert any(c.skill.target == "subject:7:1" for c in cap.candidates(goal_limit=None))
            assert any(c.skill.target == "subject:7:1" for c in ordinary_context_fit(ctx))
            assert "subject_appraisal" in json.dumps(model.full_prompts[-1], ensure_ascii=False)
            assert not body.operations
            print("APPRAISAL_RUNTIME_FOOD", json.dumps(model.full_prompts, ensure_ascii=False))
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


def test_subject_appraisal_does_not_relax_real_authority_hold(tmp_path):
    from relay_v02.plugins import Receipt
    from test_v02_b1_stop import events
    from test_v02_subject_route_efficiency import SelectSubject

    class Held(QualifiedMovingSubject):
        physical_authority_held = False

        async def operate(self, operation, target, ref):
            self.operations.append((operation, target))
            self.physical_authority_held = True
            return Receipt(ref, None, "HOLD")

    async def scenario():
        root = tmp_path / "self"
        create(root, "食料を探して周囲を探索する。", [], world="minecraft")
        body, model = Held(), SelectSubject()
        stop, worker, session = await started(root, model, body, explore_regions=True)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) >= 2)
            assert all((r["outcome"], r["reason"]) == ("UNKNOWN", "HOLD")
                       for r in events(session, "RUN_ENDED"))
            for distance in (11., 4., 13., 7.):
                body.distance = distance
                await let_runtime_settle(session, body)
            assert len(body.operations) == 1
            assert not any(c.skill.operation == "MOVE"
                           for c in ordinary_context_fit(session.execution.cognition.context))
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


def test_confirmed_same_subject_route_failure_learns_difficulty_without_permanent_ban(tmp_path):
    from relay_v02.plugins import MoveRouteRefusal
    from test_v02_b1_stop import events

    class Refused(QualifiedMovingSubject):
        async def operate(self, operation, target, ref):
            assert operation == "MOVE" and target == "subject:7:1"
            self.operations.append((operation, target))
            return MoveRouteRefusal(ref, None, "ROUTE_UNCONFIRMED", route_key=self.route_key(7))

    class TryThenDefer(FullTrace):
        def __init__(self, world):
            super().__init__()
            self.world = world

        async def select(self, prompt, identifiers):
            view = json.loads(prompt)
            self.full_prompts.append(view)
            options = view["options"]
            self.prompts.append(options)
            if len(self.world.operations) < 2:
                return next((key for key, row in options.items()
                             if row != "DEFER" and row["skill"]["target"] == "subject:7:1"),
                            identifiers[-1])
            return identifiers[-1]

    async def scenario():
        root = tmp_path / "self"
        create(root, "食料を探し続ける。", [], world="minecraft")
        body = Refused()
        model = TryThenDefer(body)
        stop, worker, session = await started(root, model, body, explore_regions=True)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) >= 2)
            assert len(body.operations) == 1
            cap = session.execution.capability
            first = cap.exploration.appraisal.view("subject:7:1")
            assert first and first[0]["difficulty"] == "APPROACH_FAILED"
            # A distinct Body-qualified first edge constitutes a new trial;
            # coordinates alone would not reopen the original denied edge.
            body.route_revision[7] = 1
            await session.perception.wait_through(body.publish())
            await until(lambda: len(events(session, "RUN_ENDED")) >= 4)
            assert len(body.operations) == 2
            appraisal = cap.exploration.appraisal.view("subject:7:1")
            assert appraisal and appraisal[0]["difficulty"] == "APPROACH_FAILED"
            assert appraisal[0]["motion"] == "UNKNOWN"
            body.route_revision[7] = 2
            await let_runtime_settle(session, body)
            assert any(c.skill.target == "subject:7:1" for c in
                       ordinary_context_fit(session.execution.cognition.context))
            newer = cap.exploration.appraisal.view("subject:7:1")
            assert newer and newer[0]["difficulty"] == "UNKNOWN"
            assert any(any(row["difficulty"] == "APPROACH_FAILED" for row in prompt.get("subject_appraisal", ()))
                       for prompt in model.full_prompts)
            assert len(body.operations) == 2  # DEFER remains available.
            print("APPRAISAL_RUNTIME_LEARNING", json.dumps(model.full_prompts, ensure_ascii=False))
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


def test_l2_question_sees_current_subject_assessment_without_extra_world_operations(tmp_path):
    from test_v02_curiosity_question import QuestionWire

    class Novel(AppraisalBody):
        def publish(self, **kwargs):
            seq = super().publish(**kwargs)
            f = self.frames.get_nowait()
            self.frames.put_nowait(replace(f, observed_entity_kinds=("pig",)))
            return seq

    async def scenario():
        root = tmp_path / "self"
        create(root, "周囲の動物を確かめたい。", [], world="minecraft")
        body, model = Novel(kind="pig", hint=False), QuestionWire()
        body.hunger = 20
        stop, worker, session = await started(root, model, body, explore_regions=False)
        try:
            await until(lambda: bool(model.requests))
            requests = [json.loads(req["messages"][1]["content"]) for req in model.requests]
            relevant = [p for p in requests if p["profile"] == "THINK_QUESTION"]
            assert relevant
            assert any("subject_appraisal" in json.dumps(p, ensure_ascii=False) for p in relevant)
            assert not body.operations
            print("APPRAISAL_RUNTIME_L2", json.dumps({"selects": model.selects,
                                                       "thinks": relevant, "scripted_reply": model.result},
                                                      ensure_ascii=False))
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


def test_actual_arrival_appraisal_becomes_bounded_historical_memory(tmp_path):
    import sqlite3

    from relay_v02.equipment import EquipmentView
    from relay_v02.memory import attributed_scope
    from relay_v02.observations import ObservedBlock, ObservedObjects
    from test_v02_b1_stop import events
    from test_v02_hunt_automatic import HuntWorld, OneSelection

    class Current(HuntWorld):
        def __init__(self):
            super().__init__("same", far=True)

        def publish(self, **kwargs):
            # Hunt can queue distinct before/after observations in one turn.
            # Transform only the newly appended frame, not the queue head.
            seq = super().publish(**kwargs)
            queued = []
            while not self.frames.empty():
                queued.append(self.frames.get_nowait())
            f = queued.pop()
            assert f.sequence == seq
            for earlier in queued:
                self.frames.put_nowait(earlier)
            rows = (NearbySubject(7, 1, "pig", (0., 0., float(self.subject_z - self.cell)), False),) if self.target_ref else ()
            walk = replace(f.walk, destination=None, approaches=(replace(f.walk.destination, tracked_identity=True, route_key="a"*64),)) if f.walk else None
            self.frames.put_nowait(replace(f, walk=walk, nearby_subjects=rows, nearby_subjects_complete=True,
                percepts=f.percepts + (State("BodyInWater",0),State("BodySubmerged",0)), equipment=EquipmentView((0,)*40),
                nearby_subjects_range=16, subject_origin=(0., 64., float(self.cell)),
                subject_scope=("minecraft:overworld", 1), observed_at=1000 * seq,
                observed_objects=ObservedObjects("minecraft:overworld", 1,
                                                (ObservedBlock(1, 64, self.cell, "stone"),), ())))
            return seq

    async def scenario():
        root = tmp_path / "self"
        create(root, "食料を集める。", [], world="minecraft")
        body, model = Current(), OneSelection(choose="MOVE")
        stop, worker, session = await started(root, model, body)
        try:
            await until(lambda: any(row["reason"] == "DESTINATION_ARRIVED" for row in events(session, "RUN_ENDED")))
            cap = session.execution.capability
            scope = attributed_scope(cap.perception, cap.motive_scope())
            move = next(row for row in events(session, "RUN_ENDED") if row["reason"] == "DESTINATION_ARRIVED")
            assert scope is not None
            assert move["subject_appraisal"]["subject"] == "7:1"
            assert all("_subject_appraisal_context" not in row and "_subject_appraisal_before" not in row
                       for kind in ("RUN_STARTED", "RUN_ENDED") for row in events(session, kind))
            assert move["subject_appraisal"]["kind"] == "pig"
            assert move.get("subject_judgement"), move
            judgement = move["subject_judgement"]
            await until(lambda: cap.memory.subject_judgement(scope, "7:1", "pig", judgement["condition"], "a"*64, judgement["observed_at"]) != ("UNKNOWN", 0))
            assert move["subject_appraisal"]["distance_estimate"] == 8.0
            assert body.cell == 7  # Actual departure/arrival fixture; before distance is still the earlier observation.
            await until(lambda: any(r.view().get("subject_appraisal") for r in cap.memory.retrieve(scope,"view")))
            projection = next(r.view()["subject_appraisal"] for r in cap.memory.retrieve(scope,"view") if r.subject_appraisal)
            assert projection["subject_kind"] == "pig"
            assert projection["appraisal_status"] == "PAST_CONDITIONS_CURRENT_UNVERIFIED"
            assert "7:1" not in json.dumps(projection)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
        with sqlite3.connect(root / "memory.sqlite3") as db:
            row = db.execute("SELECT payload FROM records WHERE kind='EXPERIENCE' AND target_type='subject:7:1'").fetchone()
            assert row and "subject_appraisal" in row[0] and "_subject_appraisal_context" not in row[0] and "_subject_appraisal_before" not in row[0]
    asyncio.run(scenario())
