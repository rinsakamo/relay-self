"""Normal B choices depend on the current body, not a previous or partial view."""

import asyncio
import json
from dataclasses import replace

import pytest

from relay_v02.chat import Speech
from relay_v02.decision import Capability, Context, Schema
from relay_v02.execution import Action
from relay_v02.memory import memory
from relay_v02.perception import DamageEvent, Frame, Perception, State
from relay_v02.plugins import Ref
from relay_v02.storage import create, restore


@pytest.fixture
def scene(tmp_path):
    root = tmp_path / "self"
    create(root, "CPU fixture", [])
    state = restore(root)
    p = Perception(state.self_id, "00000000-0000-4000-8100-000000000002")
    with memory(root, p.self_id) as db:
        cap = Capability(p, db)
        cap.exploration = schema = Schema(cap.replace)
        p.subscribe(schema.rules, schema.observe)
        p.subscribe_frames(schema.observe_surroundings)
        ctx = Context(state, cap)
        notices = []
        dispose = ctx.subscribe(lambda: notices.append(p.sequence))
        try:
            yield p, cap, ctx, notices
        finally:
            dispose()


def body(p, n, *states):
    return Frame(p.self_id, p.session_id, n, n, states)


def npc(p, n, entity=7, since=1, hand=1, nearby=1):
    return body(
        p,
        n,
        State("Threat", 1),
        State("HostileEntity", entity),
        State("HostileInReach", 1),
        State("HostileSeenSince", since),
        State("HandReady", hand),
        State("NearbyReady", nearby),
    )


def rejected(cap, skill):
    class Trap:
        async def operate(self, *_):
            pytest.fail("stale selection dispatched")

    p = cap.perception
    result = asyncio.run(Action(Trap(), cap).run(skill, Ref(p.self_id, p.session_id, "r", "q")))
    assert result.outcome is None and result.reason == "STALE_BINDING"


@pytest.mark.parametrize("change", ["id", "since", "future", "missing", "hand", "nearby", "death"])
def test_only_joint_current_npc_binding_survives_speech_not_replacement(scene, change):
    p, cap, ctx, _ = scene
    cap.operations = {"ATTACK"}
    assert p.receive(body(p, 1, State("Threat", 1)))
    assert not list(cap.candidates())
    assert p.receive(npc(p, 2))
    skill = ctx.compile(4096)[1]["A"].skill
    assert skill.operation == "ATTACK" and skill.target == "7:1"
    assert p.receive(replace(body(p, 3), speech=(Speech(3, "一緒に帰る？", "A", "here"),)))
    assert p.body_sequence == 2 and ctx.compile(4096)[1]["A"].skill == skill
    assert not p.receive(replace(npc(p, 4, entity=9), session_id="other"))
    assert not p.receive(npc(p, 3, entity=9))
    assert ctx.compile(4096)[1]["A"].skill == skill

    next_frame = {
        "id": npc(p, 4, entity=9, since=4),
        "since": npc(p, 4, since=4),
        "future": npc(p, 4, since=5),
        "missing": body(p, 4, State("Threat", 1)),
        "hand": npc(p, 4, hand=None),
        "nearby": npc(p, 4, nearby=None),
        "death": replace(body(p, 4, State("BodyHealth", 0)), body_change="DIED"),
    }[change]
    assert p.receive(next_frame)
    rejected(cap, skill)
    if change in ("id", "since"):
        assert ctx.compile(4096)[1]["A"].skill.target == ("9:4" if change == "id" else "7:4")
    else:
        assert ctx.compile(4096) is None
    if change == "death":
        inactive = npc(p, 5)
        assert p.receive(
            replace(
                inactive,
                body_change="RESTORED",
                percepts=(State("BodyHealth", 20), *inactive.percepts),
            )
        )
        assert ctx.compile(4096) is None
        assert p.receive(npc(p, 6, since=6))
        assert ctx.compile(4096)[1]["A"].skill.target == "7:6"


def test_both_readiness_facts_share_one_targeted_trigger(scene):
    p, cap, ctx, notices = scene
    cap.operations = {"ATTACK"}
    assert p.receive(npc(p, 1, hand=None, nearby=None))
    notices.clear()
    assert p.receive(npc(p, 2, hand=None))
    assert not notices and ctx.compile(4096) is None
    assert p.receive(npc(p, 3))
    assert notices == [3] and ctx.compile(4096)[1]["A"].skill.operation == "ATTACK"
    assert p.receive(npc(p, 4, hand=None, nearby=None))
    assert p.receive(npc(p, 5))
    assert notices == [3, 5]


def test_regrant_obeys_same_fallback_as_select_and_withdrawn_body_never_dispatches(scene):
    p, cap, ctx, notices = scene
    cap.operations = {"EAT"}

    def feed(n, hand):
        assert p.receive(
            body(
                p,
                n,
                State("BodyHealth", 1),
                State("Stationary", 1),
                State("ReturnMargin", 1),
                State("BodyHunger", 6),
                State("Inventory", 1, "bread"),
                State("HandReady", hand),
                State("NearbyReady", 1),
            )
        )

    feed(1, None)
    assert ctx.compile(4096) is None
    notices.clear()
    feed(2, 1)
    selected = ctx.compile(4096)[1]["A"].skill
    assert selected.operation == "EAT" and notices == [2]
    cap.operations.add("REST")
    feed(3, None)
    rejected(cap, selected)
    feed(4, 1)
    options = ctx.compile(4096)[1]
    assert [c.skill.operation for c in options.values() if c] == ["EAT", "REST"]
    # A usable second Goal can rearm; the unbound return Goal no longer takes a seat.
    assert notices == [2, 4]


@pytest.mark.parametrize("unknown_or_present", [None, 1])
def test_threat_changed_after_rest_selection_blocks_the_queued_wait(scene, unknown_or_present):
    p, cap, ctx, notices = scene
    cap.operations = {"REST"}
    assert p.receive(
        body(
            p,
            1,
            State("BodyHealth", 10),
            State("Stationary", 1),
            State("Threat", 0),
            State("NearbyReady", 1),
        )
    )
    selected = ctx.compile(4096)[1]["A"].skill
    assert p.receive(body(p, 2, State("Threat", unknown_or_present)))
    rejected(cap, selected)
    assert ctx.compile(4096) is None
    notices.clear()
    assert p.receive(body(p, 3, State("Threat", 0)))
    assert notices == [3] and ctx.compile(4096)[1]["A"].skill == selected


@pytest.mark.parametrize("outcome", ["FAILED", "UNKNOWN"])
def test_projection_never_retries_or_erases_an_uncertain_or_failed_outcome(scene, outcome):
    p, cap, ctx, _ = scene
    cap.operations = {"EAT"}
    assert p.receive(
        body(p, 1, State("BodyHealth", 20), State("BodyHunger", 10), State("Inventory", 1, "bread"))
    )
    original = cap.current()
    ctx.state.continuity.record(
        p.session_id,
        "RUN_ENDED",
        "Execution",
        dict(
            run_id="00000000-0000-4000-8100-000000000001",
            skill_id="EAT",
            target="bread",
            version=1,
            before=original,
            after=original,
            before_sequence=1,
            after_sequence=1,
            reason="NO_EFFECT" if outcome == "FAILED" else "HOLD",
            outcome=outcome,
        ),
    )
    for limit in (487, 975, 2141):
        assert ctx.compile(limit) is None
    assert p.receive(body(p, 2, State("BodyHunger", 8)))
    for limit in (487, 975, 2141):
        prompt = json.loads(ctx.compile(limit)[0])
        recent = prompt["recent"][0]
        assert recent.get("payload", recent)["outcome"] == outcome
        assert recent.get("payload", recent)["reason"] == (
            "NO_EFFECT" if outcome == "FAILED" else "HOLD"
        )
    assert ctx.compile(64) is None


@pytest.mark.parametrize("second,limit", [(False, 487), (True, 975)])
def test_optional_history_does_not_displace_soul_goals_choices_or_defer(scene, second, limit):
    from relay_v02.state import Soul

    p, cap, ctx, _ = scene
    ctx.state.soul = Soul("仲間のことも気にしながら、元気に過ごしたい。")
    cap.operations = {"EAT", "REST"}
    assert p.receive(body(
        p, 1, State("BodyHealth", 14 if second else 20), State("BodyHunger", 11),
        State("Inventory", 1, "bread"), State("Inventory", 0, "apple"),
        State("Stationary", 1 if second else None),
        State("HandReady", 1), State("NearbyReady", 1),
    ))
    expected = json.loads(ctx.compile(limit)[0])
    assert len(expected["options"]) == (3 if second else 2)
    current = cap.current()
    ctx.state.continuity.record(
        p.session_id, "RUN_ENDED", "Execution",
        dict(
            run_id="00000000-0000-4000-8100-000000000001",
            skill_id="EAT_FOOD", target="Food", bound_target="bread", version=1,
            before=dict(current, hunger=6, bread=2), after=current,
            before_sequence=1, after_sequence=1, reason="OBSERVED_CONSUMPTION",
            outcome="SUCCESS", native_evidence={"before": 2, "ack": 3, "after": 4},
        ),
    )
    generous = ctx.compile(4096)[0]
    original = ctx.state.continuity.recent()[0]
    assert json.loads(generous)["recent"] == [original]
    small = ctx.compile(limit)[0]
    assert len(small) <= limit
    assert json.loads(small) == expected
    assert ctx.compile(4096)[0] == generous
    assert ctx.state.continuity.recent() == [original]
    assert ctx.compile(64) is None


def test_unknown_damage_needs_body_anchor_and_does_not_survive_death_or_respawn(scene):
    p, cap, ctx, _ = scene
    with pytest.raises(ValueError, match="invalid damage occurrence"):
        p.receive(replace(body(p, 1), damage=DamageEvent()))
    assert p.sequence == -1
    cap.operations = {"ATTACK"}
    assert p.receive(npc(p, 1))
    assert p.receive(replace(body(p, 2), damage=DamageEvent()))
    assert p.receive(replace(body(p, 3, State("BodyHealth", 0)), body_change="DIED"))
    assert not p.receive(replace(body(p, 4), damage=DamageEvent()))
    restored = npc(p, 5, since=5)
    assert p.receive(replace(
        restored, body_change="RESTORED", percepts=restored.percepts + (State("BodyHealth", 20),)
    ))
    prompt, options, _ = ctx.compile(4096)
    assert options["A"].skill.target == "7:5"
    assert "recent_damage" not in json.loads(prompt)


def test_optional_damage_does_not_replace_ordinary_context_or_options_under_budget(scene):
    p, cap, ctx, _ = scene
    assert p.receive(npc(p, 1))
    assert p.receive(replace(body(p, 2), damage=DamageEvent()))
    assert ctx.compile(4096) is None  # No eligible decision, without clearing the occurrence.
    cap.operations = {"ATTACK"}
    prompt, _, _ = ctx.compile(4096)
    assert json.loads(prompt)["recent_damage"]["observed_source"] is None

    ordinary, expected, _ = ctx.compile(4096)
    assert p.receive(replace(body(p, 3), damage=DamageEvent()))
    prompt, options, _ = ctx.compile(len(ordinary))
    assert prompt == ordinary and options == expected
    assert "recent_damage" not in json.loads(ctx.compile(4096)[0])
