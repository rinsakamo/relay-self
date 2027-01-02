"""Resume identity can influence SELECT, never supply an execution grant."""

from dataclasses import replace

import pytest

from relay_v02.resume_motive import ResumeBook, ResumeTarget

TARGET = ResumeTarget("self", "session", 1, ("minecraft:overworld", 1), "explore", "MOVE", (2, -60, 3))


def test_distinct_fresh_frame_and_explicit_safety_required():
    book = ResumeBook()
    assert book.pause(TARGET, 12)
    assert not book.match(TARGET, 12, True)
    assert not book.match(TARGET, 13, False)
    assert not book.match(TARGET, 13, None)
    assert book.match(TARGET, 13, True)
    book.consume()
    assert not book.pause(TARGET, 14)
    assert book.pending is None


@pytest.mark.parametrize("change", [
    {"self_id": "different"}, {"session_id": "new"}, {"body_epoch": 2},
    {"world_scope": ("minecraft:overworld", 2)}, {"goal_id": "other"},
    {"skill_id": "REST"}, {"cell": (2, -60, 4)},
])
def test_cannot_transfer_motive(change):
    book = ResumeBook()
    assert book.pause(TARGET, 1)
    assert not book.match(replace(TARGET, **change), 2, True)


def test_single_pending_survives_unrelated_frames_but_never_replays_when_consumed():
    book = ResumeBook()
    other = replace(TARGET, cell=(2, -60, 4))
    assert book.pause(TARGET, 1) and book.pause(other, 2)
    assert not book.match(TARGET, 3, True)
    assert book.match(other, 258, True)
    assert book.match(other, 259, True)
    assert book.match(other, 26000, True)
    assert not book.match(other, 26001, False)
    book.consume()
    assert book.pending is None and not book.pause(other, 26002)
    book.clear()
    assert book.pause(other, 261)

def test_distinct_interruption_beyond_sixty_four_retires_old_not_repeated_target():
    book = ResumeBook()
    for i in range(65):
        target = replace(TARGET, cell=(i, -60, 3))
        assert book.pause(target, 2*i+1)
        assert book.match(target, 2*i+2, True)
        book.consume()
    assert len(book._burned) == 64
    assert not book.pause(target, 132)
    assert not book.match(target, 133, True)
    first = replace(TARGET, cell=(0, -60, 3))
    assert book.pause(first, 134)
    assert not book.match(first, 134, True)
    assert book.match(first, 135, True)
