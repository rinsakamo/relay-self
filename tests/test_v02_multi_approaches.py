"""Independent subject handles preserve food/curiosity identity and actual arrival."""
import asyncio
import json
from dataclasses import replace

import pytest

from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    encode_observe,
)
from relay_v02.storage import create
from relay_v02.survival import HUNGER_GOAL
from relay_v02.walk import ApproachSubject, WalkDestination, WalkView
from test_v02_a2 import until
from test_v02_b1_stop import started
from test_v02_c_walk_runtime import Trace
from test_v02_choice_restoration import ordinary_context_fit
from test_v02_destination_move_wire import ANCHOR, add_step, parse, wire
from test_v02_hunt_automatic import HuntWorld


class TwoKinds(HuntWorld):
    supports_frontier_move = True

    def __init__(self):
        super().__init__("same", far=True)
        self.pig_birth = 1
        self.pig_id = 8
        self.food = True
        self.horses = True
        self.move = 0

    def publish(self, **kw):
        seq = super().publish(**kw)
        frame = self.frames.get_nowait()
        approaches = tuple(WalkDestination(
            seq, 0, 64, 8 + self.move, "nearby", kind,
            ApproachSubject(ident, born), tracked_identity=True,
        ) for ident, born, kind, include in (
            (7, 1, "horse", self.horses), (self.pig_id, self.pig_birth, "pig", self.food),
            (9, 1, "cow", self.food),
        ) if include)
        view = WalkView("forward", origin_xz=(0., 0.), direction_xz=(0., 1.),
                        route_only=True, approaches=approaches)
        self.frames.put_nowait(replace(frame, walk=view, observed_entity_kinds=("horse", "pig", "cow")))
        return seq


def test_same_cell_two_food_sources_and_horse_keep_independent_current_candidates(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        create(root, "生存する。", [], world="minecraft")
        mood, model = TwoKinds(), Trace()
        stop, worker, session = await started(root, model, mood, explore_regions=True)
        try:
            await until(lambda: session.execution.defers == 1)
            # AUTOmatic hunting and DIRECT investigation are distinct presets.
            # Key by both; a target-only map overwrites the hunting option.
            initial = {(c.skill.target, c.skill.profile): c
                       for c in ordinary_context_fit(session.execution.cognition.context)}
            assert {k for k,c in initial.items() if c.goal_id == HUNGER_GOAL and c.approach is not None} == {
                ("subject:8:1", "AUTOMATIC"), ("subject:9:1", "AUTOMATIC") }
            prior = initial["subject:8:1", "AUTOMATIC"]
            assert prior.approach.place.cell == initial["subject:9:1", "AUTOMATIC"].approach.place.cell
            assert initial["subject:7:1", "DIRECT"].goal_id != HUNGER_GOAL
            assert initial["subject:8:1", "DIRECT"].goal_id != HUNGER_GOAL
            assert initial["subject:9:1", "DIRECT"].goal_id != HUNGER_GOAL
            mood.move = 2
            await session.perception.wait_through(mood.publish())
            rebound = session.execution.current_move(prior)
            assert rebound is not None and rebound.skill.target == prior.skill.target
            assert rebound.approach.place.cell != prior.approach.place.cell
            # Same-ID reappearance with a new birth is not the old target.
            mood.pig_birth = mood.sequence + 1
            await session.perception.wait_through(mood.publish())
            assert session.execution.current_move(prior) is None
            await until(lambda: len(model.prompts) >= 2)
            assert not mood.operations
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


def test_subject_wire_binds_distinct_bodies_and_passes_current_observation_birth():
    row = wire()
    first = ANCHOR | {"seq": row["seq"], "kind": "horse", "subject": {"entity_id": 7, "born_seq": 3}}
    second = ANCHOR | {"seq": row["seq"], "kind": "pig", "subject": {"entity_id": 9, "born_seq": row["seq"]}}
    row["snapshot"].pop("destination_status", None)
    add_step(row)
    walking = row["snapshot"]["footing"]["walk"]
    walking.pop("destination")
    walking["approaches"] = [first, second]
    proof = parse(row).snapshot.footing.walk
    assert [a.target for a in proof.approaches] == ["subject:7:3", f"subject:9:{row['seq']}"]
    row["snapshot"]["footing"]["issued"] = True
    with pytest.raises(MineflayerAdapterProtocolError, match="MOVE approaches outside"):
        parse(row)
    walking.pop("approaches")
    issued = parse(row).snapshot.footing.walk
    assert issued == proof  # Existing physical witness remains equal.
    row["snapshot"]["footing"]["issued"] = False
    walking["approaches"] = [first, second]
    assert json.loads(encode_observe("run:next", settled_step=8, move="observed_steps",
                                     destination="subject:9:99"))["destination"] == "subject:9:99"
    walking["approaches"] = [first | {"kind":"mooshroom"}, second]
    assert parse(row).snapshot.footing.walk.approaches[0].kind == "mooshroom"
    for bad in [second | {"kind": kind} for kind in ("player", "unknown", "entity", "home", "trunk", "chest", "frontier")]+[first | {"subject": {"entity_id": 7, "born_seq": 3}},
                second | {"kind": "player"}, second | {"seq": row["seq"]+1},
                second | {"source": "nearby"}]:
        walking["approaches"] = [first, bad]
        with pytest.raises(MineflayerAdapterProtocolError):
            parse(row)


def test_subject_arrival_rejects_far_and_replaced_same_cell_mob():
    row = wire()
    snap = row["snapshot"]
    snap["position"].update(x=0.,y=64,z=0.)
    snap["nearby_entities_coverage"]["candidate_count"] = 1
    def proof(x, born=3, y=64):
        snap["nearby_entities"] = [dict(id=7, name="pig", type="animal", distance=abs(x),
                                       position=dict(x=x,y=y,z=0),born_seq=born)]
        snap["destination_status"] = dict(target="subject:7:3",status="ARRIVED",
            subject=dict(entity_id=7,born_seq=3,x=int(x),y=int(y),z=0))
    proof(2.9,y=64.1)
    assert parse(row).snapshot.destination_status.target=="subject:7:3"
    for x,born,y in [(3.1,3,64),(2.9,4,64),(2.9,3,65),(2.99,3,64.3)]:
        proof(x,born,y)
        with pytest.raises(MineflayerAdapterProtocolError):
            parse(row)
