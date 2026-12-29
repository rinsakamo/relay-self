"""Single-shot QUESTION depth through ordinary SELECT, L2 wire and committed Memory."""

import asyncio
import json
from dataclasses import replace
from threading import Event

import pytest

from relay_v02.budget import CognitionBudgets, QuestionDepth, RequestBudget
from relay_v02.decision import CHANGE_GOAL, CURIOSITY_GOAL, FOOD_NEED, Schema
from relay_v02.memory import memory
from relay_v02.perception import State
from relay_v02.plugins import Receipt, SurvivalWorld
from relay_v02.runtime import start
from relay_v02.storage import create, restore
from test_v02_a2 import until
from test_v02_b4_chat import events
from test_v02_c2_question import QuestionBackend
from test_v02_choice_restoration import ignoring_defer_for_qualification
from test_v02_exploration_observation import SeenWorld
from test_v02_flower_change_question import AIR, FLOWER, snapshot_cells


class DepthBackend(QuestionBackend):
    def __init__(self, depth, count=0, *, pause=None):
        super().__init__(result={"result": {
            "question": "どこで食べ物が見つかる？",
            "hypotheses": [
                {"claim": f"食べ物の候補{i}", "prediction": f"観測できる手がかり{i}"}
                for i in range(count)
            ],
        }}, mode="hold" if pause == "post" else "normal")
        self.depth, self.pause = depth, pause
        self.bound = []
        self.paused = Event()

    def begin_question(self, request, *, max_tokens=None, admit=None):
        self.bound.append((request.depth, max_tokens))
        return super().begin_question(request, max_tokens=max_tokens, admit=admit)

    def _http(self, path, payload=None):
        templating = path == "/apply-template"
        if templating and self.pause == "prepare" and not self.paused.is_set():
            if json.loads(payload["messages"][1]["content"])["profile"] == "THINK_QUESTION":
                self.paused.set()
                assert self.release.wait(3)
        response = super()._http(path, payload)
        if path == "/v1/chat/completions" and "grammar" in payload:
            if self.pause == "select" and not self.paused.is_set():
                self.paused.set()
                assert self.release.wait(3)
            options = self.selects[-1]["options"]
            identifier = next(
                (key for key, option in options.items()
                 if self.depth is not None and option != "DEFER"
                 and option["skill"]["skill_id"] == "QUESTION"
                 and option.get("question_depth", "low") == self.depth),
                next(key for key, option in options.items() if option == "DEFER"),
            )
            response["choices"][0]["message"]["content"] = identifier
        return response


async def running(root, backend, world, *, max_tokens=256, seconds=18, select_chars=4096):
    create(root, "私は慎重だ。", [])
    stop, ready = asyncio.Event(), asyncio.get_running_loop().create_future()

    def active(session):
        session.execution.cognition.configure_budgets(CognitionBudgets(
            RequestBudget(select_chars, 1, 2), RequestBudget(4096, max_tokens, seconds),
        ))
        ready.set_result(session)

    worker = asyncio.create_task(start(root, backend, world, stop, active))
    return stop, worker, await asyncio.wait_for(ready, 2)


def question_levels(options):
    return [
        (option["question_depth"], option["max_hypotheses"])
        for option in options.values()
        if option != "DEFER" and option["skill"]["skill_id"] == "QUESTION"
    ]


@pytest.mark.parametrize(
    "hunger,hard_tokens,hard_time,depth,expected,expected_tokens,expected_time",
    [
        (18, 256, 18, QuestionDepth.LOW, [("low", 1)], 256, 12),
        (10, 256, 18, QuestionDepth.MID, [("low", 1), ("mid", 2)], 256, 12),
        (4, 256, 18, QuestionDepth.HIGH, [("low", 1), ("high", 3)], 256, 18),
        (4, 200, 8, QuestionDepth.LOW, [("low", 1)], 200, 8),
        (4, 100, 6, QuestionDepth.LOW, [("low", 1)], 100, 6),
    ],
)
def test_normal_select_uses_bound_question_depth_once_and_saves(
    tmp_path, hunger, hard_tokens, hard_time, depth, expected, expected_tokens, expected_time,
):
    root = tmp_path / "self"

    async def case():
        backend = DepthBackend(depth, depth.max_hypotheses)
        world = SurvivalWorld(hunger=hunger, health=20, bread=0, apple=0)
        stop, worker, session = await running(
            root, backend, world, max_tokens=hard_tokens, seconds=hard_time,
        )
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            (decision,) = backend.selects
            assert question_levels(decision["options"]) == expected
            assert list(decision["options"].values())[-1] == "DEFER"
            (wire,) = backend.requests
            assert backend.bound == [(depth, expected_tokens)]
            assert wire["max_tokens"] == expected_tokens
            assert wire["chat_template_kwargs"] == {"enable_thinking": False}
            assert wire["reasoning_effort"] == "none"
            cap = wire["response_format"]["schema"]["properties"]["result"]["properties"]
            assert cap["hypotheses"]["maxItems"] == depth.max_hypotheses
            assert f"up to {depth.max_hypotheses} " in wire["messages"][0]["content"]
            assert wire["messages"][1]["content"] and wire["stream"] is False
            view = session.execution.cognition.latest_think
            assert view["status"] == "VALID" and view["question_depth"] == depth.value
            assert view["budget"] == {
                "max_input_chars": 4096, "max_output_tokens": expected_tokens,
                "max_inference_time": expected_time,
            }
            (selected,) = events(session, "SELECTED")
            (ended,) = events(session, "RUN_ENDED")
            assert selected["question_depth"] == ended["question_depth"] == depth.value
            assert ended["reason"] == "QUESTION_REGISTERED" and ended["run_id"] == selected["run_id"]
            await session.perception.wait_through(world.publish())
            assert len(backend.requests) == 1 and len(events(session, "SELECTED")) == 1
            return ended
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    ended = asyncio.run(case())
    with memory(root, restore(root).self_id) as store:
        record = store.inspect(ended["question_id"])["payload"]
    assert record["source"]["question_depth"] == depth.value
    assert record["source"]["run_id"] == ended["run_id"]
    assert [h["status"] for h in record["result"]["hypotheses"]] == ["UNTESTED"] * (
        depth.max_hypotheses
    )


@pytest.mark.parametrize(("hunger", "depth"), [
    (18, QuestionDepth.LOW), (10, QuestionDepth.MID), (4, QuestionDepth.HIGH),
])
def test_output_above_selected_cap_is_rejected_without_retry(tmp_path, hunger, depth):
    root = tmp_path / "self"

    async def case():
        backend = DepthBackend(depth, depth.max_hypotheses + 1)
        world = SurvivalWorld(hunger=hunger, health=20, bread=0, apple=0)
        stop, worker, session = await running(root, backend, world)
        try:
            await until(lambda: events(session, "RUN_ENDED"))
            (run,) = events(session, "RUN_ENDED")
            assert run["reason"] == "NO_QUESTION_RESULT" and "question_id" not in run
            assert session.execution.cognition.latest_think["status"] == "INVALID"
            await session.perception.wait_through(world.publish())
            assert len(backend.requests) == 1
            return run["request_id"]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    key = asyncio.run(case())
    with memory(root, restore(root).self_id) as store:
        assert store.inspect(key) is None


@pytest.mark.parametrize("pause", ["prepare", "post"])
def test_changed_need_is_historical_only_after_admitted_question(tmp_path, pause):
    root = tmp_path / "self"

    async def case():
        backend = DepthBackend(QuestionDepth.HIGH, pause=pause)
        world = SurvivalWorld(hunger=4, health=20, bread=0, apple=0)
        stop, worker, session = await running(root, backend, world)
        try:
            await until((backend.paused if pause == "prepare" else backend.dispatched).is_set)
            world.hunger = 20
            await session.perception.wait_through(world.publish())
            backend.release.set()
            await until(lambda: events(session, "RUN_ENDED"))
            (run,) = events(session, "RUN_ENDED")
            assert len(backend.requests) == int(pause == "post")
            if pause == "post":
                assert run["reason"] == "QUESTION_HISTORICAL"
                record = session.memory.inspect(run["question_id"])
                assert record["payload"]["observation"]["historical_context"] == "NEED_CHANGED"
                assert record["payload"]["epistemic_status"] == "HYPOTHETICAL"
                assert all(h["status"] == "UNTESTED" for h in record["payload"]["result"]["hypotheses"])
                return run["question_id"], record
            assert run["reason"] == "STALE_QUESTION" and "question_id" not in run
            return run["request_id"], None
        finally:
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    key, record = asyncio.run(case())
    with memory(root, restore(root).self_id) as store:
        assert store.inspect(key) == record


def test_score_change_does_not_remap_existing_identifier(tmp_path):
    async def case():
        backend = DepthBackend(QuestionDepth.HIGH, pause="select")
        world = SurvivalWorld(hunger=4, health=20, bread=0, apple=0)
        stop, worker, session = await running(tmp_path / "self", backend, world)
        try:
            await until(backend.paused.is_set)
            world.hunger = 18  # Lower importance, but the same observed shortage is open.
            await session.perception.wait_through(world.publish())
            backend.release.set()
            await until(lambda: events(session, "RUN_ENDED"))
            (run,) = events(session, "RUN_ENDED")
            assert run["reason"] == "QUESTION_REGISTERED" and run["question_depth"] == "high"
            assert backend.bound == [(QuestionDepth.HIGH, 256)]
            assert session.memory.inspect(run["question_id"])["payload"]["result"]["hypotheses"] == []
        finally:
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_tight_select_drops_deep_variant_before_ordinary_lower_score_skill(tmp_path):
    async def case():
        backend = DepthBackend(None)
        world = SurvivalWorld(hunger=4, health=18, bread=0, apple=0, threat=0)
        stop, worker, session = await running(tmp_path / "self", backend, world)
        try:
            await until(lambda: backend.selects and not session.execution.pending.is_set())
            context = session.execution.cognition.context
            with ignoring_defer_for_qualification(context):
                wide, _, _ = context.compile(4096)
            baseline = json.loads(wide)
            assert question_levels(baseline["options"]) == [("low", 1), ("high", 3)]
            ordinary = {key: value for key, value in baseline["options"].items()
                        if value != "DEFER" and value.get("question_depth") != "high"}
            assert [value["skill"]["skill_id"] for value in ordinary.values()] == [
                "REST", "QUESTION",
            ]
            baseline["options"] = dict(ordinary, C="DEFER")
            tight = len(json.dumps(baseline, ensure_ascii=False, separators=(",", ":")))
            with ignoring_defer_for_qualification(context):
                projected, bound, _ = context.compile(tight)
            assert json.loads(projected)["options"] == baseline["options"]
            assert list(bound) == list(baseline["options"]) and bound["C"] is None
            assert [candidate.skill.skill_id for candidate in bound.values() if candidate] == [
                "REST", "QUESTION",
            ]
            baseline["options"]["B"].pop("question_depth")
            baseline["options"]["B"].pop("max_hypotheses")
            reduced = len(json.dumps(baseline, ensure_ascii=False, separators=(",", ":")))
            with ignoring_defer_for_qualification(context):
                tighter, bound, _ = context.compile(reduced)
            assert json.loads(tighter)["options"] == baseline["options"]
            assert bound["B"].question_depth is QuestionDepth.LOW
            assert backend.requests == []
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_default_question_still_runs_in_487_char_select_budget(tmp_path):
    async def case():
        backend = DepthBackend(QuestionDepth.LOW)
        world = SurvivalWorld(hunger=18, health=20, bread=0, apple=0)
        stop, worker, session = await running(
            tmp_path / "self", backend, world, select_chars=487,
        )
        try:
            await until(lambda: events(session, "RUN_ENDED"))
            (select,) = backend.selects
            assert list(select["options"]) == ["A", "B"]
            assert select["options"]["A"]["skill"]["skill_id"] == "QUESTION"
            assert "question_depth" not in select["options"]["A"]
            assert "max_hypotheses" not in select["options"]["A"]
            assert select["options"]["B"] == "DEFER"
            assert backend.bound == [(QuestionDepth.LOW, 256)]
            (run,) = events(session, "RUN_ENDED")
            assert run["reason"] == "QUESTION_REGISTERED" and run["question_depth"] == "low"
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())



def test_select_offers_one_question_target_and_then_uses_pending_target(tmp_path):
    hunger_goal = Schema.rules["BodyHunger"][0]

    def offered(decision, *, ordinary=()):
        choices = [value for value in decision["options"].values() if value != "DEFER"]
        assert list(decision["options"].values())[-1] == "DEFER"
        assert tuple(c["skill"]["skill_id"] for c in choices
                     if c["skill"]["skill_id"] != "QUESTION") == ordinary
        return [(c["skill"]["target"], c["question_depth"]) for c in choices
                if c["skill"]["skill_id"] == "QUESTION"]

    async def case():
        backend = DepthBackend(None)
        world = SeenWorld(("pig",), hunger=4, health=19, bread=0, apple=0, threat=0)
        stop, worker, session = await running(tmp_path / "self", backend, world)
        try:
            await until(lambda: session.execution.defers == 1)
            cap = session.execution.capability
            waiting = cap.goals[CURIOSITY_GOAL]
            first = backend.selects[0]
            assert offered(first, ordinary=("REST",)) == [(hunger_goal, "low"), (hunger_goal, "high")]
            assert CURIOSITY_GOAL not in {g["goal_id"] for g in first["goals"]}
            assert cap.curiosity_question() is not None and not backend.requests

            backend.depth = QuestionDepth.HIGH
            world.hunger = 3
            await session.perception.wait_through(world.publish())
            await until(lambda: len(backend.selects) == 3 and session.execution.defers == 1)
            assert offered(backend.selects[1], ordinary=("REST",)) == [
                (hunger_goal, "low"), (hunger_goal, "high"),
            ]
            # Hunger remains a Goal, but cannot take a slot without a bound QUESTION.
            # REST is still actionable alongside the next waiting QUESTION.
            third = backend.selects[2]
            assert offered(third, ordinary=("REST",)) == [(CURIOSITY_GOAL, "low")]
            assert [run["question_goal"] for run in events(session, "RUN_ENDED")] == [hunger_goal]
            assert cap.question() is None and cap.goals[CURIOSITY_GOAL] is waiting

            backend.depth = QuestionDepth.LOW
            world.health = 18
            await session.perception.wait_through(world.publish())
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            assert offered(backend.selects[3], ordinary=("REST",)) == [(CURIOSITY_GOAL, "low")]
            (hunger, pig) = events(session, "RUN_ENDED")
            assert (hunger["question_goal"], pig["question_goal"]) == (hunger_goal, CURIOSITY_GOAL)
            assert len(backend.requests) == 2
            assert [json.loads(w["messages"][1]["content"])["goal"]["goal_id"]
                    for w in backend.requests] == [hunger_goal, CURIOSITY_GOAL]
            assert all(session.memory.inspect(run["question_id"]) for run in (hunger, pig))
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_equal_question_strength_keeps_existing_goal_id_priority(tmp_path):
    async def case():
        backend = DepthBackend(None)
        world = SeenWorld(("pig",), hunger=18, health=20, bread=0, apple=0)
        stop, worker, session = await running(tmp_path / "self", backend, world)
        try:
            await until(lambda: session.execution.defers == 1)
            (select,) = backend.selects
            choices = [c for c in select["options"].values() if c != "DEFER"]
            assert [(c["skill"]["target"], c["question_depth"]) for c in choices] == [
                (CURIOSITY_GOAL, "low"),
            ]
            assert not backend.requests and session.execution.capability.question() is not None
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())



@pytest.mark.parametrize("drop_representative", [True, False])
def test_question_reconsiders_only_when_higher_target_loses_sight(tmp_path, drop_representative):
    class SeenCells(SeenWorld):
        cells = snapshot_cells(FLOWER)

        async def observe(self):
            return replace(await super().observe(), environment_cells=self.cells)

    def targets(decision):
        return [c["skill"]["target"] for c in decision["options"].values() if c != "DEFER"]

    async def case():
        backend = DepthBackend(None)
        world = SeenCells((), hunger=20, health=20, bread=0, apple=0)
        stop, worker, session = await running(tmp_path / "self", backend, world)
        try:
            assert not backend.selects
            world.cells, world.kinds = snapshot_cells(AIR), ("pig",)
            await session.perception.wait_through(world.publish())
            await until(lambda: session.execution.defers == 1)
            assert targets(backend.selects[0]) == [CHANGE_GOAL]

            backend.depth = QuestionDepth.LOW
            if drop_representative:
                world.cells = ()  # No changed meter, new novelty, or unseen-cell assertion.
            else:
                world.kinds = ()  # The waiting lower-ranked target expired, not the represented one.
            await session.perception.wait_through(world.publish())
            if drop_representative:
                await until(lambda: len(events(session, "RUN_ENDED")) == 1)
                assert len(backend.selects) == 2
                assert targets(backend.selects[1]) == [CURIOSITY_GOAL]
                (end,) = events(session, "RUN_ENDED")
                assert end["reason"] == "QUESTION_REGISTERED"
                assert end["question_goal"] == CURIOSITY_GOAL and len(backend.requests) == 1
            for _ in range(3):
                await session.perception.wait_through(world.publish())
            await until(lambda: not session.execution.pending.is_set())
            assert len(backend.selects) == (2 if drop_representative else 1)
            assert len(backend.requests) == int(drop_representative)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())



def test_hunger_readiness_loss_unmasks_other_question_without_consuming_shortage(tmp_path):
    class HandWorld(SeenWorld):
        hand = 1

        def states(self):
            return super().states() + (State("HandReady", self.hand),)

    async def case():
        backend = DepthBackend(None)
        world = HandWorld(("pig",), hunger=4, health=20, bread=0, apple=0)
        stop, worker, session = await running(tmp_path / "self", backend, world)
        try:
            await until(lambda: session.execution.defers == 1)
            capability = session.execution.capability
            shortage = capability.exploration.target_need(FOOD_NEED)
            assert shortage.strength > 0 and capability.curiosity_question() is not None
            backend.depth = QuestionDepth.LOW
            world.hand = 0
            await session.perception.wait_through(world.publish())
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            (ended,) = events(session, "RUN_ENDED")
            assert ended["question_goal"] == CURIOSITY_GOAL
            held = capability.exploration.target_need(FOOD_NEED)
            assert held.opening_sequence == shortage.opening_sequence and not held.attempted
            assert capability.question() is None and len(backend.requests) == 1

            backend.depth = None
            world.hand = 1
            await session.perception.wait_through(world.publish())
            await until(lambda: len(backend.selects) == 3 and session.execution.defers == 1)
            assert capability.question().question_opening == shortage.opening_sequence
            assert question_levels(backend.selects[2]["options"]) == [("low", 1), ("high", 3)]
            assert len(backend.requests) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())



def test_food_shortage_signal_replaces_and_clears_through_normal_runtime(tmp_path, monkeypatch):
    class FoodWorld(SurvivalWorld):
        hand = 1
        busy = 0

        def states(self):
            original = tuple(
                state for state in super().states()
                if (state.type, state.subject) not in (("Inventory", "apple"), ("BodyBusy", "EAT"))
            )
            return (*original, State("Inventory", self.apple, "apple"),
                    State("HandReady", self.hand), State("BodyBusy", self.busy, "EAT"))

    async def case():
        backend = DepthBackend(None)
        world = FoodWorld(hunger=4, health=20, bread=0, apple=1)
        stop, worker, session = await running(tmp_path / "self", backend, world)
        try:
            await until(lambda: session.execution.defers == 1)
            cap = session.execution.capability
            schema = cap.exploration
            context = session.execution.cognition.context
            (initial,) = backend.selects
            assert [c["skill"]["target"] for c in initial["options"].values() if c != "DEFER"] == [
                "apple",
            ]
            assert schema.target_need(FOOD_NEED) is None

            def no_schema_update(*_args):
                raise AssertionError("read-only candidate compilation reentered Schema")

            with monkeypatch.context() as patch:
                patch.setattr(schema, "observe_target_need", no_schema_update)
                assert [c.skill.target for c in cap.candidates()] == ["apple"]
                assert context.compile(1) is None
                assert schema.target_need(FOOD_NEED) is None

            world.apple, world.hand = 0, 0
            await session.perception.wait_through(world.publish())
            assert schema.target_need(FOOD_NEED) is None
            world.hand, world.busy = 1, 1
            await session.perception.wait_through(world.publish())
            assert schema.target_need(FOOD_NEED) is None
            world.busy = None
            await session.perception.wait_through(world.publish())
            assert schema.target_need(FOOD_NEED) is None
            world.apple, world.busy = None, 0
            await session.perception.wait_through(world.publish())
            assert schema.target_need(FOOD_NEED) is None and not backend.requests

            backend.depth = QuestionDepth.HIGH
            world.apple = 0
            first_opening = world.publish()
            await session.perception.wait_through(first_opening)
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            record = schema.target_need(FOOD_NEED)
            assert record.opening_sequence == first_opening and record.strength == 0.8
            assert record.attempted
            (wire,) = backend.requests
            expected_need = dict(goal_id=FOOD_NEED.goal_id, target_type="Food")
            assert json.loads(wire["messages"][1]["content"])["missing_target"] == expected_need
            (run,) = events(session, "RUN_ENDED")
            item = session.memory.inspect(run["question_id"])["payload"]
            assert item["observation"]["missing_target"] == expected_need

            for _ in range(3):
                await session.perception.wait_through(world.publish())
                assert schema.target_need(FOOD_NEED) == record
            world.hunger = 2
            await session.perception.wait_through(world.publish())
            assert schema.target_need(FOOD_NEED) == replace(record, strength=0.9)
            world.apple = None
            await session.perception.wait_through(world.publish())
            assert schema.target_need(FOOD_NEED) == replace(record, strength=0.0)
            world.apple = 0
            await session.perception.wait_through(world.publish())
            assert schema.target_need(FOOD_NEED) == replace(record, strength=0.9)
            assert len(backend.requests) == 1

            # Food spotted during BUSY is not a newly executable alternative.
            world.busy, world.apple = 1, 1
            await session.perception.wait_through(world.publish())
            assert schema.target_need(FOOD_NEED) == replace(record, strength=0.0)
            world.apple = 0
            await session.perception.wait_through(world.publish())
            world.busy = 0
            await session.perception.wait_through(world.publish())
            assert schema.target_need(FOOD_NEED) == replace(record, strength=0.9)
            assert len(backend.requests) == 1

            backend.depth = None
            defers = session.execution.defers
            world.apple = 1
            await session.perception.wait_through(world.publish())
            assert schema.target_need(FOOD_NEED) is None
            await until(lambda: session.execution.defers > defers)
            backend.depth = QuestionDepth.HIGH
            world.apple = 0
            second_opening = world.publish()
            await session.perception.wait_through(second_opening)
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            assert schema.target_need(FOOD_NEED).opening_sequence == second_opening > first_opening
            assert len(backend.requests) == 2

            world.hunger = 20  # Clear the episode even without suddenly finding food.
            await session.perception.wait_through(world.publish())
            assert schema.target_need(FOOD_NEED) is None
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())



def test_native_busy_release_is_required_before_target_shortage(tmp_path):
    class NativeBusyWorld(SurvivalWorld):
        granted = False

        def __init__(self):
            super().__init__(hunger=4, health=20, bread=1, apple=0)
            self.sent = []

        def states(self):
            return (*super().states(), State("HandReady", 1))

        def confirmed_available(self, operation, self_id, session_id):
            return operation == "EAT" and self.identity == (self_id, session_id) and self.granted

        async def operate(self, operation, target, ref):
            assert (operation, target) == ("EAT", "bread")
            self.sent.append(ref)
            return Receipt(ref, None, "BUSY")

    async def case():
        backend, world = QuestionBackend(), NativeBusyWorld()
        stop, worker, session = await running(tmp_path / "self", backend, world)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            execution, p = session.execution, session.perception
            cap = execution.capability
            (ref,) = world.sent
            assert events(session, "RUN_ENDED")[0]["reason"] == "BUSY" and "EAT" in execution.busy
            assert p.confirmed("HandReady") and p.get("BodyBusy", "EAT").frame is None

            world.bread = 0
            absence = world.publish()
            await p.wait_through(absence)
            await until(lambda: not execution.pending.is_set())
            assert cap.exploration.target_need(FOOD_NEED) is None and cap.question() is None
            assert len(backend.selects) == 1 and not backend.requests

            world.granted = True
            execution.recheck_body_availability(ref, p.body_epoch)
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            assert "EAT" not in execution.busy and p.body_sequence == absence
            question = events(session, "RUN_ENDED")[-1]
            assert question["question_goal"] == FOOD_NEED.goal_id and len(backend.requests) == 1
            assert cap.exploration.target_need(FOOD_NEED).opening_sequence == absence
            assert world.sent == [ref]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())
