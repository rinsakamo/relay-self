"""Matched ordinary Runtime projection of the observed same-cell edit loop.

No native process is launched. The synthetic World Body owns every state change,
provides fresh independently observed pre/post-probe frames and matching receipts.
The deterministic L1 policy remains free to select every presented candidate.
"""

import asyncio
import json
import os
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from relay_v02.decision import GATHER_GOAL, REVIEW_MOVE_GOAL
from relay_v02.long_goal import LongGoalCondition, LongGoalProposal
from relay_v02.observations import EnvironmentCell, ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, State
from relay_v02.plugins import MockBackend, MockInference, MockWorldBody, ObservedReceipt, Receipt
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started

LEVEL = "minecraft:overworld"
CELL = (1, 64, 0)
OTHER = (2, 64, 0)


class EditWorld(MockWorldBody):
    """One owner of one fixture cell and the surrounding observed conditions."""

    native_session = "native"

    def __init__(self, material="crafting_table", *, limit=62, failure=None):
        super().__init__()
        self.handlers = {"DIG": None, "PLACE": None}
        self.material = material
        self.level = LEVEL
        self.epoch = 1
        self.cell = CELL
        self.filled = False
        self.clock = 1_000_000
        self.edits = []
        self.calls = []
        self.limit = limit
        self.failure = failure
        self.pos = (0, 64, 0)
        self.physical_authority_held = False

    @property
    def place(self):
        return f"{self.level}@{self.epoch}:" + ":".join(map(str, self.cell)) + "#" + self.material

    @property
    def dig(self):
        return "dig:" + sha256(repr((self.level, self.epoch, self.cell)).encode()).hexdigest()[:32]

    def publish(self, *, probe=None, readback=False, proof=None):
        self.sequence += 1
        self.clock += 10
        stuff = int(not self.filled)
        states = (
            State("BodyHealth", 20), State("BodyHunger", 20),
            State("Threat", 0), State("Stationary", 1),
            State("HandReady", 1), State("NearbyReady", 1),
            State("Inventory", stuff, self.material), State("Inventory", 0, "bread"),
            State("Inventory", 0, "apple"), State("Daylight", 1),
            *(State("Position" + axis, n) for axis, n in zip("XYZ", self.pos, strict=True)),
            State("PlaceCell", int(self.filled), self.place),
        )
        # Positive, independently sampled occupied cell, plus other visible
        # terrain to make the actor/world scope readable in the empty state.
        blocks = (ObservedBlock(0, 63, 0, "stone"),)
        if self.filled:
            blocks += (ObservedBlock(*self.cell, self.material),)
        fact = EnvironmentCell(self.level, self.epoch, *self.cell,
                               self.material if self.filled else "air")
        offers = (("DIG", self.dig),) if self.filled else ()
        self.frames.put_nowait(Frame(
            *self.identity, self.sequence, self.clock, states, native_probe=probe,
            observed_objects=ObservedObjects(self.level, self.epoch, blocks, ()),
            gather_offers=offers, gather_kinds=((self.dig, self.material),) if offers else (),
            gather_proofs=(proof,) if proof is not None else (),
            terrain_readback=fact if readback else None,
        ))
        return self.sequence

    async def operate(self, operation, target, ref):
        assert (ref.self_id, ref.session_id) == self.identity
        assert operation in self.handlers
        assert (operation, target) == (("DIG", self.dig) if self.filled else ("PLACE", self.place))
        self.calls.append((operation, target))
        if self.failure and len(self.calls) == 2:
            if self.failure == "HOLD":
                self.physical_authority_held = True
            return Receipt(ref, None, self.failure)
        assert len(self.edits) < self.limit
        self.clock += 5_700
        before = self.publish(probe=f"{ref.request_id}:before")
        self.sequence += 1
        ack = self.sequence
        self.filled = not self.filled
        self.edits.append((operation, self.cell, self.material))
        final = self.publish(probe=f"{ref.request_id}:after:0", readback=True,
                             proof=target if operation == "DIG" else None)
        return ObservedReceipt(
            ref, final, "OBSERVED_BLOCK_REMOVAL" if operation == "DIG" else "OBSERVED_PLACEMENT",
            operation, target, self.native_session, before, ack, None, "SUCCESS",
        )


class SelectUseful(MockBackend):
    """Same highest score selection policy in the before and after fixtures."""

    def __init__(self, body, *, deliberate=0):
        self.body = body
        self.deliberate = deliberate
        self.selected = []
        self.menus = []
        self.prompts = []
        self.questions = []
        self.defer_all = False

    async def select(self, prompt, identifiers):
        self.prompts.append(json.loads(prompt))
        menu = self.prompts[-1]["options"]
        self.menus.append(menu)
        # This is an L1 preference, never a Capability gate.
        choices = [(key, item) for key, item in menu.items() if isinstance(item, dict)]
        if self.defer_all:
            chosen = None
        elif len(self.body.edits) < self.deliberate:
            chosen = next(((key, item) for key, item in choices
                           if item["skill"]["operation"] in ("DIG", "PLACE")), None)
        elif len(self.body.edits) >= self.body.limit:
            chosen = None
        else:
            eligible = [(key, item) for key, item in choices if item["score"] >= .11]
            chosen = max(eligible, key=lambda x: x[1]["score"], default=None)
        if chosen is None:
            self.selected.append("DEFER")
            return next(key for key, value in menu.items() if value == "DEFER")
        self.selected.append((chosen[1]["goal_id"], chosen[1]["skill"]["skill_id"]))
        return chosen[0]

    def begin_question(self, source, *, max_tokens=None, admit=None):
        async def think():
            if admit and not admit():
                return ""
            self.questions.append(json.loads(source.prompt))
            return json.dumps({"result": {"question": "同じ場所で作業を繰り返す必要はある？", "hypotheses": []}},
                              ensure_ascii=False)
        return MockInference(asyncio.create_task(think()))


def work(menu):
    return [row for row in menu.values() if isinstance(row, dict)
            and row["skill"]["operation"] in ("DIG", "PLACE")]


def review(menu):
    return [row for row in menu.values() if isinstance(row, dict)
            and row["goal_id"] == REVIEW_MOVE_GOAL]


@pytest.mark.parametrize("material", ["crafting_table", "dirt"])
def test_matched_same_cell_reversals_bring_review_without_losing_physical_choice(tmp_path, material):
    async def scenario():
        root = tmp_path / "self"
        create(root, "役立つ材料を確保し、手に入れたものを使いたい。", [], world="minecraft")
        body = EditWorld(material)
        model = SelectUseful(body)
        stop, worker, session = await started(root, model, body)
        try:
            await until(lambda: session.execution.defers > 0 or len(body.edits) == body.limit)
            before = list(body.edits)
            # Keep independent repeated observations to detect unwanted wake loops.
            for _ in range(12):
                seq = body.publish()
                await session.perception.wait_through(seq)
            await asyncio.sleep(.02)
            ended = [e for e in events(session, "RUN_ENDED") if e["skill_id"] in ("DIG", "PLACE")]
            assert [e["outcome"] for e in ended] == ["SUCCESS"] * len(before)
            for e in ended:
                if e["operation"] == "DIG":
                    assert e["native_evidence"]["observed_types"] == [["block", material]]
            assert len(body.edits) == len(before)
            assert [kind for kind, _, _ in body.edits] == [
                "PLACE" if i % 2 == 0 else "DIG" for i in range(len(body.edits))
            ]
            # The matching baseline executes all 62. The revised score policy
            # should offer a meaningful review after a few reversible effects.
            print("matched edits:", material, len(ended), "review menus:",
                  sum(bool(review(menu)) for menu in model.menus), "L2:", len(model.questions))
            if export := os.environ.get("REVERSAL_PROMPTS"):
                first = next((p for p in model.prompts if review(p["options"])), None)
                Path(export).mkdir(parents=True, exist_ok=True)
                (Path(export) / f"{material}.json").write_text(
                    json.dumps({"initial": model.prompts[0], "review": first},
                               ensure_ascii=False, indent=2), encoding="utf8")
            assert len(ended) < 10
            assert any(review(menu) for menu in model.menus)
            assert len(model.questions) == 1
            assert any(work(menu) and review(menu) for menu in model.menus)
            low = [row["score"] for menu in model.menus if review(menu) for row in work(menu)]
            assert low and min(low) < .3  # preference, not removing all work
            assert any(row["goal_id"] in (GATHER_GOAL, "creation:CREATE:placement")
                       for row in work(model.menus[-1]))
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


def test_one_off_reverse_does_not_invent_loop(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        create(root, "一度置いて、必要なら回収したい。", [], world="minecraft")
        body = EditWorld(limit=2)
        backend = SelectUseful(body, deliberate=2)
        stop, worker, session = await started(root, backend, body)
        try:
            await until(lambda: session.execution.defers > 0 and len(body.edits) == 2)
            assert [e[0] for e in body.edits] == ["PLACE", "DIG"]
            assert not any(review(menu) for menu in backend.menus)
            assert work(backend.menus[-1]) and work(backend.menus[-1])[0]["score"] == .3
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


def test_unsettled_inverse_does_not_create_learning_evidence(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        create(root, "必要なら道具を置いたり回収したりする。", [], world="minecraft")
        body = EditWorld(failure="HOLD")
        backend = SelectUseful(body, deliberate=2)
        stop, worker, session = await started(root, backend, body)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            assert [e[0] for e in body.edits] == ["PLACE"]
            assert [e["reason"] for e in events(session, "RUN_ENDED")[:2]] == [
                "OBSERVED_PLACEMENT", "HOLD",
            ]
            for _ in range(12):
                await session.perception.wait_through(body.publish())
            await asyncio.sleep(.02)
            assert body.physical_authority_held
            assert len(body.calls) == 2
            assert not any(review(menu) for menu in backend.menus)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


@pytest.mark.parametrize("change", ["other_cell", "other_material", "other_scope", "fade", "explicit_goal"])
def test_revision_soft_preference_releases_when_context_changes(tmp_path, change):
    async def scenario():
        root = tmp_path / "self"
        create(root, "必要が変われば新しい目的に沿って行動する。", [], world="minecraft")
        body = EditWorld()
        # Begin from the installed fixture for the explicit placement purpose;
        # two inverse transitions then leave an independently measured empty cell.
        body.filled = change == "explicit_goal"
        backend = SelectUseful(body)
        stop, worker, session = await started(root, backend, body)
        try:
            await until(lambda: session.execution.defers > 0 or len(body.edits) == body.limit)
            assert len(body.edits) < 10 and backend.questions
            cap = session.execution.capability
            def edit_candidates():
                return tuple(c for c in cap.candidates(goal_limit=None)
                             if c.skill.operation in ("DIG", "PLACE"))
            initial = edit_candidates()
            assert initial and max(c.score for c in initial) < .3
            backend.defer_all = True
            if change == "other_cell":
                body.cell = OTHER
            elif change == "other_material":
                body.material = "dirt"
            elif change == "other_scope":
                body.epoch = 2
            elif change == "fade":
                body.clock += 360_000  # six existing 60s confidence half-lives
            elif change == "explicit_goal":
                assert not body.filled
                item = LongGoalCondition("fixture", body.material)
                # Select only a real typed LongGoal offer, not a new physical grant.
                assert item in cap.long_goal_options()
                source = SimpleNamespace(long_goal_scope=cap.long_goal_scope(),
                                         long_goal_options=(("lg:1", item),), long_goal_plan_ids=())
                assert cap.offer_long_goal(SimpleNamespace(source=source,
                    long_goal=LongGoalProposal("この場所の状態を実際に変える必要がある。", (item,))))
            seq = body.publish()
            await session.perception.wait_through(seq)
            await asyncio.sleep(.025)
            reopened = edit_candidates()
            assert reopened and max(c.score for c in reopened) >= .3
            print("release", change, [(c.goal_id, c.skill.operation, c.score) for c in reopened])
            assert len(backend.questions) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())
