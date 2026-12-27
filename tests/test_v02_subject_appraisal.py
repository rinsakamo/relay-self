"""Direct tests of the same Schema-local evaluation used by Runtime."""
from relay_v02.perception import DamageEvent, Frame, NearbySubject, State
from relay_v02.subject_appraisal import SubjectAppraisal


def frame(seq, *, distance=8., hint=None, origin=(0.,0.,0.), birth=1,
          hp=20, scope=("overworld",1), water=0, complete=True, empty=False,
          session="session"):
    facts = {"BodyHealth": hp, "BodyInWater": water, "BodySubmerged": 0}
    row = NearbySubject(7, birth, "fixture", (distance, 0., 0.), hint)
    return Frame("self", session, seq, seq*200, tuple(State(k,v) for k,v in facts.items()),
                 nearby_subjects=() if empty else (row,), nearby_subjects_complete=complete,
                 nearby_subjects_range=16., subject_origin=origin, subject_scope=scope), facts


def accept(appraisal, seq, **kw):
    return appraisal.observe(*frame(seq, **kw))


def test_comparison_is_observed_not_max_ability_and_scope_bound():
    a = SubjectAppraisal(lambda _, hint:hint)
    accept(a, 1, distance=8.,hint=False)
    assert a.view("subject:7:1")[0]["motion"] == "UNKNOWN"
    accept(a, 2, distance=9., origin=(.25,0.,0.), hint=False)
    row = a.view("subject:7:1")[0]
    assert row["motion"]=="HIGHER" and row["motion_basis"]=="OBSERVED_DISPLACEMENT"
    assert a.observe(*frame(3, distance=9.,origin=(.25,0.,0.),hint=False,
                             scope=("other",2))).danger_status == 0
    assert a.view()[0]["motion"] == "UNKNOWN"
    accept(a,4, distance=9., birth=4, scope=("other",2),hint=None)
    assert not a.view("subject:7:1") and a.view()[0]["motion"]=="UNKNOWN"


def test_unknown_approach_reassessment_no_micro_jitter():
    a=SubjectAppraisal(lambda _,hint:hint)
    first=accept(a,1,distance=12.)
    assert first.changed and first.danger_status is None
    second=accept(a,2,distance=2.)
    assert second.changed and second.uncertain_closing and second.danger_status is None
    # Establish a stable basis then jitter under the observation-resolution
    # margin (avoid counting target displacement as comparison evidence).
    a=SubjectAppraisal(lambda _,hint:hint)
    accept(a,1,distance=6.84,hint=True,origin=None,scope=None)
    changes=[accept(a,i,distance=6.84+(.18 if i%2 else -.18),hint=True,
                    origin=None,scope=None).changed for i in range(2,43)]
    assert sum(changes)==0


def test_harm_current_context_and_occlusion_identity():
    a=SubjectAppraisal(lambda _,hint:hint)
    accept(a,1,distance=3.,hp=20)
    result=a.observe(Frame("self","session",2,400,(),damage=DamageEvent(7,1)),{})
    assert result.danger_status==1 and result.pressure==.95
    accept(a,3,distance=3.,hp=15)
    assert a.view()[0]["observed_net_hp_loss"]==5
    hidden=accept(a,4,empty=True,complete=False,hp=15)
    assert hidden.danger_status is None and not hidden.danger_subjects
    assert a.view()[0]["current"]=="UNKNOWN" and not a.view("subject:7:1")
    accept(a,5,distance=3.,hp=15)
    assert a.view()[0]["danger"]=="OBSERVED_HARM"
    accept(a,6,distance=3.,birth=6,hp=15)
    assert a.view()[0]["danger"] == "UNKNOWN"


def test_conditional_failed_approach_and_requalification():
    a=SubjectAppraisal(lambda _,hint:hint)
    accept(a,1,hint=False)
    rev=a.revision
    assert a.note_attempt("subject:7:1","ROUTE_UNCONFIRMED",None)
    assert a.revision>rev
    assert a.note_attempt("subject:7:1","DESTINATION_BLOCKED","FAILED")
    assert not a.note_attempt("subject:7:1","ROUTE_UNCONFIRMED",None)
    row=a.view()[0]
    assert row["difficulty"]=="APPROACH_DIFFICULT" and row["motion"]=="UNKNOWN"
    assert not accept(a,2,hint=False).changed
    accept(a,3,hint=False,water=1)
    assert a.view()[0]["difficulty"]=="UNKNOWN"
    assert not a.note_attempt("subject:7:1","HOLD","UNKNOWN")
    assert not a.note_attempt("subject:7:2","ROUTE_UNCONFIRMED",None)


def test_old_attempt_context_cannot_apply_after_condition_or_body_change():
    a=SubjectAppraisal(lambda _,hint:hint)
    accept(a,1,hint=False)
    old=a.attempt_context("subject:7:1")
    accept(a,2,hint=False,water=1)
    assert not a.note_attempt("subject:7:1","ROUTE_UNCONFIRMED",None,context=old)
    token=a.attempt_context("subject:7:1")
    assert a.note_attempt("subject:7:1","ROUTE_UNCONFIRMED",None,context=token)
    accept(a,3,hint=False,session="other",water=1)
    assert not a.note_attempt("subject:7:1","ROUTE_UNCONFIRMED",None,context=token)


def test_stationary_reobservation_expires_motion_once():
    a=SubjectAppraisal(lambda _,hint:hint)
    accept(a,1,distance=8.,hint=False)
    accept(a,2,distance=9.,hint=False)
    assert a.view()[0]["motion"]=="HIGHER"
    for seq in range(3,8):
        accept(a,seq,distance=9.,hint=False)
    assert a.view()[0]["motion"]=="UNKNOWN"
    assert not accept(a,8,distance=9.,hint=False).changed


def test_concurrent_damage_events_do_not_assign_combined_hp_loss_to_last_subject():
    from dataclasses import replace
    a = SubjectAppraisal(lambda _, hint: hint)
    first, facts = frame(1, hp=20)
    other = NearbySubject(8, 1, "fixture", (4., 0., 0.), None)
    a.observe(replace(first, nearby_subjects=(*first.nearby_subjects, other)), facts)
    a.observe(Frame("self", "session", 2, 400, (), damage=DamageEvent(7, 1)), {})
    a.observe(Frame("self", "session", 3, 600, (), damage=DamageEvent(8, 1)), {})
    later, facts = frame(4, hp=12)
    assert a.observe(replace(later, nearby_subjects=(*later.nearby_subjects, other)), facts).danger_status == 1
    assert {r["danger"] for r in a.view()} == {"OBSERVED_HARM"}
    assert not any("observed_net_hp_loss" in r for r in a.view())


def test_changed_kind_never_inherits_old_attempt_context_even_if_numeric_id_reused():
    from dataclasses import replace
    a = SubjectAppraisal(lambda _, hint: hint)
    accept(a, 1, hint=False)
    token = a.attempt_context("subject:7:1")
    assert a.note_attempt("subject:7:1", "ROUTE_UNCONFIRMED", context=token)
    sample, facts = frame(2, hint=False)
    a.observe(replace(sample, nearby_subjects=(replace(sample.nearby_subjects[0], kind="other"),)), facts)
    assert a.view()[0]["difficulty"] == "UNKNOWN"
    assert not a.note_attempt("subject:7:1", "ROUTE_UNCONFIRMED", context=token)
