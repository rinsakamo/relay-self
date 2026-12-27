"""A completed, scoped edit may unlock another already-observed precise edit."""
import asyncio

from relay_v02.decision import CONSTRUCTION_GOAL
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, State
from relay_v02.plugins import ObservedReceipt
from relay_v02.route_construction import TerrainChoice
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_shelter_review import Backend, Body


class GrowthBody(Body):
    def __init__(self):
        super().__init__("normal")
        self.remaining = [
            ("dig:" + "1"*32, (1, 65, 0)),
            ("dig:" + "2"*32, (0, 65, 1)),
        ]

    def publish(self, *, native_probe=None, proof=()):
        self.sequence += 1
        blocks = tuple(ObservedBlock(*cell, "dirt" if cell[0] else "stone")
                       for _, cell in self.remaining) or (ObservedBlock(0,63,0,"grass_block"),)
        objects = ObservedObjects(*self.scope, blocks, ())
        choices = tuple(TerrainChoice("DIG", ref, cell, "dirt" if cell[0] else "stone", self.route)
                        for ref, cell in self.remaining)
        states = (State("BodyHealth",12), State("BodyHunger",20), State("Threat",0),
                  State("HandReady",1), State("NearbyReady",1),
                  State("PositionX",0), State("PositionY",64), State("PositionZ",0),
                  State("Inventory",0,"dirt"), State("Stationary",1))
        self.frames.put_nowait(Frame(*self.identity,self.sequence,0,states,native_probe=native_probe,
            observed_objects=objects,gather_offers=tuple(("DIG",ref) for ref,_ in self.remaining),
            gather_kinds=tuple((ref,"dirt" if cell[0] else "stone") for ref,cell in self.remaining),
            gather_proofs=proof,terrain_choices=choices,
            terrain_dig_refs=tuple(ref for ref,_ in self.remaining),
            shelter_geometry=self.geometry if self.route is not None else None,shelter_review=self.route))
        return self.sequence

    async def operate(self, operation, target, ref):
        self.calls.append((operation, target))
        assert operation == "DIG" and self.remaining[0][0] == target
        before = self.publish(native_probe=ref.request_id+":before")
        self.sequence += 1
        ack = self.sequence
        self.remaining.pop(0)
        if not self.remaining:
            self.wall = False
            self.route = None
        after = self.publish(native_probe=ref.request_id+":after:0", proof=(target,))
        return ObservedReceipt(ref, after, "OBSERVED_BLOCK_REMOVAL", "DIG", target,
                               self.native_session, before, ack, None, "SUCCESS")


def test_two_observable_edits_reconsidered_after_success(tmp_path):
    async def case():
        root = tmp_path/"self"
        create(root, "慎重に探索する。", [], world="minecraft")
        body, backend = GrowthBody(), Backend("normal")
        stop, worker, session = await started(root, backend, body)
        try:
            await until(lambda: len([e for e in events(session, "RUN_ENDED") if e["skill_id"] == "DIG"]) == 2)
            assert len(backend.questions) == 2
            assert all(e["reason"] == "OBSERVED_BLOCK_REMOVAL" for e in events(session,"RUN_ENDED") if e["skill_id"] == "DIG")
            assert not body.remaining
            assert CONSTRUCTION_GOAL not in session.execution.capability.goals
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(case())


def test_shelter_alias_window_keeps_different_geometry_actions():
    from relay_v02.route_construction import diverse_shelter_choices
    body = GrowthBody()
    choices = [TerrainChoice("DIG", f"dig:{i}", (i,65,0), "dirt", body.route) for i in range(5)]
    choices += [TerrainChoice("PLACE", f"place:{i}", (1,64,0), "oak_planks", body.route) for i in range(5)]
    choices.append(TerrainChoice("PLACE", "place:roof", (0,66,0), "oak_planks", body.route))
    selected = diverse_shelter_choices(choices,4)
    assert {c.operation for c in selected} == {"DIG","PLACE"}
    assert any(c.cell == (0,66,0) for c in selected)
    assert len({(c.operation,c.cell) for c in selected}) == len(selected)
    roof = next(c.view() for c in selected if c.cell == (0,66,0))
    assert roof["relative_to_anchor"] == [0,2,0]
    assert roof["route_after"] == "UNVERIFIED"
