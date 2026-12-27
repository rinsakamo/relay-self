"""An observed motive is not an extra operation, budget obligation, or scheduler."""

import asyncio
import json
from types import SimpleNamespace

from relay_v02.decision import (
    SLEEP_GOAL,
    THREAT_GOAL,
    Capability,
    Cognition,
    Context,
    Goal,
    Schema,
)
from relay_v02.perception import Frame, Perception, State
from relay_v02.plugins import MockBackend
from relay_v02.storage import create, restore
from relay_v02.think import NeedTargetType


def fixture(tmp_path, *, playable=True):
    root = tmp_path / "self"
    create(root, "私は周りをよく見る。", [])
    state = restore(root)
    perception = Perception(state.self_id, "session")
    cap = Capability(perception, None)
    cap.operations = frozenset({"MOVE", "REST"} if playable else ())
    cap.exploration = schema = Schema(cap.replace)
    perception.subscribe(schema.rules, schema.observe)
    perception.receive(Frame(state.self_id, "session", 2, 1000, (
        State("BodyHealth", 16), State("BodyHunger", 20), State("Stationary", 1),
        State("NearbyReady", 1), State("Threat", 0), State("AtStep", 0),
        State("StepOpen", 1), State("StepTarget", 2), State("HandReady", 1),
        State("Inventory", 1, "bread"),
    )))
    return cap, Context(state, cap)


def add_motives(cap):
    # High artificial strengths exercise rank preservation independently of
    # the small provisional strengths used by the actual observed motives.
    for i in range(6):
        cap.replace(Goal(f"advisory:{i}:self", 0.9, f"観測した要素 {i}", 2, advisory=True))


def test_unbound_goals_stay_current_without_starving_actions_or_spending_required_budget(tmp_path):
    cap, context = fixture(tmp_path)
    initial, options, _ = context.compile(4096)
    assert [c.skill.skill_id for c in options.values() if c] == ["REST", "MOVE"]
    add_motives(cap)
    assert all(f"advisory:{i}:self" in cap.goals for i in range(6))

    generous, same, _ = context.compile(4096)
    # Even a large character budget doesn't prove spare backend tokens.
    assert generous == initial and same == options
    packet = json.loads(generous)
    assert list(packet["options"].values())[-1] == "DEFER"
    assert not any(g["goal_id"].startswith("advisory:") for g in packet["goals"])
    tight, same, _ = context.compile(len(initial))
    assert same == options and tight == initial


def test_no_skill_bound_to_the_goals_means_no_backend_call(tmp_path):
    cap, context = fixture(tmp_path, playable=False)
    add_motives(cap)

    class NoCall(MockBackend):
        async def select(self, *_):
            raise AssertionError("a passive goal cannot start SELECT")

    async def case():
        cog = Cognition(context, NoCall(), asyncio.Event())
        assert context.compile(4096) is None
        assert await cog.decide() is None
        assert len([g for g in cap.goals.values() if g.advisory]) == 6

    asyncio.run(case())



def test_unbound_survival_and_private_episode_do_not_enter_select_or_pick(tmp_path):
    cap, context = fixture(tmp_path)
    cap.operations |= {"EAT"}
    cap.memory = SimpleNamespace(classify=lambda _: NeedTargetType.FOOD,
                             classified=lambda category: ("bread", "apple") if category == "Food" else ())
    pick = SimpleNamespace(goal_id="hunger:SATISFY_HUNGER:self")
    select = context.compile(4096)
    selection = context.compile(4096, pick)
    assert select is not None and selection is not None
    cap.replace(Goal(THREAT_GOAL, 0.95, "未解決の危険", 2))
    cap.replace(Goal(SLEEP_GOAL, 0.4, "まだ寝床がない", 2))
    cap.exploration.fatigue.opening = 2
    assert {THREAT_GOAL, SLEEP_GOAL} <= cap.goals.keys()
    assert cap.current(include_episode=True)["fatigue_opening"] == 2
    assert context.compile(4096) == select
    assert context.compile(4096, pick) == selection
