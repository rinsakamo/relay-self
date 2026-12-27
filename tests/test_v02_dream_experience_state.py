"""Bounded raw experience provenance and atomic DREAM review."""
from uuid import uuid4

import pytest

from relay_v02.state import Understanding, UnderstandingDelta


def uid():
    return str(uuid4())


def ref(**extra):
    return dict(session_id=uid(), run_id=uid(), request_id=uid(),
                opening_sequence=1, input_sequence=2, **extra)


def experience():
    return f"{uid()}:{uid()}"


def add(text="出来事を思い返した。", epistemic="INFERRED"):
    return UnderstandingDelta("ADD", text, epistemic, ("WORLD",))


def test_raw_only_add_dedup_and_restore():
    state = Understanding.initial([])
    record = experience()
    origin = ref(experience_ids=[record])
    state.apply_dream(0, set(), (), (add(),), origin)
    assert state.entries[0]["refs"][0]["evidence_ids"] == [record]
    assert state.entries[0]["refs"][0]["experience_ids"] == [record]
    assert Understanding.restore(state.export()).export() == state.export()
    rev = state.revision
    assert state.apply_dream(rev, set(), (), (add(),), ref(experience_ids=[record])) == []
    assert state.revision == rev


@pytest.mark.parametrize("extras", [
    {}, {"experience_ids": []}, {"experience_ids": ["raw arbitrary text"]},
    {"experience_ids": ["bogus:bogus"]}, {"experience_ids": [experience()] * 2},
    {"experience_ids": [experience(), experience(), experience()]},
    {"evidence_ids": [experience()]},
])
def test_raw_only_requires_real_typed_ref(extras):
    state = Understanding.initial([])
    with pytest.raises(ValueError):
        state.apply_dream(0, set(), (), (add(),), ref(**extras))
    assert state.revision == 0 and state.entries == []


def test_raw_only_rejects_observed_modify_and_stale():
    state = Understanding.initial(["以前から知っている。"])
    entry = state.entries[0]["id"]
    origin = ref(experience_ids=[experience()])
    initial = state.export()
    for revision, operations in [
        (0, (add(),)), (1, (add(epistemic="OBSERVED"),)),
        (1, (UnderstandingDelta("MODIFY", "不正", "INFERRED", entry_id=entry),)),
    ]:
        with pytest.raises(ValueError):
            state.apply_dream(revision, set(), (), operations, origin)
        assert state.export() == initial


def test_merge_two_reviewed_notes_inherits_original_proof_and_raw_experience():
    state = Understanding.initial([])
    knowledge_id = f"{uid()}:action-prediction:0"
    state.apply_question(0, set(), (add("前の検証"),), ref(knowledge_id=knowledge_id))
    record = experience()
    state.apply_dream(1, set(), (), (add("前の経験"),), ref(experience_ids=[record]))
    first, second = (entry["id"] for entry in state.entries)
    recent = experience()
    operations = (
        UnderstandingDelta("DELETE", entry_id=first),
        UnderstandingDelta("MODIFY", "統合した推測", "INFERRED", entry_id=second),
    )
    changed = state.apply_dream(state.revision, {first, second}, (first, second), operations,
                               ref(experience_ids=[recent]))
    assert len(changed) == 2 and len(state.entries) == 1
    proof = state.entries[0]["refs"][0]
    assert proof["experience_ids"] == [recent]
    assert proof["evidence_ids"] == [recent, knowledge_id, record]
    assert Understanding.restore(state.export()).export() == state.export()


def test_unreviewed_evidence_rejected_and_old_note_restored():
    state = Understanding.initial([])
    old_ref = ref()
    # Existing legacy review of an actual note still works.
    state = Understanding.initial(["最初の記憶"])
    entry = state.entries[0]["id"]
    state.apply_dream(1, {entry}, (entry,),
                      (UnderstandingDelta("MODIFY", "更新", "INFERRED", entry_id=entry),), old_ref)
    assert Understanding.restore(state.export()).export() == state.export()
    raw = experience()
    invalid = ref(experience_ids=[raw], evidence_ids=[raw, experience()])
    with pytest.raises(ValueError, match="unreviewed evidence"):
        state.apply_dream(state.revision, set(), (), (add(),), invalid)
