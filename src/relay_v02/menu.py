"""Current Body-qualified menu offers; never inferred contents or write authority."""
import re

MENU_OPERATIONS = frozenset({"OPEN", "CLOSE", "WITHDRAW", "DEPOSIT", "TABLE_CRAFT"})
MENU_REASONS = dict(OPEN="OBSERVED_MENU_OPEN", CLOSE="OBSERVED_MENU_CLOSE",
                    WITHDRAW="OBSERVED_WITHDRAWAL", DEPOSIT="OBSERVED_DEPOSIT",
                    TABLE_CRAFT="OBSERVED_TABLE_CRAFT")
MENU_GOALS = {
    "OPEN": ("exploration:INSPECT_MENU:self", "観測した容器を開いて中を確かめたい", .12),
    "CLOSE": ("exploration:CLOSE_MENU:self", "開いている容器を閉じたい", .08),
    "WITHDRAW": ("acquisition:WITHDRAW:self", "確認できた物資を容器から取り出したい", .30),
    "DEPOSIT": ("creation:STORE:self", "余分な資材を確認できた容器へしまいたい", .20),
    "TABLE_CRAFT": ("creation:TABLE_CRAFT:self", "確認できた材料で作業台のレシピを作りたい", .30),
}
_NUM = r"(?:0|[1-9][0-9]{0,15})"
_INT = r"(?:0|-?[1-9][0-9]{0,8})"
_WORD = r"[a-z][a-z0-9_]{0,63}"
_PATTERNS = {
    "OPEN": re.compile(rf"open:(?:chest|table|furnace):[a-z0-9_.:/-]{{1,128}}@([1-9][0-9]{{0,15}}):({_INT}):({_INT}):({_INT})"),
    "CLOSE": re.compile(rf"close:({_NUM}):({_NUM}):({_NUM})"),
    "WITHDRAW": re.compile(rf"withdraw:({_NUM}):({_NUM}):({_NUM}):({_NUM}):({_NUM}):({_NUM}):({_NUM}):({_WORD})"),
    "DEPOSIT": re.compile(rf"deposit:({_NUM}):({_NUM}):({_NUM}):({_NUM}):({_NUM}):({_NUM}):({_NUM}):({_WORD})(?::(?:input|fuel))?"),
    "TABLE_CRAFT": re.compile(rf"craft:({_NUM}):({_NUM}):({_NUM}):({_NUM}):({_WORD})(?:~([0-9]+(?:-[0-9]+){{2,18}}))?"),
}


def menu_item(target):
    """Item for exact menu offer, excluding furnace destination role."""
    parts = target.split(":")
    return parts[-2] if parts[-1] in ("input", "fuel") and len(parts) == 10 else parts[-1].split("~", 1)[0]


def menu_recipe_rule_id(target):
    """The currently witnessed table material variant, not an inferred recipe."""
    product = menu_item(target)
    variant = target.rpartition("~")[2] if "~" in target else ""
    return "table:" + product + ("#" + variant if variant else "")


def menu_amount(target):
    parts = target.split(":")
    return int(parts[-3] if len(parts) == 10 and parts[-1] in ("input", "fuel") else parts[-2])


def menu_operation(target):
    if type(target) is not str or len(target) > 256:
        return None
    for operation, pattern in _PATTERNS.items():
        m = pattern.fullmatch(target)
        if m is None:
            continue
        if operation == "OPEN":
            epoch, x, y, z = map(int, m.groups())
            if epoch < 2**53 and abs(x) <= 29_999_980 and abs(z) <= 29_999_980 and abs(y) <= 2048:
                return operation
        else:
            values = m.groups()
            if not (0 < int(values[0]) < 2**53 and 0 < int(values[1]) < 2**53
                    and 0 < int(values[2]) <= 255):
                return None
            if operation in ("WITHDRAW", "DEPOSIT"):
                if not (int(values[3]) < 2**31 and int(values[4]) < 128
                        and 0 < int(values[5]) < 2**31 and 0 < int(values[6]) <= 64):
                    return None
            if operation == "TABLE_CRAFT" and int(values[3]) >= 2**31:
                return None
            return operation
    return None


def menu_proof_subject(subject, probe):
    if type(subject) is not str or type(probe) is not str:
        return False
    prefix, sep, target = subject.partition("|")
    return bool(sep and menu_operation(target) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,120}:after", prefix)
                and probe.startswith(prefix + ":") and probe[len(prefix)+1:].isdigit())


def _quiet_stock(values, danger=...):
    return ((values.get(("Threat", "self")) if danger is ... else danger) == 0
            and values.get(("Stationary", "self")) == 1
            and values.get(("NearbyReady", "self")) == 1
            and (values.get(("BodyHealth", "self")) or 0) > 0)


FOOD_CARRY_RESERVE = 4


def owned_food_container(perception, memory=None):
    """Fresh Body-proven own container; never derive ownership from access."""
    frame = perception.body_frame
    return bool(frame is not None and frame.body_change is None and
                any(s.type == "MenuOwned" and s.subject == "self" and s.value == 1
                    for s in frame.percepts))


def _stock_count(frame, values, item):
    # A complete carried sample is a current observation, unlike an omitted
    # menu field. Never invent zero from partial stock.
    menu = values.get(("MenuStock", item))
    if menu is None and values.get(("MenuStock", "complete_stock")) == 1:
        menu = 0
    held = frame.carried_stock.count(item) if frame.carried_stock is not None else None
    if type(menu) is int and type(held) is int and menu != held:
        return None
    return menu if type(menu) is int else held


def _food_transfer(frame, target, danger, food_items, owned):
    item, amount = menu_item(target), menu_amount(target)
    if not owned or item not in food_items or not food_items:
        return False
    values = {(row.type, row.subject): row.value for row in frame.percepts}
    counts = tuple(_stock_count(frame, values, name) for name in food_items)
    if (values.get(("MenuStock", "extended")) != 1
            or not all(type(n) is int and n >= 0 for n in counts)
            or not _quiet_stock(values, danger)):
        return False
    current = sum(counts)
    if menu_operation(target) == "DEPOSIT":
        return (_stock_count(frame, values, item) >= amount and current - amount >= FOOD_CARRY_RESERVE)
    return current < FOOD_CARRY_RESERVE


def storage_motive(frame, target, danger=..., *, food_items=(), material_items=(), owned=False,
                   required_quantities=None):
    if menu_operation(target) != "DEPOSIT":
        return False
    parts = target.split(":")
    # Furnace input/fuel is work, not stash. Only current native role-qualified
    # offers can present it; filing a choice doesn't promise a cooked result.
    if len(parts) == 10:
        return _quiet_stock({(s.type,s.subject):s.value for s in frame.percepts}, danger)
    item = menu_item(target)
    values = {(row.type, row.subject): row.value for row in frame.percepts}
    count = _stock_count(frame, values, item)
    # Active scoped Self needs retain their requested quantities. This is a
    # motive for storage only, not a Body restriction on other operations.
    minimum = (required_quantities or {}).get(item)
    if minimum is not None and (type(count) is not int or count - menu_amount(target) < minimum):
        return False
    if item in food_items:
        return _food_transfer(frame, target, danger, food_items, owned)
    # Ordinary material reserve is the default Self preference, not a Body permit.
    return bool(owned and item in material_items and type(count) is int
                and count - menu_amount(target) >= 1 and _quiet_stock(values, danger))


def withdrawal_motive(frame, target, danger=..., *, food_items=(), material_items=(), owned=False):
    if menu_operation(target) != "WITHDRAW":
        return False
    values = {(row.type, row.subject): row.value for row in frame.percepts}
    if values.get(("MenuStock", "furnace_menu")) == 1:
        return _quiet_stock(values, danger)
    item = menu_item(target)
    if item in food_items:
        return _food_transfer(frame, target, danger, food_items, owned)
    count = _stock_count(frame, values, item)
    return bool(owned and item in material_items and type(count) is int
                and count == 0 and _quiet_stock(values, danger))


def current_menu_targets(perception, operation, *, danger=..., food_items=(), material_items=(),
                         required_item=None, required_quantities=None):
    frame = perception.body_frame
    if frame is None or frame.body_change is not None or not perception.operation_ready(operation):
        return ()
    owned = owned_food_container(perception)
    values = {(row.type, row.subject): row.value for row in frame.percepts}
    if required_item is not None:
        if (operation != "WITHDRAW" or not (owned or values.get(("MenuStock", "furnace_menu")) == 1)
                or type(_stock_count(frame, values, required_item)) is not int or not _quiet_stock(values, danger)):
            return ()
        return tuple(s.subject for s in frame.percepts if s.type == "MenuOffer" and s.value == 1
                     and menu_operation(s.subject) == operation and menu_item(s.subject) == required_item)
    return tuple(s.subject for s in frame.percepts if s.type == "MenuOffer" and s.value == 1
                 and menu_operation(s.subject) == operation
                 and (operation != "DEPOSIT" or storage_motive(frame, s.subject, danger, food_items=food_items, material_items=material_items,
                                                                      owned=owned, required_quantities=required_quantities))
                 and (operation != "WITHDRAW" or withdrawal_motive(frame, s.subject, danger, food_items=food_items, material_items=material_items, owned=owned)))
