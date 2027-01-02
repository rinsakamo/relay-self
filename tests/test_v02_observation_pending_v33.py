"""An information gap is not a movement failure or a time-based exclusion."""
from dataclasses import replace

import pytest

from relay_v02.decision import walk_grant
from relay_v02.perception import Frame, State
from relay_v02.walk import MoveIntentDirection
from test_v02_gap_requalification_v32 import capability, feed, four, sampled
from test_v02_move_intent_cognition import frame, offers, publish, setup


def test_pending_directions_are_independent_and_missing_sample_does_not_rearm():
    p, cap, ctx = capability(False)
    row = four(1, 1000, look=False)
    feed(p, cap, row)
    left = next(c for c in offers(cap) if c.move_intent.control == "left")
    assert cap.admit_move_intent(left)
    cap.finish_move_intent(left, "MOVE_INTENT_STANCE")
    assert {c.move_intent.control for c in offers(cap)} == {"forward", "right", "back"}
    # Missing sample and unrelated tick/nearby status do not retire a read.
    feed(p, cap, replace(four(2, 2000, look=False), move_intent_directions=()))
    assert not offers(cap)
    feed(p, cap, four(3, 3000, look=False))
    assert {c.move_intent.control for c in offers(cap)} == {"forward", "right", "back"}
    # Different direction's material update must not reopen left.
    direction, *rest = row.move_intent_directions
    feed(p, cap, replace(four(4, 4000, look=False),
                         move_intent_directions=(replace(direction, evidence_key="b"*64), *rest)))
    assert {c.move_intent.control for c in ctx.presentable() if c.move_intent} == {"forward", "right", "back"}


def test_positive_qualification_immediately_retires_only_that_direction():
    p, cap, ctx = capability(False)
    row = four(1, 1000, look=False, reason="TERRAIN_UNKNOWN")
    feed(p, cap, row)
    for candidate in offers(cap):
        assert cap.admit_move_intent(candidate)
        cap.finish_move_intent(candidate, "MOVE_INTENT_TERRAIN_UNKNOWN")
    assert not ctx.presentable()
    # Left is now positively qualified; the other three remain pending.
    positive = frame(2, actual=True)
    remaining = tuple(d for d in row.move_intent_directions if d.control != "left")
    feed(p, cap, replace(positive, observed_at=1001, move_intent_directions=remaining))
    assert walk_grant(p) == 2
    assert any(c.frontier and c.frontier.control == "left" for c in ctx.presentable())
    assert not offers(cap)
    # Reappearance of the previously selected UNKNOWN after a positive grant
    # is new relevant evidence, not a permanent blacklist of that direction.
    feed(p, cap, four(3, 1002, look=False, reason="TERRAIN_UNKNOWN"))
    assert {c.move_intent.control for c in offers(cap)} == {"left"}


@pytest.mark.parametrize("reason", ["STANCE", "TERRAIN_UNKNOWN"])
def test_latest_read_only_result_marks_only_the_new_current_unconfirmed_direction(reason):
    p, cap, ctx = capability(True)
    row = four(1, 1000, reason=reason)
    feed(p, cap, row)
    sampled(p, cap)
    left = next(c for c in offers(cap) if c.move_intent.control == "left")
    assert cap.admit_move_intent(left)
    changed = tuple(replace(d, evidence_key="c"*64) if d.control == "left" else d
                    for d in row.move_intent_directions)
    feed(p, cap, replace(four(2, 1001, reason=reason), move_intent_directions=changed))
    assert len(offers(cap)) == 4
    cap.finish_move_intent(left, "MOVE_INTENT_" + reason)
    assert {c.move_intent.control for c in offers(cap)} == {"forward", "right", "back"}
    assert len([c for c in ctx.presentable() if c.skill.operation == "LOOK"]) == 4
    assert p.body_frame.walk is None
    sampled(p, cap)
    feed(p, cap, replace(four(3, 600001, reason=reason), move_intent_directions=changed))
    assert not cap.look_options() and not any(c.move_intent.control == "left" for c in offers(cap))


@pytest.mark.parametrize("reason", ["BUSY", "STOPPING_BEFORE_START", "HOLD", "MOVE_INTENT_STALE"])
def test_no_read_owner_or_stale_refusal_does_not_spend_information(reason):
    p, cap = setup()
    publish(p, cap, frame(1))
    candidate, = offers(cap)
    assert cap.admit_move_intent(candidate)
    assert not offers(cap)
    cap.finish_move_intent(candidate, reason)
    assert offers(cap) and walk_grant(p) is None


def test_body_death_and_restore_retires_old_pending_without_time_or_cross_body_qualification():
    p, cap = setup()
    publish(p, cap, frame(1))
    candidate, = offers(cap)
    assert cap.admit_move_intent(candidate)
    cap.finish_move_intent(candidate, "MOVE_INTENT_TERRAIN_UNKNOWN")
    assert not offers(cap)
    old_epoch = p.body_epoch
    assert p.receive(Frame("self", "session", 2, 2, (State("BodyHealth", 0),), body_change="DIED"))
    assert p.body_epoch != old_epoch and not cap._pending_move_intents
    assert not offers(cap)
    assert p.receive(Frame("self", "session", 3, 3, (State("BodyHealth", 20),), body_change="RESTORED"))
    assert not offers(cap)
    publish(p, cap, frame(4))
    assert offers(cap) and walk_grant(p) is None
    assert not cap.move_intent_current_scope(candidate)
    # Old no-effect result cannot spend the replacement Body's choice.
    cap.finish_move_intent(candidate, "MOVE_INTENT_TERRAIN_UNKNOWN")
    assert offers(cap)


def test_scope_or_observed_change_reopens_exact_binding_not_elapsed_time():
    p, cap = setup()
    publish(p, cap, frame(1))
    candidate, = offers(cap)
    assert cap.admit_move_intent(candidate)
    cap.finish_move_intent(candidate, "MOVE_INTENT_TERRAIN_UNKNOWN")
    publish(p, cap, replace(frame(2), observed_at=3_600_000))
    assert not offers(cap)
    publish(p, cap, frame(3, scope=("minecraft:overworld", 2)))
    assert offers(cap)
    assert not cap.move_intent_current_scope(candidate)
    cap.finish_move_intent(candidate, "MOVE_INTENT_TERRAIN_UNKNOWN")
    assert offers(cap)


def test_defer_waits_for_unknown_but_keeps_ordinary_action_preference_decay():
    from test_v02_context_opportunity_gates import context

    p, cap = setup()
    ctx = context(cap)
    # Real physical MOVE on left; separate unconfirmed right direction.
    unknown = MoveIntentDirection("right", (0., 1.), "UNKNOWN", "TERRAIN_UNKNOWN", "d"*64)
    def publish_both(seq, at, direction=unknown):
        publish(p, cap, replace(frame(seq, actual=True), observed_at=at,
                                move_intent_directions=(direction,)))
    publish_both(1, 1000)
    menu = ctx.compile(4096)[1]
    assert any(c.move_intent for c in menu.values() if c)
    assert any(c.frontier for c in menu.values() if c)
    assert ctx.note_defer(ctx.deferred_offer(menu))
    publish_both(2, 8499)
    assert not ctx.presentable(observe_defer=True)
    publish_both(3, 8500)
    options = ctx.presentable(observe_defer=True)
    assert any(c.frontier for c in options) and not any(c.move_intent for c in options)
    publish_both(4, 8501, replace(unknown, evidence_key="e"*64))
    assert any(c.move_intent for c in ctx.presentable(observe_defer=True))
