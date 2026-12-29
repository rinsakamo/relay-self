"""Current-only return evidence, not a general underwater path authorization."""
import asyncio
import json
import os

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerAdapterProtocolError, _decode_water_state
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.storage import create
from test_v02_b1_stop import started
from test_v02_c_walk_runtime import Trace
from test_v02_swim_runtime import SETTINGS, WaterChild

BASE = dict(submerged=True, in_water=True, grounded=False, escape=None)


@pytest.mark.parametrize("fields", [
    dict(return_status="QUALIFIED"),
    dict(return_status="QUALIFIED", return_distance=-1),
    dict(return_status="QUALIFIED", return_distance=129),
    dict(return_status="QUALIFIED", return_distance=True),
    dict(return_status="NONE", return_distance=2),
    dict(return_distance=2),
    dict(return_status="YES", return_distance=2),
    dict(return_status="QUALIFIED", return_distance=2, submerged=False),
    dict(return_status="QUALIFIED", return_distance=2, in_water=False),
])
def test_invalid_history_wire(fields):
    with pytest.raises(MineflayerAdapterProtocolError):
        _decode_water_state(BASE | fields)


def test_valid_history_and_legacy_wire():
    assert _decode_water_state(BASE).return_status is None
    assert _decode_water_state(BASE | dict(return_status="NONE")).return_distance is None
    assert _decode_water_state(BASE | dict(return_status="QUALIFIED",return_distance=9)).return_distance == 9
    assert _decode_water_state(BASE | dict(return_status="BLOCKED",return_distance=9)).return_status == "BLOCKED"
    assert _decode_water_state(BASE | dict(return_status="UNKNOWN",return_distance=None)).return_status == "UNKNOWN"


def test_current_runtime_return_evidence_is_not_escape_authority(tmp_path, monkeypatch):
    async def scenario():
        root=tmp_path/"self"
        journal=EffectJournal.create(root/"world.sqlite3", create(root,"Explore carefully.", []))
        child=WaterChild(journal, "no-route")
        child.water.update(return_status="QUALIFIED", return_distance=12)
        child.oxygen=14

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession,"launch",launch)
        body=LiveBody(SETTINGS,journal=journal,operations=frozenset({"MOVE"}))
        stop,worker,session=await started(root,Trace(),body)
        cap=session.execution.capability
        try:
            child.emit("move")
            await session.perception.wait_through(child.seq)
            current=cap.current()
            assert current["oxygen"] == 14
            assert current["water_return"] == dict(local_segment="QUALIFIED",past_path_blocks_approx=12)
            # Positive local historical evidence independently of the physical grant
            # cannot trigger either emergency SWIM or an invented underwater MOVE.
            child.oxygen=5
            child.emit("move")
            await session.perception.wait_through(child.seq)
            assert cap.current()["oxygen"] == 5
            assert not child.sent and journal.ready()
            child.water.update(return_status="BLOCKED", return_distance=12)
            child.emit("move")
            await session.perception.wait_through(child.seq)
            assert cap.current()["water_return"]["local_segment"] == "BLOCKED"
            child.water.pop("return_status")
            child.water.pop("return_distance")
            child.emit("move")
            await session.perception.wait_through(child.seq)
            assert cap.current()["water_return"] == dict(local_segment="UNKNOWN",past_path_blocks_approx=None)
            child.water.update(in_water=False,submerged=False)
            child.oxygen=20
            child.emit("move")
            await session.perception.wait_through(child.seq)
            assert "water_return" not in cap.current() and "oxygen" not in cap.current()
            assert not child.sent and journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(scenario())


def test_calibration_actual_context_contains_bounded_evidence():
    from relay_v02.calibration import calibration_inputs

    cases,_=calibration_inputs()
    assert "water_return" not in json.loads(cases[0][0])["current"]
    current=json.loads(cases[2][0])["current"]
    assert current["water_return"] == dict(local_segment="QUALIFIED",past_path_blocks_approx=12)
    assert current["oxygen"] == 13
    if path:=os.getenv("RELAY_WATER_PROMPTS"):
        from pathlib import Path
        Path(path).write_text(json.dumps([c[0] for c in cases], ensure_ascii=False))

@pytest.mark.parametrize("soul", ["Find a meal carefully.", "I am curious about new places."])
def test_real_runtime_status_transition_not_distance_noise(tmp_path, soul):
    from dataclasses import replace
    from pathlib import Path

    from relay_v02.perception import State
    from test_v02_a2 import until
    from test_v02_c_walk_runtime import Flat

    class Watery(Flat):
        status=2
        distance=12

        def publish(self, **kwargs):
            seq=super().publish(**kwargs)
            f=self.frames.get_nowait()
            self.frames.put_nowait(replace(f,percepts=f.percepts+(
                State("BodyOxygen",14), State("BodyInWater",1), State("BodySubmerged",1),
                State("WaterReturnStatus",self.status), State("WaterReturnDistance",self.distance),
            )))
            return seq

    class Capture(Trace):
        def __init__(self):
            super().__init__()
            self.full=[]

        async def select(self,prompt,identifiers):
            self.full.append(json.loads(prompt))
            return await super().select(prompt,identifiers)

    async def scenario():
        root=tmp_path/"self"
        create(root,soul,[])
        world,backend=Watery(hunger=8,look=False,move=False),Capture()
        stop,worker,session=await started(root,backend,world)
        try:
            await until(lambda: session.execution.defers == 1)
            assert backend.full[0]["current"]["water_return"]["local_segment"] == "QUALIFIED"
            for distance in (11,12,13,12,11):
                world.distance=distance
                await session.perception.wait_through(world.publish())
            await asyncio.sleep(.05)
            assert len(backend.full)==1
            world.status=3
            await session.perception.wait_through(world.publish())
            await until(lambda: session.execution.defers == 2)
            assert backend.full[-1]["current"]["water_return"]["local_segment"] == "BLOCKED"
            for _ in range(10):
                await session.perception.wait_through(world.publish())
            await asyncio.sleep(.05)
            assert len(backend.full)==2 and not world.operations
            if path:=os.getenv("RELAY_WATER_RUNTIME_PROMPTS"):
                dest=Path(path+"-"+str(int(soul.startswith("I")))+".json")
                dest.write_text(json.dumps(backend.full,ensure_ascii=False,indent=2))
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(scenario())
