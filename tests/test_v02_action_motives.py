import asyncio
import json
from types import SimpleNamespace

import pytest

from adapters.mineflayer.v02_live import _retreat_clearance
from relay_v02 import decision
from relay_v02.decision import GATHER_GOAL, Capability, Goal
from relay_v02.perception import State
from relay_v02.storage import create
from relay_v02.survival import THREAT_GOAL
from relay_v02.walk import WalkView
from test_v02_a2 import until
from test_v02_b1_stop import started
from test_v02_c_walk_runtime import Flat, Trace


def hostile(x, z, *, kind="hostile", name="creeper"):
    return SimpleNamespace(entity_type=kind, name=name, distance=(x * x + z * z) ** .5,
                           position=SimpleNamespace(x=x, z=z))


@pytest.mark.parametrize("rows,truncated,expected", [
    ([hostile(0, 2)], False, True),
    ([hostile(0, 10, name="skeleton")], False, True),
    ([hostile(0, 5)], False, True),
    ([hostile(0, 2, name="zombie"), hostile(0, -15, name="skeleton")], False, True),
    ([hostile(0, 2, name="zombie"), hostile(0, -13, name="skeleton")], False, True),
    ([hostile(0, 5), hostile(2, 0, name="zombie")], False, True),
    ([hostile(0, 14, name="skeleton")], False, True),
    ([hostile(0, -2)], False, False),
    # A tangent and a nearly lateral outward lane are positive alternatives;
    # a slightly inward lane still fails.
    ([hostile(2, 0)], False, True),
    ([hostile(5, .1)], False, True),
    ([hostile(5, -.1)], False, False),
    ([], False, False),
    ([hostile(0, 2), hostile(0, -4)], False, True),
    ([hostile(0, 2)], True, False),
    ([hostile(0, 2), hostile(0, 7, kind="other", name="unknown")], False, True),
])
def test_positive_retreat_geometry_is_not_a_risk_radius(rows, truncated, expected):
    snapshot = SimpleNamespace(
        nearby_ready=True, nearby_entities=rows, position=SimpleNamespace(x=0, z=0),
        nearby_entities_coverage=SimpleNamespace(truncated=truncated, candidate_count=len(rows)),
    )
    assert _retreat_clearance(snapshot, SimpleNamespace(dx=0, dz=-1)) is expected


class ThreatFlat(Flat):
    async def operate_retreat(self, target, ref, still_current):
        assert still_current()
        return await self.operate("MOVE", target, ref)

    def publish(self, **kwargs):
        from dataclasses import replace

        seq = super().publish(**kwargs)
        frame = self.frames.get_nowait()
        self.frames.put_nowait(replace(frame, percepts=frame.percepts + (State("Threat", 1),)))
        return seq


class RetreatTrace(Trace):
    async def select(self, prompt, identifiers):
        self.goal_views = json.loads(prompt)["goals"]
        return await super().select(prompt, identifiers)


def test_retreat_uses_normal_select_and_one_existing_step(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        create(root, "落ち着いて行動する。", [])
        walk = WalkView("forward", origin_xz=(0, 0), direction_xz=(0, -1), retreat_clearance=True)
        world = ThreatFlat(walk=walk, look=False)
        backend = RetreatTrace(choose="MOVE")
        stop, worker, _ = await started(root, backend, world)
        try:
            await until(lambda: bool(world.operations))
            moves = [r for r in backend.prompts[0].values() if r != "DEFER" and r["skill"]["skill_id"] == "MOVE"]
            assert len(moves) == 1
            assert moves[0]["goal_id"] == THREAT_GOAL
            assert moves[0]["action_motive"] == "RETREAT"
            assert any("距離を取りたい" in g["description"] for g in backend.goal_views)
            assert world.operations == [("MOVE", "step:1")]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


@pytest.mark.parametrize("known_zero", [True, False])
def test_material_and_food_explain_existing_goals_only(monkeypatch, known_zero):
    facts = tuple(State("Inventory", 0 if known_zero else None, name)
                  for name in ("oak_log", "oak_planks", "bread", "apple"))
    facts += (State("Threat", 0), State("BodyHealth", 20), State("BodyHunger", 20))
    cap = SimpleNamespace(
        perception=SimpleNamespace(body_frame=SimpleNamespace(percepts=facts)),
        operations={"CRAFT", "DIG", "HARVEST"}, witnessed_danger=lambda: False,
        _food_stock=lambda: (("bread", "apple"), (0, 0) if known_zero else (None, None)),
    )
    from relay_v02 import capability

    monkeypatch.setattr(capability, "gather_target", lambda *_: "dig:fixture")
    monkeypatch.setattr(capability, "agro_target", lambda *_: "harvest:fixture")
    for key, label in [(GATHER_GOAL, "材料"), (decision.AGRO_GOALS["HARVEST"][0], "備えて")]:
        original = Goal(key, .3, "元の説明", 1)
        result = Capability.action_motive(cap, original)
        assert (label in result.description) is known_zero
        assert (result.action_motive is not None) is known_zero
        assert (result.goal_id, result.strength, result.sequence) == (key, .3, 1)


@pytest.mark.parametrize("case", ["crossed", "tangent", "unobserved"])
def test_native_retreat_before_probe_checks_the_current_direct_lane(tmp_path, monkeypatch, case):
    from dataclasses import replace

    from adapters.mineflayer import v02_move
    from adapters.mineflayer.process_session import MineflayerProcessSession
    from adapters.mineflayer.python_protocol import (
        MineflayerEntityFact,
        MineflayerPosition,
        parse_mineflayer_line,
    )
    from adapters.mineflayer.v02_effects import EffectJournal
    from adapters.mineflayer.v02_live import LiveBody
    from test_v02_b1_stop import events
    from test_v02_b2_adjacent import incoming
    from test_v02_b2_move import rows
    from test_v02_c_walk_native import CONFIGURED, DIAGONAL, WalkChild

    class CrossingChild(WalkChild):
        def emit(self, kind, request_id=None):
            self.seq += 1
            row = incoming(self.seq, site=self.site, kind=kind, z=self.coords[1])
            row["snapshot"]["position"]["x"] = self.coords[0]
            row["snapshot"]["time"]["time_of_day"] = 100 + self.tick
            if request_id:
                row["request_id"] = request_id
            parsed = parse_mineflayer_line(json.dumps(row), move=CONFIGURED.move)
            # The same subject initially lies behind the granted left
            # direction. The private before-probe may still attest a tangent
            # or distinguish a genuine inward direction / loss of the observed subject.
            probe = bool(request_id and request_id.endswith(":before"))
            distance = 2 * DIAGONAL
            x, z = self.coords
            dx, dz = -distance, 0
            if probe and case == "crossed":
                dx = distance
            elif probe and case == "tangent":
                dx, dz = distance, -distance
            hostile = MineflayerEntityFact(
                99, "creeper", "hostile", (dx * dx + dz * dz) ** .5,
                MineflayerPosition(x + dx, 64, z + dz),
            )
            observed = () if probe and case == "unobserved" else (hostile,)
            snapshot = replace(
                parsed.snapshot,
                nearby_entities=observed,
                nearby_entities_coverage=replace(parsed.snapshot.nearby_entities_coverage,
                                                 candidate_count=len(observed)),
            )
            self.inbox.put_nowait(replace(parsed, snapshot=snapshot))

    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "危険から離れたい。", []))
    child = CrossingChild(journal, "progress" if case == "tangent" else "stalled")
    traced = []
    def emit(event, **detail):
        traced.append((event, detail))
    monkeypatch.setattr(v02_move.trace, "emit", emit)

    async def launch(*_args, **_kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    if case == "tangent":
        from itertools import count
        monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
    world = LiveBody(CONFIGURED, journal=journal, operations=frozenset({"MOVE"}))

    async def scenario():
        backend = RetreatTrace(choose="MOVE")
        stop, worker, session = await started(root, backend, world)
        try:
            await until(lambda: events(session, "RUN_ENDED"))
            entry = events(session, "RUN_ENDED")[0]
            assert any(request.endswith(":before") for request in child.probes)
            if case == "tangent":
                assert entry["reason"] == "OBSERVED_PROGRESS", traced[-20:]
                assert child.sent == ["start", "stop"] and len(rows(journal.path)) == 1 and journal.ready()
            else:
                assert entry["reason"] == "STALE_TARGET"
                assert child.sent == [] and rows(journal.path) == [] and journal.ready()
                assert any(event == "world.move_denial" and d["phase"] == "BEFORE_PROBE"
                           and d["reason"] == "RETREAT_DIRECTION_UNCONFIRMED" for event, d in traced)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


@pytest.mark.parametrize("damage_only", [False, True])
def test_danger_without_retreat_proof_never_offers_an_ordinary_step(tmp_path, damage_only):
    from time import time_ns

    from relay_v02.perception import DamageEvent, Frame

    async def scenario():
        root = tmp_path / "self"
        create(root, "危険なら探索しない。", [])
        world = (Flat if damage_only else ThreatFlat)(look=False)
        backend = RetreatTrace(choose="MOVE")
        stop, worker, session = await started(root, backend, world)
        try:
            if damage_only:
                world.sequence += 1
                world.frames.put_nowait(Frame(
                    *world.identity, world.sequence, time_ns() // 1_000_000, (), damage=DamageEvent(),
                ))
            after = world.offer(WalkView("forward", origin_xz=(0, 0), direction_xz=(0, -1)))
            await session.perception.wait_through(after)
            cap = session.execution.capability
            assert THREAT_GOAL in cap.goals
            assert decision.STEP_GOAL in cap.goals
            assert not any(c.skill.target.startswith("step:") for c in cap.candidates(goal_limit=None))
            assert world.operations == []
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())
