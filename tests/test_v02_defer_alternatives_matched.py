"""Matched ordinary Runtime fixture for DEFER of top options, not a World run."""

import asyncio
import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from relay_v02.look import LookView
from relay_v02.observations import ObservedBlock
from relay_v02.perception import State
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from relay_v02.walk import FrontierDirection, WalkView
from test_v02_a2 import until
from test_v02_b1_stop import started
from test_v02_reversal_runtime_matched import EditWorld

DIRECTIONS = {"forward": (0., -1.), "left": (-1., 0.), "back": (0., 1.), "right": (1., 0.)}


class MixedEditWorld(EditWorld):
    supports_frontier_move = True

    def __init__(self, *, material="crafting_table", hold=False):
        super().__init__(material, limit=3, failure="HOLD" if hold else None)
        self.filled = hold
        if not hold:
            self.limit = 0
        self.handlers.update(MOVE=None, LOOK=None)
        self.source = 1
        self.controls = tuple(DIRECTIONS)
        self.orientation = 0
        self.extra_cells = ("2:64:0", "3:64:0")
        self.expanded = not hold
        self.unexpected = []

    def publish(self, **kwargs):
        seq = super().publish(**kwargs)
        frame = self.frames.get_nowait()
        if not self.expanded:
            self.frames.put_nowait(frame)
            return seq
        more = tuple(State("PlaceCell", 0, f"{self.level}@{self.epoch}:{cell}#{self.material}")
                     for cell in self.extra_cells)
        walk = WalkView("forward", origin_xz=(0., 0.), direction_xz=(0., -1.), route_only=True,
                        frontiers=tuple(FrontierDirection(d, DIRECTIONS[d]) for d in self.controls),
                        frontiers_checked=True)
        states = frame.percepts + more + (State("StepTarget", self.source), State("StepOpen", 1), State("AtStep", 0))
        obj = replace(frame.observed_objects, blocks=frame.observed_objects.current_blocks + (ObservedBlock(1, 64, 1, "oak_log"),))
        dig = "dig:" + "a" * 32
        self.frames.put_nowait(replace(frame, percepts=states, walk=walk, environment_features=(),
                                     observed_objects=obj, gather_offers=(("DIG", dig),), gather_kinds=((dig, "oak_log"),),
                                     look_focus=LookView(self.level, self.epoch, self.orientation, self.pos, directional=True)))
        return seq

    async def operate(self, operation, target, ref):
        if len(self.edits) >= self.limit or operation not in ("DIG", "PLACE"):
            self.unexpected.append((operation, target))
            raise AssertionError("Proxy explicitly DEFERred; no World write is expected")
        return await super().operate(operation, target, ref)


class DeliberateThenDefer(MockBackend):
    """DEFER every ordinary menu; only the true-HOLD control deliberately seeds writes."""
    def __init__(self, body):
        self.body = body
        self.prompts = []
        self.deferred = []

    async def select(self, prompt, identifiers):
        prompt = json.loads(prompt)
        self.prompts.append(prompt)
        options = prompt["options"]
        if len(self.body.edits) < self.body.limit and not self.body.physical_authority_held:
            expected = ("DIG", self.body.dig) if self.body.filled else ("PLACE", self.body.place)
            selected = next((label for label, row in options.items() if isinstance(row, dict)
                             and (row["skill"]["operation"], row["skill"]["target"]) == expected), None)
            if selected is not None:
                return selected
        self.deferred.append(prompt)
        return next(label for label, row in options.items() if row == "DEFER")


def keys(prompt):
    return {(row["skill"]["operation"], row["skill"]["target"])
            for row in prompt["options"].values() if isinstance(row, dict)}


def snapshot(backend, name):
    if path := os.environ.get("DEFER_PROMPTS"):
        target = Path(path)
        target.mkdir(exist_ok=True, parents=True)
        (target / (name + ".json")).write_text(json.dumps(backend.deferred, ensure_ascii=False, indent=2), encoding="utf-8")


async def observations(session, body, n=20):
    for _ in range(n):
        await session.perception.wait_through(body.publish())
    await asyncio.sleep(.025)


@pytest.mark.parametrize("material", ["crafting_table", "dirt"])
def test_defer_rotates_only_unpresented_qualified_options(tmp_path, material):
    async def scenario():
        root = tmp_path / "self"
        create(root, "役立つ材料を確保し、手に入れたものを使いたい。", [], world="minecraft")
        body = MixedEditWorld(material=material)
        backend = DeliberateThenDefer(body)
        stop, worker, session = await started(root, backend, body, explore_regions=True)
        try:
            await until(lambda: bool(backend.deferred))
            await observations(session, body, 60)
            snapshot(backend, material)
            assert not body.edits and not body.unexpected
            eligible = {(c.skill.operation, c.skill.target) for c in session.execution.capability.candidates(goal_limit=None)}
            assert len(eligible) == 12 and sum(op == "MOVE" for op, _ in eligible) == 4
            print("eligible", sorted(eligible))
            menus = [keys(p) for p in backend.deferred]
            print(material, "menus", [(sorted(k)) for k in menus])
            assert len(menus) >= 2
            assert set.union(*menus) == eligible
            assert len({k for menu in menus for k in menu if k[0] == "MOVE"}) == 4
            assert len({k for menu in menus for k in menu if k[0] == "LOOK"}) == 4
            assert all(not (left & right) for i, left in enumerate(menus) for right in menus[i + 1:])
            assert any(op == "PLACE" for op, _ in menus[0])
            count = len(menus)
            await observations(session, body, 100)
            assert len(backend.deferred) == count
            # Mere grant renewal of the same physical directions does not reopen.
            body.source = body.sequence + 1
            await observations(session, body)
            assert len(backend.deferred) == count
            # A truly new observation at the same pose (another eligible material
            # placement location) can become a normal L1 option.
            body.extra_cells += ("4:64:0",)
            await observations(session, body)
            assert any("4:64:0" in target for menu in backend.deferred[count:] for operation, target in keys(menu) if operation == "PLACE")
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


def test_genuine_hold_has_no_extra_physical_writes(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        create(root, "必要な時だけ行動する。", [], world="minecraft")
        body = MixedEditWorld(hold=True)
        backend = DeliberateThenDefer(body)
        stop, worker, session = await started(root, backend, body, explore_regions=True)
        try:
            await until(lambda: body.physical_authority_held)
            await observations(session, body, 60)
            assert len(body.calls) == 2 and len(body.edits) == 1 and not body.unexpected
            assert not any(op in {"MOVE", "LOOK", "DIG", "PLACE"} for prompt in backend.deferred for op, _ in keys(prompt))
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


def test_more_than_alphabet_capacity_pages_by_real_prompt_budget(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        create(root, "観測から必要な作業を選ぶ。", [], world="minecraft")
        body = MixedEditWorld(material="dirt")
        # A synthetic Body qualification set spanning 32 nearby site identities;
        # no selected PLACE is sent or claimed physically successful here.
        cells = [(x, y, z) for y in (63, 64, 65) for x in range(-2, 3) for z in range(-2, 3)
                 if 0 < x*x + z*z <= 8 and (x, y, z) != body.cell][:32]
        body.extra_cells = tuple(":".join(map(str, cell)) for cell in cells)
        backend = DeliberateThenDefer(body)
        stop, worker, session = await started(root, backend, body, explore_regions=True)
        try:
            await until(lambda: bool(backend.deferred))
            await observations(session, body, 100)
            eligible = {(c.skill.operation, c.skill.target) for c in session.execution.capability.candidates(goal_limit=None)}
            assert sum(op == "PLACE" for op, _ in eligible) > 25
            pages = [keys(p) for p in backend.deferred]
            snapshot(backend, "alphabet_capacity")
            print("alphabet", "eligible", len(eligible), "page sizes", [len(p) for p in pages])
            assert set.union(*pages) == eligible
            assert sum(map(len, pages)) == len(eligible)
            assert len(pages) > 2
            assert not body.calls and not body.unexpected
            count = len(pages)
            body.source = body.sequence + 1
            await observations(session, body, 80)
            assert len(backend.deferred) == count
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())
