"""Aquatic MOVE through normal Runtime reflex, Native framing and effect WAL."""
import asyncio
import json
from dataclasses import replace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerEffectResult, parse_mineflayer_line
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_mineflayer_process_session import observation_line
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_move import CONFIG, ScriptedChild

SETTINGS=replace(CONFIG,move="observed_steps")


class WaterChild(ScriptedChild):
    def __init__(self,journal,mode):
        self.water_mode=mode
        self.water={"submerged":True,"in_water":True,"grounded":False,"escape":"surface"}
        self.oxygen=None if mode=="unknown" else 4
        self.escape_y,self.escape_z=64,0
        if mode=="shore":
            self.water.update(submerged=False,escape="shore")
        if mode=="no-route":
            self.water["escape"]=None
        super().__init__(journal)
        self.started.config=SETTINGS

    def emit(self,kind,request_id=None):
        self.seq+=1
        data=json.loads(observation_line())
        data.update(session_id="native",seq=self.seq,kind=kind)
        if kind=="spawn":
            self.spawn_seq=self.seq
        data["snapshot"].update(health=20,food=20,inventory=[],footing=None,oxygen_level=self.oxygen,
           water_state=dict(self.water),readiness=dict(hand=True,nearby=True),actor=dict(entity_id=10,spawn_seq=self.spawn_seq))
        data["snapshot"]["position"].update(y=self.escape_y,z=self.escape_z)
        if request_id:
            data["request_id"]=request_id
        self.inbox.put_nowait(parse_mineflayer_line(json.dumps(data),move="observed_steps"))

    async def send_observe(self,key):
        self.probes.append(key)
        self.emit("probe",key)

    async def send_swim(self,key,*,witness,target):
        assert witness==self.probes[-1] and key==witness[:-7]+":swim_escape"
        assert not self.journal.ready()
        self.sent.append((key,target))
        self.seq+=1
        if self.water_mode=="unreleased":
            self.inbox.put_nowait(MineflayerEffectResult("native",self.seq,key,"swim_escape","rejected","unknown"))
            return
        if self.water_mode=="no-effect":
            self.inbox.put_nowait(MineflayerEffectResult("native",self.seq,key,"swim_escape","rejected","stale","NOT_APPLIED"))
            return
        if self.water_mode in ("released", "segment"):
            if self.water_mode == "segment":
                # Native bounded progress, not independently witnessed air.
                self.escape_y += 2
            self.inbox.put_nowait(MineflayerEffectResult("native",self.seq,key,"swim_escape","rejected","blocked",authority_released=True))
            return
        if self.water_mode=="shore":
            self.water.update(submerged=False,in_water=False,grounded=True,escape=None)
            self.escape_z=1
        else:
            self.water.update(submerged=False,escape=None)
            self.escape_y+=1.5
        if "escape_status" in self.water:
            self.water["escape_status"] = "INAPPLICABLE"
        self.inbox.put_nowait(MineflayerEffectResult("native",self.seq,key,"swim_escape","applied",None,
                                                   authority_released=None if self.water_mode=="applied-no-release" else True))


@pytest.mark.parametrize("mode",["surface","shore","unknown","no-route","released","unreleased","no-effect","applied-no-release"])
def test_water_escape_observed_actor_and_wal(tmp_path,monkeypatch,mode):
    async def case():
        root=tmp_path/"self"
        journal=EffectJournal.create(root/"world.sqlite3",create(root,"安全に呼吸する。",[]))
        child=WaterChild(journal,mode)
        async def launch(*args,**kwargs):
            return child
        monkeypatch.setattr(MineflayerProcessSession,"launch",launch)
        body=LiveBody(SETTINGS,journal=journal,operations=frozenset({"MOVE"}))
        stop,worker,session=await started(root,MockBackend(),body)
        try:
            assert "SWIM" in session.supported_operations
            assert session.perception.get("BodyOxygen").state.value==(None if mode=="unknown" else 4)
            if mode in ("unknown","no-route"):
                for _ in range(5):
                    child.emit("move")
                    await session.perception.wait_through(child.seq)
                assert not child.sent and journal.ready()
                return
            await until(lambda:any(row.get("goal_id")=="reflex:breathing" for row in events(session,"RUN_ENDED")))
            ended=[row for row in events(session,"RUN_ENDED") if row.get("goal_id")=="reflex:breathing"]
            assert len(ended)==len(child.sent)==1
            if mode in ("surface","shore"):
                assert (ended[0]["outcome"],ended[0]["reason"])==("SUCCESS","OBSERVED_BREATHABLE_ESCAPE")
                assert session.perception.get("BodySubmerged").state.value==0 and journal.ready()
            elif mode in ("unreleased","applied-no-release"):
                assert ended[0]["reason"]=="HOLD" and not journal.ready()
            elif mode=="released":
                assert ended[0]["reason"]=="EFFECT_AUTHORITY_RELEASED" and journal.ready()
                for _ in range(20):
                    child.emit("move")
                    await session.perception.wait_through(child.seq)
                assert len(child.sent) == 1  # Released writer alone is not a new grant.
            else:
                assert ended[0]["reason"]!="OBSERVED_BREATHABLE_ESCAPE" and journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(case())


@pytest.mark.parametrize("initial", ["no-effect", "no-route", "unreleased"])
def test_water_escape_requires_positive_requalification_at_same_pose(tmp_path, monkeypatch, initial):
    async def case():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "安全に呼吸する。", []))
        child = WaterChild(journal, initial)
        child.oxygen = 0
        child.water["escape_status"] = "OBSTRUCTED" if initial == "no-route" else "CLEAR"

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(SETTINGS, journal=journal, operations=frozenset({"MOVE"}))
        stop, worker, session = await started(root, MockBackend(), body)

        async def observe(n=1):
            for _ in range(n):
                child.emit("move")
                await session.perception.wait_through(child.seq)

        def ends():
            return [row for row in events(session, "RUN_ENDED")
                    if row.get("goal_id") == "reflex:breathing"]

        try:
            if initial != "no-route":
                await until(lambda: len(ends()) == 1)
            else:
                await observe(6)
            initial_count = int(initial != "no-route")
            assert len(child.sent) == initial_count
            child.water.update(escape=None, escape_status="UNKNOWN")
            await observe(5)
            assert session.perception.get("WaterEscapeStatus").state.value == 2
            child.water.update(escape="surface", escape_status="CLEAR")
            await observe(5)
            if initial == "no-route":
                await until(lambda: len(ends()) == 1)
                assert ends()[0]["reason"] == "OBSERVED_BREATHABLE_ESCAPE"
            else:
                assert len(child.sent) == initial_count
                child.water.update(escape=None, escape_status="OBSTRUCTED")
                await observe(5)
                child.water_mode = "surface"
                child.water.update(escape="surface", escape_status="CLEAR")
                await observe()
                if initial == "unreleased":
                    await observe(5)
                    assert len(child.sent) == 1 and not journal.ready()
                else:
                    await until(lambda: len(ends()) == 2)
                    assert ends()[-1]["reason"] == "OBSERVED_BREATHABLE_ESCAPE"
                    assert journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_water_reflex_actor_scope_and_availability():
    from types import SimpleNamespace

    from relay_v02.perception import State
    from relay_v02.reflex import Reflex

    p = SimpleNamespace(body_available=True, body_epoch=1, self_id="self", session_id="s")
    ready = True
    action = SimpleNamespace(
        capability=SimpleNamespace(operations={"SWIM"}, perception=p),
        world=SimpleNamespace(confirmed_available=lambda *_: ready),
    )
    reflex = Reflex(action, None, asyncio.Event())
    offered = []
    reflex._offer = lambda _, skill: offered.append(skill.target)

    def frame(oxygen):
        return SimpleNamespace(percepts=tuple(State(k, v) for k, v in {
            "BodyInWater": 1, "BodySubmerged": 1, "BodyOxygen": oxygen,
            "WaterEscape": 1, "WaterEscapeStatus": 1,
            "PositionX": 0, "PositionY": 64, "PositionZ": 0,
        }.items()))

    first = p.body_frame = frame(10)
    reflex.observe_water(first)
    for oxygen in range(9, -1, -1):
        p.body_frame = frame(oxygen)
        reflex.observe_water(p.body_frame)
    assert len(offered) == 1  # Oxygen loss alone is not a new physical grant.
    ready = False
    reflex.observe_water(p.body_frame)
    assert len(offered) == 1
    ready = True
    reflex.observe_water(p.body_frame)
    assert len(offered) == 2
    p.body_epoch += 1
    p.body_frame = frame(0)
    reflex.observe_water(first)  # Old body frame cannot offer the new action.
    assert len(offered) == 2
    reflex.observe_water(p.body_frame)
    assert len(offered) == 3


def test_submerged_segment_retires_without_breathing_success_then_new_pose_can_surface(tmp_path, monkeypatch):
    async def case():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "安全に呼吸する。", []))
        child = WaterChild(journal, "segment")

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(SETTINGS, journal=journal, operations=frozenset({"MOVE"}))
        stop, worker, session = await started(root, MockBackend(), body)

        def ends():
            return [row for row in events(session, "RUN_ENDED")
                    if row.get("goal_id") == "reflex:breathing"]

        try:
            await until(lambda: len(ends()) == 1)
            assert ends()[0]["outcome"] != "SUCCESS"
            assert ends()[0]["reason"] == "EFFECT_AUTHORITY_RELEASED" and journal.ready()
            assert session.perception.get("BodySubmerged").state.value == 1
            assert child.escape_y == 66
            # A new native body observation at the changed pose can authorize
            # the next request; what the first partial writer did is retired.
            child.water_mode = "surface"
            child.emit("move")
            await session.perception.wait_through(child.seq)
            await until(lambda: len(ends()) == 2)
            assert len(child.sent) == 2 and journal.ready()
            assert ends()[1]["reason"] == "OBSERVED_BREATHABLE_ESCAPE"
            assert session.perception.get("BodySubmerged").state.value == 0
            for _ in range(10):
                child.emit("move")
                await session.perception.wait_through(child.seq)
            assert len(ends()) == 2 and len(child.sent) == 2
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())
