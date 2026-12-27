"""Four read-only LOOK alternatives at an unchanged, non-walkable body pose."""
import asyncio
import json
from dataclasses import replace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerObservation, parse_mineflayer_line
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.look import LOOK_REASON
from relay_v02.storage import create
from test_mineflayer_process_session import observation_line
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records
from test_v02_c_look import LookChild, distant
from test_v02_c_walk_runtime import Trace


class DirectionChild(LookChild):
    def __init__(self, journal, *, water=None, qualified=True):
        self.directions = []
        self.water = water
        self.qualified = qualified
        super().__init__(journal, "empty")
        self.started.config = replace(self.started.config, move="observed_steps")

    async def receive(self):
        msg = await super().receive()
        if not isinstance(msg, MineflayerObservation) or msg.snapshot.look_focus is None:
            return msg
        row = json.loads(observation_line())
        row.update(session_id=msg.session_id, seq=msg.seq, kind=msg.kind)
        if msg.request_id:
            row["request_id"] = msg.request_id
        snap = row["snapshot"]
        snap.update(health=20, food=20, inventory=[], footing=None, actor=dict(entity_id=10, spawn_seq=self.spawn_seq), readiness=dict(hand=True, nearby=True))
        if self.water is not None:
            snap["water_state"] = self.water
        view = dict(level="minecraft:overworld", epoch=1, yaw=0, directional=True)
        if msg.snapshot.look_focus.witness is not None:
            view["sample"] = dict(witness=msg.snapshot.look_focus.witness,
                                  entities=[distant(snap["position"])] if self.water is not None
                                  and self.directions[-1] == "forward" else [])
            if self.directions[-1] != "forward":
                view["sample"]["direction"] = self.directions[-1]
        if self.qualified:
            snap["look_focus"] = view
        return parse_mineflayer_line(json.dumps(row), look=True, move="observed_steps")

    async def send_observed_look(self, key, *, witness, direction="forward"):
        self.directions.append(direction)
        await super().send_observed_look(key, witness=witness)


def test_actual_live_body_at_no_route_can_sample_four_directions_then_stop(tmp_path, monkeypatch):
    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "周囲を確かめたい。", []))
        child = DirectionChild(journal)

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        backend = Trace(choose="LOOK")
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"LOOK", "MOVE"}))
        stop, worker, session = await started(root, backend, body, explore_regions=True)
        try:
            try:
                await until(lambda: len(events(session, "RUN_ENDED")) >= 4)
            except TimeoutError:
                cap = session.execution.capability
                print("diagnostic", child.directions, backend.prompts, events(session, "RUN_ENDED"), cap.goals,
                      cap.look_options(), cap.area_status, cap.perception.body_frame.look_focus)
                raise
            ended = events(session, "RUN_ENDED")
            assert len(ended) == 4 and all(r["reason"] == LOOK_REASON for r in ended)
            assert child.directions == ["forward", "left", "right", "back"]
            assert len({r["target"] for r in ended}) == 4
            assert [sum(row != "DEFER" for row in prompt.values()) for prompt in backend.prompts] == [4, 3, 2, 1]
            assert len(records(journal)) == 4 and journal.ready()
            for _ in range(4):
                child.emit("move")
            await session.perception.wait_through(child.seq)
            await asyncio.sleep(0)
            assert len(backend.prompts) == 4
            assert not tuple(session.execution.capability.candidates())
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


def test_extra_directions_stay_eligible_but_rank_below_current_movement():
    from relay_v02.look import LookView
    from relay_v02.walk import WALK_STRENGTH
    from test_v02_c_approach import SHEEP, capability, publish

    cap = capability("MOVE", "LOOK")
    publish(cap, 2, SHEEP)
    p = cap.perception
    frame = replace(p.body_frame, sequence=3,
                    look_focus=LookView("minecraft:overworld", 1, 0.0, (0., 64., 0.),
                                        directional=True))
    assert p.receive(frame)
    cap.exploration.observe_look(p, cap.operations)
    rows = tuple(cap.candidates(goal_limit=None))
    assert any(c.skill.operation == "MOVE" for c in rows)
    looks = {c.look_direction: c.score for c in rows if c.skill.operation == "LOOK"}
    assert set(looks) == {"forward", "left", "right", "back"}
    assert looks["forward"] == .08
    assert all(looks[d] == WALK_STRENGTH * .5 for d in ("left", "right", "back"))


@pytest.mark.parametrize("submerged,grounded,qualified", [
    (False, True, True),   # actual reported surface-grounded premise
    (True, False, True),   # positively stationary submerged native fixture
    (False, True, False),  # no independently qualified LOOK witness
])
def test_aquatic_look_real_runtime_does_not_require_move_grant(tmp_path, monkeypatch, submerged, grounded, qualified):
    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "水辺を観察する。", []))
        child = DirectionChild(journal, water=dict(submerged=submerged, in_water=True,
                                                  grounded=grounded, escape=None), qualified=qualified)

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        backend = Trace(choose="LOOK")
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"LOOK", "MOVE"}))
        stop, worker, session = await started(root, backend, body, explore_regions=True)
        try:
            assert session.perception.get("BodyInWater").state.value == 1
            assert session.perception.get("BodySubmerged").state.value == int(submerged)
            assert session.perception.get("WaterGrounded").state.value == int(grounded)
            assert session.perception.body_frame.walk is None
            if qualified:
                await until(lambda: len(events(session, "RUN_ENDED")) == 4)
                rows = records(journal)
                assert len(rows) == 4 and all(r[0] == "LOOK" and r[2] == "OBSERVED" for r in rows)
                facts = json.loads(rows[0][3])["facts"]
                assert facts["scope"] == "POSITIVE_ONLY"
                assert [e["kind"] for e in facts["entities"]] == ["sheep"]
                assert child.directions == ["forward", "left", "right", "back"]
                assert all(r["reason"] == LOOK_REASON for r in events(session, "RUN_ENDED"))
                assert all(not any(row != "DEFER" and row["skill"]["operation"] in {"MOVE", "SWIM"}
                                   for row in menu.values()) for menu in backend.prompts)
            else:
                for _ in range(6):
                    child.emit("move")
                await session.perception.wait_through(child.seq)
                await asyncio.sleep(.025)
                assert not backend.prompts and not child.directions and not records(journal)
            assert journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())
