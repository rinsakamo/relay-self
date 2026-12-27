"""A focused ground sample is not a MOVE route or a standalone SELECT trigger."""

import asyncio
from dataclasses import replace

import pytest

from relay_v02.look import LOOK_REASON, LookTerrain
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c_explore_runtime import RegionWorld, stable_frames
from test_v02_c_look_surface_runtime import PromptTrace
from test_v02_c_walk_runtime import by_skill


class TerrainWorld(RegionWorld):
    def __init__(self, walk):
        super().__init__(20, 0)
        if not walk:
            self.walk = self.source = None

    def publish(self, *, probe=None, look=None):
        if look is not None and look.witness is not None:
            look = replace(look, terrain=(LookTerrain("drop_opening", 0, 63, -9, "air"),))
        return super().publish(probe=probe, look=look)


@pytest.mark.parametrize("can_walk", [False, True])
@pytest.mark.parametrize("shared_profile", [False, True])
def test_look_terrain_preserves_existing_move_authority(tmp_path, can_walk, shared_profile):
    async def scenario():
        root = tmp_path / "self"
        create(root, "落ち込みを観測しても、経路は身体が確認する。", [])
        world, backend = TerrainWorld(can_walk), PromptTrace()
        stop, worker, session = await started(root, backend, world, explore_regions=shared_profile)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            if can_walk:
                await until(lambda: session.execution.defers == 1)
            await stable_frames(session, world)
            assert [operation for operation, _ in world.operations] == ["LOOK"]
            assert events(session, "RUN_ENDED")[0]["reason"] == LOOK_REASON
            options = by_skill(backend.inputs[0]["options"])
            assert options.keys() == ({"LOOK", "MOVE"} if can_walk else {"LOOK"})
            assert options["LOOK"]["score"] == (0.07 if shared_profile else 0.08)
            assert "recent_look" not in backend.inputs[0]
            if can_walk:
                assert len(backend.inputs) == 2
                following = backend.inputs[1]
                assert by_skill(following["options"]).keys() == {"MOVE"}
                assert following["recent_look"]["terrain"] == [
                    {"kind": "drop_opening", "block": "air", "bearing": "front", "distance": 8.5},
                ]
                assert following["recent_look"]["entities"] == []
            else:
                assert len(backend.inputs) == 1
                assert not any(c.skill.operation == "MOVE"
                               for c in session.execution.capability.candidates())
            assert not session.perception.body_frame.environment_features
            assert session.perception.body_frame.observed_objects is None
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(scenario())
