"""Current local Minecraft crop targets and per-action readback, never a scheduler."""
import re
from dataclasses import dataclass

from .classification_profiles import minecraft_materials_profile
from .prerequisites import item_name

CROPS = minecraft_materials_profile()["crops"]
HOES = frozenset(minecraft_materials_profile()["hoes"])
TOOLS = HOES | frozenset(rule["seed"] for rule in CROPS.values())

AGRO_EFFECTS = {"SOW": "sow_wheat", "HARVEST": "harvest_wheat",
                "PREPARE_HAND": "prepare_farm_hand", "TILL": "till_soil"}
AGRO_OPERATIONS = frozenset(AGRO_EFFECTS)
AGRO_REASONS = {"SOW": "OBSERVED_SOW", "HARVEST": "OBSERVED_HARVEST",
                "PREPARE_HAND": "OBSERVED_FARM_HAND", "TILL": "OBSERVED_TILLED"}
LEGACY_AGRO_OPERATIONS = frozenset({"SOW", "HARVEST"})
AGRO_GOALS = {
    "PREPARE_HAND": ("reproduction:PREPARE_HAND:self", "観測した道具や作業に必要な物を手に持ちたい", 0.1),
    "TILL": ("reproduction:TILL:soil", "手元のクワで観測した土を耕したい", 0.1),
    "SOW": (
        "reproduction:INCREASE:crop", "空いた畑に手元の種をまきたい", 0.1,
    ),
    "HARVEST": (
        "acquisition:HARVEST:crop", "実った作物を確保したい", 0.3,
    ),
}
_BEFORE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,120}:before")
_LEVEL = re.compile(r"[a-z0-9_.:/-]{1,128}")


def valid_tool(tool):
    return (type(tool) is tuple and len(tool)==2 and tool[0] in HOES
            and type(tool[1]) is int and 36<=tool[1]<=44)


def valid_cell(cell):
    return type(cell) is tuple and len(cell) == 3 and all(
        type(n) is int and abs(n) <= (2048 if i == 1 else 29_999_980)
        for i, n in enumerate(cell)
    )


@dataclass(frozen=True)
class HandTransfer:
    cell: tuple[int, int, int]
    source: int
    hand: int
    item: str
    count: int
    carried: str | None
    carried_count: int
    generic: bool = False
    damage: int | None = None
    carried_damage: int | None = None

    def __post_init__(self):
        if (type(self.generic) is not bool or not valid_cell(self.cell)
            or any(v is not None and (not self.generic or type(v) is not int or not 0 <= v < 2**31) for v in (self.damage,self.carried_damage)) or type(self.source) is not int or not 9 <= self.source <= 35
            or type(self.hand) is not int or not 36 <= self.hand <= 44
            or not item_name(self.item) or not self.generic and self.item not in TOOLS or type(self.count) is not int or not 1 <= self.count <= 64
            or (self.item in HOES and self.count != 1)
            or type(self.carried_count) is not int or not 0 <= self.carried_count <= 64
            or (self.carried is None) != (self.carried_count == 0)
            or self.carried is not None and (not item_name(self.carried) or self.carried == self.item
                or self.carried in HOES and self.carried_count != 1)):
            raise ValueError("invalid hand transfer")


@dataclass(frozen=True)
class AgroProof:
    witness: str
    effect: str
    cell: tuple[int, int, int]
    crop: str = "wheat"
    transfer: HandTransfer | None = None
    tool: tuple[str,int] | None = None

    def __post_init__(self):
        if (
            type(self.witness) is not str or _BEFORE.fullmatch(self.witness) is None
            or self.effect not in AGRO_EFFECTS.values() or not valid_cell(self.cell) or self.crop not in CROPS
            or (self.transfer is not None) != (self.effect == AGRO_EFFECTS["PREPARE_HAND"])
            or (self.tool is not None) != (self.effect == AGRO_EFFECTS["TILL"])
            or self.tool is not None and not valid_tool(self.tool)
            or self.transfer is not None and (type(self.transfer) is not HandTransfer or self.transfer.cell != self.cell)
        ):
            raise ValueError("invalid agriculture proof")


@dataclass(frozen=True)
class AgroView:
    level: str
    epoch: int
    seeds: int
    wheat: int
    sow: tuple[int, int, int] | None
    harvest: tuple[int, int, int] | None
    readback: AgroProof | None = None
    crop: str = "wheat"
    till: tuple[int, int, int] | None = None
    prepare: HandTransfer | None = None
    tool: tuple[str,int] | None = None
    alternatives: tuple["AgroView", ...] = ()

    @property
    def product_count(self):
        """Carried product count of this observed crop (legacy wire: wheat)."""
        return self.wheat

    def __post_init__(self):
        if (
            type(self.level) is not str or _LEVEL.fullmatch(self.level) is None
            or type(self.epoch) is not int or not 0 < self.epoch < 2**53
            or not all(type(n) is int and 0 <= n <= 36 * 64 for n in (self.seeds, self.wheat))
            or any(cell is not None and not valid_cell(cell) for cell in (self.sow, self.harvest, self.till))
            or self.sow is not None and (self.seeds == 0 or self.sow == self.harvest)
            or self.crop not in CROPS
            or self.prepare is not None and type(self.prepare) is not HandTransfer
            or (self.tool is not None) != (self.till is not None)
            or self.tool is not None and not valid_tool(self.tool)
            or CROPS[self.crop]["seed"] == CROPS[self.crop]["product"] and self.seeds != self.wheat
            or self.readback is not None and (type(self.readback) is not AgroProof or self.readback.crop != self.crop)
            or type(self.alternatives) is not tuple or len(self.alternatives) > 2 * len(CROPS) + 27
            or any(type(v) is not AgroView or v.scope != self.scope or v.alternatives or v.readback is not None
                   for v in self.alternatives)
        ):
            raise ValueError("invalid agriculture view")

    @property
    def scope(self):
        return self.level, self.epoch

    def cell(self, operation):
        if operation == "PREPARE_HAND" and self.prepare is not None:
            return self.prepare.cell
        if operation == "TILL":
            return self.till
        if operation == "SOW" and self.seeds > 0:
            return self.sow
        if operation == "HARVEST":
            return self.harvest
        return None

    def target(self, operation):
        cell = self.cell(operation)
        if cell is None:
            return None
        x, y, z = cell
        base = f"{self.level}@{self.epoch}:{x}:{y}:{z}" + (f"#{self.crop}" if self.crop != "wheat" else "")
        if operation == "PREPARE_HAND":
            return f"{base}:hand:{self.prepare.item}:{self.prepare.source}:{self.prepare.hand}"
        return base + (f":till:{self.tool[0]}:{self.tool[1]}" if operation == "TILL" else "")


def agro_views(view):
    return (view, *view.alternatives) if view is not None else ()


def agro_targets(perception, operation):
    if not perception.operation_ready(operation) or perception.body_frame is None:
        return ()
    return tuple(dict.fromkeys(target for view in agro_views(perception.body_frame.agro)
                               if (target := view.target(operation)) is not None))


def agro_target(perception, operation):
    return next(iter(agro_targets(perception, operation)), None)


def agro_choice(view, operation, target):
    return next((row for row in agro_views(view) if row.target(operation) == target), None)


def corroborates_agro(operation, target, before, after, witness):
    if not isinstance(before, AgroView) or not isinstance(after, AgroView):
        return False
    proof = after.readback
    return (
        before.scope == after.scope and before.crop == after.crop and before.target(operation) == target
        and proof is not None and proof.witness == witness
        and proof.effect == AGRO_EFFECTS[operation] and proof.cell == before.cell(operation)
        and (operation != "PREPARE_HAND" or proof.transfer == before.prepare and (after.seeds,after.wheat) == (before.seeds,before.wheat))
        and (operation != "TILL" or proof.tool == before.tool and (after.seeds,after.wheat) == (before.seeds,before.wheat))
        and (operation != "SOW" or (after.seeds, after.wheat) == (
            before.seeds - 1, before.wheat - int(CROPS[before.crop]["seed"] == CROPS[before.crop]["product"])))
    )
