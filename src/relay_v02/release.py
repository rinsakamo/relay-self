"""One guarded RELEASE-family DROP of ordinary vanilla dirt."""

DROP_GOAL = "acquisition:FREE_SPACE:dirt"
DROP_EFFECT = "drop_dirt"
DROP_REASON = "OBSERVED_DROP"
DROP_FIELDS = ("DropDirtSlot", "self"), ("DroppedDirtSlot", "self")


def valid_drop_slot(slot):
    return type(slot) is int and 9 <= slot <= 35


def drop_target(p):
    frame = p.body_frame
    if frame is None or not p.operation_ready("DROP"):
        return None
    slot = next((s.value for s in frame.percepts if (s.type, s.subject) == DROP_FIELDS[0]), None)
    return f"dirt:{slot}" if valid_drop_slot(slot) else None


def corroborates_drop(target, before, after):
    return (
        before is not None and len(before) == 2 and valid_drop_slot(before[0])
        and target == f"dirt:{before[0]}" and before[1] is None
        and after == (None, before[0])
    )
