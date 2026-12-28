"""Checked whole-stack release of an explicitly selected ordinary item."""

DROP_GOAL = "acquisition:FREE_SPACE:self"
DROP_EFFECT = "drop_dirt"
DROP_REASON = "OBSERVED_DROP"
DROP_FIELDS = ("DropDirtSlot", "self"), ("DroppedDirtSlot", "self")


def valid_drop_slot(slot):
    return type(slot) is int and 9 <= slot <= 35


def drop_parts(target):
    if not isinstance(target, str):
        return None
    parts = target.split(":")
    if len(parts) not in (2, 3) or not parts[0].replace("_", "").isalnum():
        return None
    if len(parts) == 2 and parts[0] != "dirt":
        return None
    if not all(v.isascii() and v.isdecimal() and len(v) <= 2 for v in parts[1:]):
        return None
    slot, count = int(parts[1]), int(parts[2]) if len(parts) == 3 else 1
    return (parts[0], slot, count) if valid_drop_slot(slot) and 1 <= count <= 64 else None


def drop_targets(p):
    frame = p.body_frame
    if frame is None or not p.operation_ready("DROP"):
        return ()
    if any(s.type == "DropPressure" for s in frame.percepts):
        return tuple(s.subject for s in frame.percepts if s.type == "DropOffer"
                     and (parts := drop_parts(s.subject)) is not None and parts[2] == s.value)
    slot = next((s.value for s in frame.percepts if (s.type, s.subject) == DROP_FIELDS[0]), None)
    return (f"dirt:{slot}",) if valid_drop_slot(slot) else ()


def drop_target(p):
    return next(iter(drop_targets(p)), None)


def drop_fields(target):
    return (("DropOffer", target), ("DroppedOffer", target)) if target.count(":") == 2 else DROP_FIELDS


def corroborates_drop(target, before, after):
    if target.count(":") == 2:
        parts = drop_parts(target)
        return parts is not None and before == (parts[2], None) and after == (None, parts[2])
    return (
        before is not None and len(before) == 2 and valid_drop_slot(before[0])
        and target == f"dirt:{before[0]}" and before[1] is None
        and after == (None, before[0])
    )
