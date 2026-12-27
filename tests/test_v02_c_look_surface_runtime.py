"""A LOOK surface informs SELECT without proving any ordinary MOVE route."""

import asyncio
import json
from dataclasses import replace

import pytest

from relay_v02.look import LOOK_REASON, LookSurface
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c_explore_runtime import RegionTrace, RegionWorld, shared, stable_frames
from test_v02_c_walk_runtime import by_skill


class SurfaceWorld(RegionWorld):
    def __init__(self, *, surface, walk):
        super().__init__(20, 0)
        self.surface = surface
        if not walk:
            self.walk = self.source = None

    def publish(self, *, probe=None, look=None):
        if look is not None and look.witness is not None:
            look = replace(look, front_surface=self.surface)
        return super().publish(probe=probe, look=look)


class PromptTrace(RegionTrace):
    def __init__(self):
        super().__init__(choose="LOOK")
        self.inputs = []

    async def select(self, prompt, identifiers):
        self.inputs.append(json.loads(prompt))
        return await super().select(prompt, identifiers)


@pytest.mark.parametrize("weighted", [False, True])
@pytest.mark.parametrize("include_surface", [False, True])
def test_only_correlated_surface_reaches_next_move_prompt(tmp_path, weighted, include_surface):
    async def scenario():
        root = tmp_path / "self"
        create(root, "観測から考える。", [])
        surface = LookSurface("stone", 0, 65, -3, 2) if include_surface else None
        world, backend = SurfaceWorld(surface=surface, walk=True), PromptTrace()
        stop, worker, session = await started(root, backend, world, explore_regions=weighted)
        try:
            await until(lambda: session.execution.defers == 1)
            first, second = backend.inputs
            assert by_skill(first["options"]).keys() == {"LOOK", "MOVE"}
            assert by_skill(first["options"])["LOOK"]["score"] == (0.07 if weighted else 0.08)
            assert by_skill(second["options"]).keys() == {"MOVE"}
            assert "recent_look" not in first
            if include_surface:
                found = second["recent_look"]
                assert found["front_surface"] == {"block": "stone", "distance": 2}
                assert found.get("entities", []) == []
            else:
                assert "recent_look" not in second
            if weighted:
                assert shared(second["options"]) == {"MOVE"}
            await stable_frames(session, world)
            assert not session.perception.body_frame.observed_entity_kinds
            assert not session.perception.body_frame.environment_features
            assert [op for op, _ in world.operations] == ["LOOK"]
            assert events(session, "RUN_ENDED")[0]["reason"] == LOOK_REASON
            assert len(backend.inputs) == 2
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(scenario())


def test_surface_only_cannot_create_a_move_grant_or_wake_a_second_select(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        create(root, "身体が確認した道だけを通る。", [])
        world = SurfaceWorld(surface=LookSurface("stone", 0, 65, -3, 2), walk=False)
        backend = PromptTrace()
        stop, worker, session = await started(root, backend, world, explore_regions=True)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            await stable_frames(session, world)
            assert events(session, "RUN_ENDED")[0]["reason"] == LOOK_REASON
            assert len(backend.inputs) == 1
            assert by_skill(backend.inputs[0]["options"]).keys() == {"LOOK"}
            assert not any(c.skill.operation == "MOVE" for c in session.execution.capability.candidates())
            assert [op for op, _ in world.operations] == ["LOOK"]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(scenario())
