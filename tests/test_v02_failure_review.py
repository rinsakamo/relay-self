from dataclasses import replace

import pytest

from relay_v02.failure_review import EffectContext, FailureReview, ObservedEffect, Strategy

STRATEGY = Strategy("self", "session", 1, ("world", 2), "exploration:MOVE:self", "MOVE", ("forward",))


def failed(book, sequence, run_id, *, strategy=STRATEGY, proof=True, reason="NO_OBSERVED_PROGRESS"):
    return book.complete(strategy, sequence, run_id, proof, "FAILED", reason)


def test_two_distinct_witnesses_one_opening_no_identifiers_in_view():
    book = FailureReview()
    assert failed(book, 4, "a") is None
    assert failed(book, 5, "a") is None
    assert failed(book, 4, "b") is None
    evidence = failed(book, 6, "b", reason="DESTINATION_BLOCKED")
    assert evidence.view() == {
        "skill": "MOVE",
        "failures": [
            {"sequence": 4, "reason": "NO_OBSERVED_PROGRESS"},
            {"sequence": 6, "reason": "DESTINATION_BLOCKED"},
        ],
    }
    assert book.matches(evidence, 70, STRATEGY.scope)
    assert not book.matches(evidence, 71, STRATEGY.scope)
    assert not book.matches(evidence, 5, STRATEGY.scope)
    assert failed(book, 7, "c") is None
    assert book.consume(evidence)
    assert not book.consume(evidence)
    assert not book.matches(evidence, 8, STRATEGY.scope)
    assert failed(book, 8, "c") is None
    assert failed(book, 9, "d") is None
    assert failed(book, 10, "e") is not None


@pytest.mark.parametrize(("proof", "outcome", "reason"), (
    (False, "FAILED", "DESTINATION_BLOCKED"),
    (None, "UNKNOWN", "HOLD"),
    (True, "FAILED", "STALE_TARGET"),
    (True, "SUCCESS", "DESTINATION_ARRIVED"),
))
def test_unproven_or_successful_terminal_breaks_streak(proof, outcome, reason):
    book = FailureReview()
    assert failed(book, 2, "a") is None
    assert book.complete(STRATEGY, 3, "b", proof, outcome, reason) is None
    assert failed(book, 4, "c") is None
    assert failed(book, 5, "d") is not None


def test_defer_is_not_a_terminal_and_neither_adds_nor_breaks_a_streak():
    book = FailureReview()
    assert failed(book, 2, "a") is None
    assert book.complete(STRATEGY, 3, "b", False, None, "DEFER") is None
    result = failed(book, 4, "c")
    assert [x["sequence"] for x in result.view()["failures"]] == [2, 4]


def test_regroup_only_same_direction_goal_and_scope_then_reset():
    book = FailureReview()
    assert failed(book, 2, "a") is None
    assert failed(book, 3, "b", strategy=replace(STRATEGY, recipe=("back",))) is None
    assert failed(book, 4, "c", strategy=replace(STRATEGY, goal_id="explore:other")) is None
    new = replace(STRATEGY, world_scope=("other", 3))
    assert failed(book, 5, "d", strategy=new) is None
    evidence = failed(book, 6, "e")
    assert not book.matches(evidence, 6, new.scope)
    book.clear()
    assert not book.matches(evidence, 6, STRATEGY.scope)
    assert failed(book, 2, "a", strategy=new) is None
    assert failed(book, 3, "b", strategy=new) is not None


def test_pair_window_and_bounded_strategy_eviction():
    book = FailureReview()
    assert failed(book, 2, "a") is None
    assert failed(book, 131, "b") is None
    assert failed(book, 132, "c") is not None
    for n in range(64):
        assert failed(book, 133 + n, f"other{n}", strategy=replace(STRATEGY, recipe=(n,))) is None
    assert failed(book, 197, "again") is None


def test_successful_search_can_lack_goal_progress_without_relabeling_the_move():
    route = replace(STRATEGY, goal_id="hunger:EAT:self", recipe=("frontier", 0, 64, 0, 0, 1000, "fact", 20))
    book = FailureReview()
    assert book.complete(route, 2, "visit1", True, "SUCCESS", "DESTINATION_ARRIVED",
                         search_stalled=True) is None
    assert not book.search_exhausted(route)
    evidence = book.complete(route, 500, "visit2", True, "SUCCESS", "DESTINATION_ARRIVED",
                             search_stalled=True)
    assert evidence.search_stalled and "unproductive_searches" in evidence.view()
    assert "failures" not in evidence.view()
    assert book.search_exhausted(route)
    assert book.matches(evidence, 501, route.scope)
    assert book.consume(evidence) and not book.matches(evidence, 502, route.scope)
    assert book.search_exhausted(route)
    assert not book.search_exhausted(replace(route, goal_id="route:RETURN:self"))
    assert not book.search_exhausted(replace(route, recipe=route.recipe[:-1] + (21,)))
    # A genuine productive success closes the old tactic.
    assert book.complete(route, 503, "productive", True, "SUCCESS", "DESTINATION_ARRIVED") is None
    assert not book.search_exhausted(route)


@pytest.mark.parametrize(("outcome", "reason"), [
    ("UNKNOWN", "HOLD"), ("UNKNOWN", "DESTINATION_UNCONFIRMED"), (None, "STALE_BINDING"),
    ("FAILED", "DESTINATION_BLOCKED"), (None, "DEFER"),
])
def test_no_goal_progress_review_is_not_created_from_uncertain_or_failed_terminal(outcome, reason):
    route = replace(STRATEGY, recipe=("frontier", "same"))
    book = FailureReview()
    assert book.complete(route, 2, "unverified", True, outcome, reason, search_stalled=True) is None
    assert not book.search_exhausted(route)


_CONTEXT = EffectContext((4, 1, 1), ("hand",), (((5, 1, 1), "stone"),))

def _effect(index, *, when=None, context=_CONTEXT, scope=STRATEGY.scope):
    place = index % 2 == 1
    return ObservedEffect(scope, (1, 1, 1), "PLACE" if place else "DIG",
        "place" if place else "dig", "air" if place else "block", "block" if place else "air",
        2 * index, 2 * index + 1, index * 1000 if when is None else when, context)

def _complete_effect(book, index, **kwargs):
    effect = _effect(index, **kwargs)
    return book.complete_effect(effect, effect.operation, (effect.operation, "purpose"))

def _weight(book, *, when=3100, context=_CONTEXT, scope=STRATEGY.scope, motive=("DIG", "purpose")):
    return book.reversal_weight(scope, (1, 1, 1), "block", "air", motive, context, when)

def test_inverse_effect_once_is_not_loop_and_review_is_not_prohibition():
    book = FailureReview()
    assert _complete_effect(book, 1) is None
    assert _complete_effect(book, 2) is None
    assert not book.pending_effects()
    evidence = _complete_effect(book, 3)
    assert evidence.view()["repeated_effect_reversal"]["observed_reversal_count_at_formation"] == 2
    assert book.matches(evidence, 1000, STRATEGY.scope, observed_at=3100)
    assert _weight(book) > .9
    assert book.consume(evidence) and not book.consume(evidence)
    assert _weight(book) > .9
    assert not book.pending_effects()
    assert _complete_effect(book, 4) is None
    assert _complete_effect(book, 5) is None
    assert _weight(book, when=5100) > 2
    assert _weight(book, when=65000) > 1
    assert not book.pending_effects()
    assert _weight(book, when=500000) == 0

def test_effect_reversal_separates_scope_purpose_context_and_independent_use():
    book = FailureReview()
    for i in range(1, 4):
        _complete_effect(book, i)
    assert _weight(book, motive=("DIG", "new plan")) == 0
    changed = replace(_CONTEXT, neighbors=(((5, 1, 1), "air"),))
    assert not _weight(book, context=changed)
    assert not _weight(book, scope=("self", "other", 1, ("world", 2)))
    book.effect_progress(STRATEGY.scope, "OTHER", (10, 1, 1))
    assert _weight(book) > .9
    book.effect_progress(STRATEGY.scope, "OTHER", _CONTEXT.position)
    assert not _weight(book)
    assert not book.pending_effects()

def test_effect_reversal_old_precursors_do_not_create_new_confidence():
    book = FailureReview()
    _complete_effect(book, 1)
    _complete_effect(book, 2, when=70000)
    assert _complete_effect(book, 3, when=71000) is None
    assert _complete_effect(book, 4, when=72000) is not None
    book.clear()
    assert not book.pending_effects()
