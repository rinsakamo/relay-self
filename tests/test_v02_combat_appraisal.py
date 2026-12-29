"""Game-only bounded, source-correlated appraisal and historical evidence."""
from dataclasses import replace

from relay_v02.equipment import EquipmentView
from relay_v02.experience_confidence import OBSERVED_HALF_LIFE_MS, combat_band
from relay_v02.memory import memory
from relay_v02.perception import DamageEvent, Frame
from relay_v02.subject_appraisal import SubjectAppraisal
from test_v02_dream_experience_memory import SCOPE, event
from test_v02_experience_confidence import COND
from test_v02_subject_appraisal import frame


def sample(seq, *, hp=20, dangerous=True, equipment=True, **kwargs):
    f, facts = frame(seq, hp=hp, hint=dangerous, **kwargs)
    return replace(f, equipment=EquipmentView((0,) * 40) if equipment else None), facts


def observe(a, seq, **kwargs):
    f, facts = sample(seq, **kwargs)
    a.observe(f, facts)
    return f


def damage(a, seq, source=7, birth=1):
    a.observe(Frame("self", "session", seq, seq * 200, (),
                    damage=DamageEvent(source, birth) if source is not None else DamageEvent()), {})


def test_confirmed_damage_is_contextual_disadvantage_and_decays():
    a = SubjectAppraisal(lambda _, hint: hint)
    observe(a, 1)
    first = a.combat_signature("7:1")
    assert first == ("UNKNOWN", 0, "HIGH", "UNKNOWN")
    damage(a, 2)
    observe(a, 3, hp=8)
    altered = a.combat_signature("7:1")
    assert altered[:3] == ("UNFAVORABLE", 2, "LOW")
    assert a.combat_deteriorated(first, altered)
    row = a.view("7:1")[0]
    assert row["power"] == "UNKNOWN"
    assert row["combat_basis"] == "OBSERVED_EXCHANGE_NOT_MAX_POWER"
    observe(a, 4, hp=8)
    assert not a.combat_deteriorated(altered, a.combat_signature("7:1"))
    f, facts = sample(5, hp=8)
    a.observe(replace(f, observed_at=7 * OBSERVED_HALF_LIFE_MS), facts)
    assert a.combat_signature("7:1")[:2] == ("UNKNOWN", 0)
    assert "observed_net_hp_loss" not in a.view("7:1")[0]


def test_significant_confidence_jump_only_triggers_reappraisal():
    a = SubjectAppraisal(lambda *_: True)
    weak = ("UNFAVORABLE", 1, "HIGH", "UNKNOWN")
    stronger = ("UNFAVORABLE", 2, "HIGH", "UNKNOWN")
    strong = ("UNFAVORABLE", 3, "HIGH", "UNKNOWN")
    assert not a.combat_deteriorated(weak, stronger)
    assert a.combat_deteriorated(weak, strong)
    assert not a.combat_deteriorated(strong, strong)
    assert not a.combat_deteriorated(strong, weak)
    assert not a.combat_deteriorated(("UNFAVORABLE", 2, "HIGH", "SIMILAR"),
                                     ("UNFAVORABLE", 2, "HIGH", "HIGHER"))


def test_hit_no_loss_weak_and_passive_or_unknown_hit_is_not_superiority():
    a = SubjectAppraisal(lambda _, hint: hint)
    observe(a, 1)
    for i in range(6):
        ctx = a.combat_context("7:1")
        before = observe(a, i * 2 + 2)
        after = observe(a, i * 2 + 3)
        assert a.note_combat_hit("7:1", context=ctx, before_frame=before, settled=after,
                                 issued_sequence=before.sequence, observed_sequence=after.sequence)
    assert a.combat_signature("7:1")[:2] == ("FAVORABLE", 1)
    ctx = a.combat_context("7:1")
    assert not a.note_combat_hit("7:1", context=ctx, before_frame=before, settled=after,
                                 issued_sequence=before.sequence, observed_sequence=after.sequence)
    b = SubjectAppraisal(lambda _, hint: hint)
    observe(b, 1, dangerous=False)
    ctx = b.combat_context("7:1")
    before, after = observe(b, 2, dangerous=False), observe(b, 3, dangerous=False)
    assert not b.note_combat_hit("7:1", context=ctx, before_frame=before, settled=after,
                                 issued_sequence=2, observed_sequence=3)
    assert b.combat_signature("7:1")[:2] == ("UNKNOWN", 0)


def test_historical_same_kind_comparison_is_not_current_individual_observation():
    a = SubjectAppraisal(lambda _, hint: hint)
    a.configure_combat(lambda *_: (0., .35))
    observe(a, 1)
    assert a.view("7:1")[0]["combat_basis"] == "PAST_COMPARABLE_EXCHANGE_CURRENT_UNVERIFIED"
    damage(a, 2)
    observe(a, 3, hp=12)
    assert a.view("7:1")[0]["combat_basis"] == "MIXED_CURRENT_PAST_EXCHANGE_NOT_MAX_POWER"
    observe(a, 4, birth=2)
    assert a.view("7:2")[0]["combat_basis"] == "PAST_COMPARABLE_EXCHANGE_CURRENT_UNVERIFIED"


def test_armor_change_invalidates_local_combat_evidence():
    a = SubjectAppraisal(lambda _, danger: danger)
    observe(a, 1)
    damage(a, 2)
    observe(a, 3, hp=9)
    assert a.combat_signature("7:1")[:2] == ("UNFAVORABLE", 2)
    new, facts = sample(4, hp=9)
    a.observe(replace(new, equipment=EquipmentView((1,) + (0,) * 39)), facts)
    assert a.combat_signature("7:1")[:2] == ("UNKNOWN", 0)
    assert "observed_net_hp_loss" not in a.view("7:1")[0]


def test_unknown_damage_and_changed_scope_never_create_exchange():
    a = SubjectAppraisal(lambda _, hint: hint)
    observe(a, 1)
    damage(a, 2, None)
    observe(a, 3, hp=8)
    assert a.combat_signature("7:1")[:2] == ("UNKNOWN", 0)
    ctx = a.combat_context("7:1")
    before = observe(a, 4, hp=8)
    damage(a, 5)
    after = observe(a, 6, hp=8)  # actual source but no measured loss
    assert not a.note_combat_hit("7:1", context=ctx, before_frame=before, settled=after,
                                 issued_sequence=4, observed_sequence=6)
    assert a.combat_signature("7:1")[:2] == ("UNKNOWN", 0)
    ctx = a.combat_context("7:1")
    before = observe(a, 7, hp=8)
    after = observe(a, 8, hp=8, water=1)
    assert not a.note_combat_hit("7:1", context=ctx, before_frame=before, settled=after,
                                 issued_sequence=7, observed_sequence=8)
    observe(a, 9, hp=8, birth=2)
    assert a.combat_signature("7:1") is None


def test_same_numeric_ref_with_changed_kind_cannot_relabel_damage_experience():
    a = SubjectAppraisal(lambda _, hint: hint)
    saved = []
    a.configure_combat(sink=lambda _, row: saved.append(row))
    observe(a, 1)
    damage(a, 2)
    f, facts = sample(3, hp=8)
    a.observe(replace(f, nearby_subjects=(replace(f.nearby_subjects[0], kind="other"),)), facts)
    assert a.combat_signature("7:1")[:2] == ("UNKNOWN", 0)
    assert not saved


def test_durable_scope_condition_decay_and_duplicate_readback(tmp_path):
    f, _ = sample(3, hp=8)
    row = dict(operation="COMBAT", subject="7:1", kind="fixture", condition=COND,
               observed_at=f.observed_at, observed_sequence=3, issued_sequence=2,
               before_hp=20, after_hp=8, basis="OBSERVED_SOURCE_HP_LOSS")
    with memory(tmp_path, "self", seed={}) as db:
        for _ in range(2):
            db.accept_combat_observation(SCOPE, row)
            db._store(*db.queue.get_nowait())
        assert db.combat_judgement(SCOPE, "7:1", "fixture", COND, 600) == (0., 1.)
        assert db.combat_judgement(SCOPE, "7:1", "fixture", COND, 600, 600) == (0., 0.)
        assert db.combat_judgement(SCOPE, "7:2", "fixture", COND, 600) == (0., .35)
        assert db.combat_judgement(SCOPE, "7:1", "other", COND, 600) == (0., 0.)
        assert db.combat_judgement(SCOPE, "7:1", "fixture", COND.replace("empty", "armor", 1), 600) == (0., 0.)
        assert db.combat_judgement(replace(SCOPE, level="other"), "7:1", "fixture", COND, 600) == (0., 0.)
        assert combat_band(*db.combat_judgement(SCOPE, "7:1", "fixture", COND,
                                                600 + 7 * OBSERVED_HALF_LIFE_MS)) == ("UNKNOWN", 0)
        hit = event(SCOPE, target="7:1", outcome="SUCCESS", reason="OBSERVED_HIT", evidence={"after": 6})
        hit["payload"].update(operation="ATTACK", skill_id="ATTACK", before_sequence=4, after_sequence=6,
            combat_judgement={**row, "scope": SCOPE.key, "observed_sequence": 6, "issued_sequence": 5,
                              "observed_at": 600, "before_hp": 8, "after_hp": 8, "basis":"OBSERVED_HIT_NO_NET_LOSS"})
        db._store(hit, SCOPE)
        assert db.combat_judgement(SCOPE, "7:1", "fixture", COND, 600) == (.25, 1.)
        db.commit()
    with memory(tmp_path, "self") as db:
        assert db.combat_judgement(SCOPE, "7:1", "fixture", COND, 600) == (.25, 1.)
        queries = []
        db._db.set_trace_callback(queries.append)
        for at in range(600, 900):
            db.combat_judgement(SCOPE, "7:1", "fixture", COND, at)
        assert not queries
