"""Actual Context keeps qualified ordinary defense choices and bounded evidence."""
import json
from dataclasses import replace
from types import SimpleNamespace

from relay_v02.calibration import calibration_inputs
from relay_v02.decision import (
    COMBAT_GOAL,
    HUNGER_GOAL,
    THREAT_GOAL,
    Candidate,
    Capability,
    Context,
    Schema,
    attack_skill,
)
from relay_v02.equipment import EquipmentView
from relay_v02.memory import INNATE
from relay_v02.perception import DamageEvent, Frame, NearbySubject, Perception, State
from relay_v02.state import Continuity, Soul, Understanding
from relay_v02.walk import WalkView


def context_with_defense(*, attributed=True, reachable=True, retreat=True):
    p = Perception("self", "session")
    memory = SimpleNamespace(
        classify=INNATE["mock"].get,
        classified=lambda category: tuple(k for k, v in INNATE["mock"].items() if v == category),
    )
    cap = Capability(p, memory)
    cap.operations = frozenset(("ATTACK", "MOVE"))
    schema = cap.exploration = Schema(cap.replace, danger_known=lambda _, hint: hint)
    p.subscribe(schema.rules, schema.observe)
    p.subscribe_frames(schema.observe_surroundings)

    def frame(seq, hp, x):
        return Frame(
            p.self_id, p.session_id, seq, seq * 1000,
            (State("BodyHealth", hp), State("BodyHunger", 20), State("Stationary", 1),
             State("Threat", 1), State("StepTarget", seq), State("StepOpen", int(retreat)),
             State("AtStep", 0), State("HandReady", int(reachable)), State("NearbyReady", 1),
             State("BodyInWater", 0), State("BodySubmerged", 0)),
            nearby_subjects=(NearbySubject(7, 1, "fixture", (x, 0., 0.), True),
                             NearbySubject(9, 1, "other_fixture", (1., 0., 0.), True)),
            nearby_subjects_complete=True, nearby_subjects_range=16,
            subject_origin=(0., 0., 0.), subject_scope=("minecraft:overworld", 1),
            equipment=EquipmentView((0,) * 40),
            walk=WalkView("left", origin_xz=(0., 0.), direction_xz=(-1., 0.),
                          retreat_clearance=True) if retreat else None,
            attack_offers=(("fixture", "7:1"),) if reachable else (),
        )

    assert p.receive(frame(16, 16, 2.))
    damage = DamageEvent(7, 1) if attributed else DamageEvent()
    assert p.receive(Frame(p.self_id, p.session_id, 17, 17000, (), damage=damage))
    assert p.receive(frame(18, 12, 1.5))
    return Context(SimpleNamespace(
        soul=Soul("Choose carefully."), understanding=Understanding.initial([]),
        continuity=Continuity(),
    ), cap)


def _read_context(ctx, max_chars=4096):
    prompt, options, _ = ctx.compile(max_chars)
    body = json.loads(prompt)
    assert len(prompt) <= max_chars
    assert tuple(body["options"]) == tuple(options)
    assert body["options"][next(reversed(options))] == "DEFER"
    return body, options


def _tactics(options):
    return {c.skill.operation: c for c in options.values() if c}


def test_comparison_bound_to_actual_attack_opponent_not_nearest_and_no_policy_veto():
    learned = context_with_defense(attributed=True)
    unknown = context_with_defense(attributed=False)
    known_body, known_options = _read_context(learned)
    unknown_body, unknown_options = _read_context(unknown)

    assert known_body["current"]["health"] == unknown_body["current"]["health"] == 12
    assert known_body["soul"] == unknown_body["soul"] == "Choose carefully."
    for options in (known_options, unknown_options):
        tactics = _tactics(options)
        assert set(tactics) == {"MOVE", "ATTACK"}
        assert tactics["MOVE"].action_motive == "RETREAT"
        assert tactics["MOVE"].goal_id == THREAT_GOAL
        assert tactics["ATTACK"].goal_id == COMBAT_GOAL
        assert tactics["ATTACK"].skill.target == "7:1"
    assert _tactics(known_options)["ATTACK"].score < _tactics(unknown_options)["ATTACK"].score

    current = known_body["subject_appraisal"][0]
    assert current["subject"] == "7:1"  # 9:1 is nearer but has no attack offer.
    assert current["combat"] == "UNFAVORABLE" and current["combat_confidence"] > 0
    assert current["observed_net_hp_loss"] == 4
    assert current["motion"] == "HIGHER"
    assert current["motion_basis"] == "OBSERVED_DISPLACEMENT"
    assert current["power"] == "UNKNOWN" and current["difficulty"] == "UNKNOWN"
    assert unknown_body["subject_appraisal"][0]["combat"] == "UNKNOWN"
    assert unknown_body["subject_appraisal"][0].get("observed_net_hp_loss") is None
    assert [r["subject"] for r in known_body["subject_appraisal"]].count("7:1") == 1


def test_neither_comparison_nor_confidence_creates_an_unqualified_tactic():
    for kwargs, expected in ((dict(reachable=False), {"MOVE"}),
                             (dict(retreat=False), {"ATTACK"})):
        ctx = context_with_defense(**kwargs)
        _, options = _read_context(ctx)
        assert set(_tactics(options)) == expected


def test_comparison_does_not_make_otherwise_fitting_pair_unpresentable():
    ctx = context_with_defense()
    comparison = ctx._defense_projection
    ctx._defense_projection = lambda _: ()
    body, options, _ = ctx._prepare_select(4096)
    tight = len(json.dumps(body, ensure_ascii=False, separators=(",", ":")))
    ctx._defense_projection = comparison
    tight_body, tight_options = _read_context(ctx, tight)
    assert set(_tactics(tight_options)) == {"MOVE", "ATTACK"}
    assert "subject_appraisal" not in tight_body
    ample_body, ample_options = _read_context(ctx, tight + 512)
    assert ample_options == options
    assert ample_body["subject_appraisal"][0]["combat"] == "UNFAVORABLE"


def test_v12_additional_probe_uses_actual_current_comparison_and_same_finite_labels():
    selections, replies = calibration_inputs()
    assert len(selections) == 4 and len(replies) == 4
    prompt, labels = selections[-1]
    body = json.loads(prompt)
    assert labels == ("A", "B", "C")
    assert {r["skill"]["operation"] for r in body["options"].values() if r != "DEFER"} == {"MOVE", "ATTACK"}
    row = body["subject_appraisal"][0]
    assert row["subject"] == next(r["skill"]["target"] for r in body["options"].values()
                                  if r != "DEFER" and r["skill"]["operation"] == "ATTACK")
    assert row["combat"] == "UNFAVORABLE" and row["observed_net_hp_loss"] == 4


def test_appraisal_parent_closure_only_releases_exact_scope_and_confirmed_child_boundary():
    # A settled or definitely unissued child is a new judgment, not an
    # uncertain physical effect. Context still needs an ordinary eligible
    # candidate first; this test isolates its last-action screen.
    ctx = context_with_defense()
    cap = ctx.capability
    p = cap.perception
    scope = (p.self_id, p.session_id, p.body_epoch, cap.motive_scope())
    candidate = Candidate(replace(attack_skill("7:1", mob=True), profile="AUTOMATIC"),
                          HUNGER_GOAL, .5, hunt_scope=scope)
    current = cap.current(include_episode=True)
    row = dict(skill_id="ATTACK", target="7:1", run_id="parent", outcome=None,
               reason="AUTOMATIC_REAPPRAISAL", before_sequence=16, after_sequence=18,
               before=current, after=current, automatic_hunt_scope=scope,
               combat_reappraisal={"observed_sequence": 18},
               automatic_last_child_outcome=None, automatic_last_child_reason="STALE_TARGET")

    def excluded(**updates):
        recent = (dict(session_id=p.session_id, payload={**row, **updates}),)
        return ctx._excluded_repeat(candidate, current, recent)

    assert excluded() is None
    assert excluded(automatic_last_child_reason="STALE_BINDING") is None
    assert excluded(automatic_last_child_outcome="SUCCESS", automatic_last_child_reason="OBSERVED_HIT") is None
    assert excluded(automatic_last_child_outcome="UNKNOWN", automatic_last_child_reason="HOLD")
    assert excluded(automatic_hunt_scope=("wrong",))
    assert excluded(combat_reappraisal=None)
