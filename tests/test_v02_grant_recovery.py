"""A retiring unissued subject proof cannot permanently suppress real fresh grants."""
from dataclasses import replace

import pytest

from adapters.mineflayer.v02_live import _Adjacent
from test_v02_destination_move_wire import add_step, parse, wire


def subject_row(seq, source, key, *, subject=37, scope=1, issued=False):
    row = wire(seq=seq, kind="move", key=None, scope=scope)
    add_step(row, dict(seq=2, x=1, y=64, z=-29, source="look", kind="horse",
                       subject=dict(entity_id=subject, born_seq=1), route_key=key))
    row["snapshot"]["footing"].update(source_seq=source, issued=issued)
    return parse(row)


def test_changed_subject_proof_retires_source_and_accepts_only_fresh_witness():
    lane = _Adjacent(relative=True)
    a, b = "a"*64, "b"*64
    assert lane.project(subject_row(2, 2, a)) is not None
    assert lane.project(subject_row(3, 2, b)) is None
    assert lane.retired_source == 2 and not lane.closed and not lane.spent
    assert lane.project(subject_row(4, 2, a)) is None
    assert lane.project(subject_row(5, 5, b)) is not None
    # A delayed frame under the retired source cannot invalidate the newer grant.
    assert lane.project(subject_row(6, 2, b)) is None
    assert lane.project(subject_row(7, 5, b)) is not None


@pytest.mark.parametrize("changed", ["actor", "session", "spent", "issued"])
def test_no_recovery_across_authority_or_structural_boundary(changed):
    lane = _Adjacent(relative=True)
    a, b = "a"*64, "b"*64
    assert lane.project(subject_row(2, 2, a)) is not None
    lane.spent = changed == "spent"
    row = subject_row(3, 2, b, subject=37,
                      scope=2 if changed == "actor" else 1, issued=changed == "issued")
    if changed == "session":
        row = replace(row, session_id="other")
    assert lane.project(row) is None
    assert lane.closed
    assert lane.project(subject_row(4, 4, b)) is None


def test_withdrawn_unissued_source_never_rearms_and_scope_stays_bound():
    lane = _Adjacent(relative=True)
    assert lane.project(subject_row(2, 2, "a"*64)) is not None
    row = wire(seq=3, kind="move", key=None, scope=1)
    assert lane.project(parse(row)) is None
    assert lane.retired_source == 2
    assert lane.project(subject_row(4, 2, "a"*64)) is None
    assert lane.project(subject_row(5, 5, "b"*64, scope=2)) is None
    assert lane.closed


def test_different_subject_cannot_rebind_old_intent_but_can_get_independent_grant():
    lane = _Adjacent(relative=True)
    a, b = "a"*64, "b"*64
    assert lane.project(subject_row(2, 2, a)) is not None
    assert lane.project(subject_row(3, 2, b, subject=38)) is None
    assert lane.retired_source == 2 and not lane.closed
    assert lane.project(subject_row(4, 2, b, subject=38)) is None
    fresh = lane.project(subject_row(5, 5, b, subject=38))
    assert fresh is not None and fresh.destination == "step:5"
