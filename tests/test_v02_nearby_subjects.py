"""Generic observations carry current relative facts, not danger decisions."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    MineflayerEntityFact,
    MineflayerPosition,
)
from adapters.mineflayer.v02_live import (
    LiveBody,
    _location,
    _nearby_subjects,
    _nearby_threat,
    _observed_entity_kinds,
    _observed_player_presence,
)
from relay_v02.perception import DamageEvent, Frame, NearbySubject, Perception, State
from test_v02_c_walk_native import wire


def fact(entity_id=7, kind="skeleton", type_="hostile", x=10, born=2):
    return MineflayerEntityFact(
        entity_id, kind, type_, abs(x), MineflayerPosition(.5+x, 64, .5), born_seq=born,
    )


def row(rows=(), *, ready=True, truncated=False, count=None, seq=3):
    r = wire(seq, None)
    snapshot = r.snapshot
    return replace(r, snapshot=replace(
        snapshot, position=MineflayerPosition(.5,64,.5), nearby_ready=ready,
        nearby_entities=tuple(rows),
        nearby_entities_coverage=replace(
            snapshot.nearby_entities_coverage, truncated=truncated,
            candidate_count=len(rows) if count is None else count,
        ),
    ))


def test_projection_keeps_observed_relative_vector_and_incarnation_without_radius_judgment():
    r = row((fact(x=2), fact(8, x=15), fact(9,"private-name","player",x=-6,born=0),
             fact(11,"unknown","other",x=-11,born=None)))
    subjects, complete, radius = _nearby_subjects(r)
    assert complete and radius == 16
    assert subjects == (
        NearbySubject(7,2,"skeleton",(2,0,0),True),
        NearbySubject(8,2,"skeleton",(15,0,0),True),
        NearbySubject(9,None,"player",(-6,0,0),False),
        NearbySubject(11,None,None,(-11,0,0),None),
    )
    assert subjects[1].distance == 15
    assert _nearby_threat(r) == 1  # factual hint, not reach or danger intensity


def test_unreadable_empty_truncated_and_duplicate_samples_remain_distinct():
    assert _nearby_subjects(row(ready=False)) == ((),False,16)
    assert _nearby_threat(row(ready=False)) is None
    assert _nearby_subjects(row()) == ((),True,16)
    assert _nearby_threat(row()) == 0
    partial = row(tuple(fact(i,"pig","animal",x=3) for i in range(20,36)),
                  truncated=True,count=17)
    subjects, complete, radius = _nearby_subjects(partial)
    assert len(subjects)==16 and not complete and radius==16
    assert _nearby_threat(partial) is None
    duplicate = row((fact(7,x=3),fact(7,x=4),fact(8,"pig","animal",x=5)))
    subjects, complete, radius = _nearby_subjects(duplicate)
    assert subjects == (NearbySubject(8,2,"pig",(5,0,0),False),)
    assert not complete and radius==16
    mismatch = row((replace(fact(),distance=1),))
    assert _nearby_subjects(mismatch)==((),False,16)


def frame(subjects=None, complete=None, radius=None, *, seq=2, damage=None, change=None):
    return Frame("self","session",seq,0,() if damage is not None else (State("BodyHealth",20),),
                 damage=damage, body_change=change, nearby_subjects=subjects,
                 nearby_subjects_complete=complete,nearby_subjects_range=radius)


@pytest.mark.parametrize("bad", [
    ((NearbySubject(1,4,"pig",(1,0,0),False),),True,16),
    ((NearbySubject(1,1,"pig",(17,0,0),False),),True,16),
    ((NearbySubject(1,1,"pig",(1,0,0),1),),True,16),
    ((NearbySubject(1,1,"private-name",(1,0,0),False),),True,16),
    ((NearbySubject(1,1,"pig",(1,0,0),False),NearbySubject(1,2,"pig",(2,0,0),False)),True,16),
    ((),None,16),
    (None,True,16),
])
def test_ingress_rejects_malformed_or_mismatched_raw_evidence(bad):
    p=Perception("self","session")
    with pytest.raises(ValueError, match="nearby subjects"):
        p.receive(frame(*bad))


def test_body_frame_retains_latest_actual_sample_not_damage_frame_as_current():
    p=Perception("self","session")
    initial=frame((NearbySubject(7,1,"skeleton",(10,0,0),True),),True,16)
    assert p.receive(initial)
    assert p.receive(frame(seq=3,damage=DamageEvent(7,1)))
    assert p.body_frame == initial and p.body_sequence == 2
    with pytest.raises(ValueError, match="nearby subjects"):
        p.receive(frame(initial.nearby_subjects, True, 16, seq=4, damage=DamageEvent(7,1)))
    assert p.receive(frame((),False,16,seq=4))
    assert p.body_frame.nearby_subjects == () and not p.body_frame.nearby_subjects_complete


def test_damage_only_joins_exact_current_observed_birth_or_falls_back_to_unknown():
    native=row((fact(7,"skeleton","hostile",x=10,born=2),))
    channel=SimpleNamespace(latest=native,mob=None,mob_since=None,matches_damage=lambda _:True)
    body=SimpleNamespace(channel=channel,config=SimpleNamespace(version="1.21.8"))
    assert LiveBody._damage(body,SimpleNamespace(source_entity_id=7,source_seen_since=2)) == DamageEvent(7,2)
    assert LiveBody._damage(body,SimpleNamespace(source_entity_id=7,source_seen_since=1)) == DamageEvent()
    assert LiveBody._damage(body,SimpleNamespace(source_entity_id=8,source_seen_since=2)) == DamageEvent()


def test_partial_coverage_preserves_positive_valid_subjects_but_not_absence_or_birth():
    partial = row((fact(), fact(8, "pig", "animal", x=3, born=0)), ready=False)
    subjects, complete, radius = _nearby_subjects(partial)
    assert (complete, radius) == (False, 16)
    assert subjects == (NearbySubject(7, 2, "skeleton", (10, 0, 0), True),
                        NearbySubject(8, None, "pig", (3, 0, 0), False))
    assert _nearby_threat(partial) == 1
    assert _nearby_threat(row((fact(8, "pig", "animal", x=3),), ready=False)) is None
    assert _nearby_subjects(row((fact(), fact(7, x=4)), ready=False)) == ((), False, 16)
    foreign = replace(partial, snapshot=replace(partial.snapshot, actor=None))
    assert _nearby_subjects(foreign) == (None, None, None)
    assert _nearby_threat(foreign) is None


def test_explicit_old_positive_birth_is_rejected_or_excluded_not_reinterpreted():
    current = row((fact(born=2), fact(8, "player", "player", x=3, born=2),
                   fact(9, "pig", "animal", x=5, born=3)), ready=False, seq=4)
    snapshot = replace(current.snapshot, actor=replace(current.snapshot.actor, spawn_seq=3))
    with pytest.raises(MineflayerAdapterProtocolError, match="entity birth outside current body"):
        replace(current, snapshot=snapshot)
    # A defensive consumer must not turn explicitly stale identity into a fresh
    # anonymous kind/danger observation even if handed a synthetic raw sample.
    fake = SimpleNamespace(snapshot=snapshot, seq=4)
    subjects, complete, _ = _nearby_subjects(fake)
    assert not complete and [subject.kind for subject in subjects] == ["pig"]
    location = tuple(_location(snapshot))
    assert _observed_entity_kinds(snapshot, location) == ("pig",)
    assert _observed_player_presence(snapshot, location) is None
    assert _nearby_threat(fake) is None
