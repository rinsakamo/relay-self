"""Existing route-review/long-goal/L1 path, exact repeated-kind physical cells."""
import asyncio
import json
import os
from dataclasses import replace
from itertools import count
from pathlib import Path
from types import SimpleNamespace

import pytest

from adapters.mineflayer import v02_move
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerObservation
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_gather import GatherObservation
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.decision import ROUTE_REVIEW_GOAL, Capability, Skill
from relay_v02.llama_think import question_payload
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, Perception, State
from relay_v02.plugins import MockBackend, MockInference
from relay_v02.route_construction import RouteObstruction, TerrainChoice
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records
from test_v02_c_move_destination_runtime import CONFIG_WITH_LOOK
from test_v02_frontier_move_wire import TARGET, RoutedFrontierChild

SCOPE = ("minecraft:overworld", 1)
ANCHOR = (0, 64, 2)
DIRECTIONS = ((1,0), (0,1), (-1,0), (0,-1))
CELLS = tuple((dx,64+dy,2+dz) for dx,dz in DIRECTIONS for dy in (0,1))
EAST = CELLS[:2]
WEST = CELLS[4:6]


class WallChild(RoutedFrontierChild):
    """Synthetic Native facts; actual LiveBody, exact target and WAL boundary."""
    def __init__(self,journal,mode):
        self.wall_directions = DIRECTIONS[:2] if mode == "matched" else DIRECTIONS
        self.remaining = {(dx,64+dy,2+dz) for dx,dz in self.wall_directions for dy in (0,1)}
        self.before = None
        self.removed = None
        self.applied = []
        self.world_epoch = 1
        self.wall_mode = mode
        super().__init__(journal,2.0,0.0,0,terminal="BLOCKED",next_walk="NO_LANE")
        self.started.config = replace(CONFIG_WITH_LOOK,gather="dig")

    async def receive(self):
        row=await super().receive()
        if not isinstance(row,MineflayerObservation):
            return row
        post_move = self.drive_end is not None and row.snapshot.position.z>=2
        scope=(SCOPE[0],self.world_epoch)
        walls = tuple(ObservedBlock(*cell,"dirt") for cell in CELLS if cell in self.remaining) if (
            post_move and self.wall_mode!="no-walls" and self.world_epoch==1) else ()
        # Ordinary gaze list has no wall: exact same-kind adjacent cells are
        # independent observations, not a virtual LOOK target.
        general = (ObservedBlock(0,63,2,"grass_block"),)
        proof = None
        if self.removed is not None and self.before is not None and (
            row.request_id or "").startswith(self.before[:-7]+":after:"):
            proof = GatherObservation(self.before,*scope,self.removed,())
        return replace(row,snapshot=replace(row.snapshot,hand_ready=True,
            observed_objects=ObservedObjects(*scope,general,(),adjacent_walls=walls),gather=proof))

    async def send_dig_block(self,key,*,witness,cell):
        assert witness==self.before and cell in self.remaining
        assert any(r[2]=="PREPARED_UNRESOLVED" for r in records(self.journal))
        self.sent.append("dig_block")
        self.remaining.remove(cell)
        self.applied.append(cell)
        self.removed=cell
        self.ack(key,"dig_block")

    async def send_observe(self,key,*,settled_step=None,destination=None):
        if "dig_block" in self.sent or self.drive_end is not None and key.endswith(":before"):
            if key.endswith(":before"):
                self.before=key
                self.removed=None
            if ":after:" in key and self.removed is not None:
                # Only a two-high explicitly cleared direction has a new
                # locally safe fixture lane. No path before both operations.
                opening=next(((dx,dz) for dx,dz in self.wall_directions if not {
                    (dx,64,2+dz),(dx,65,2+dz)} & self.remaining),None)
                if opening is not None:
                    dx,dz=opening
                    self.site=self.offer(self.seq+1)
                    self.site.update(dx=dx,dz=dz)
                    self.site["walk"]["control"]={(1,0):"right",(-1,0):"left",(0,1):"forward",(0,-1):"back"}[opening]
            self.emit("probe",key)
            return
        await super().send_observe(key,settled_step=settled_step,destination=destination)


class PlanBackend(MockBackend):
    def __init__(self, mode):
        self.mode=mode
        self.questions=[]
        self.selects=[]
        self.waiting=asyncio.Event()
        self.release=asyncio.Event()
        self.physical_prompts=[]

    def capture(self,name,data):
        path=os.getenv("TERRAIN_PLAN_CAPTURE")
        if path:
            Path(path).mkdir(exist_ok=True,parents=True)
            Path(path,name).write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n")

    async def select(self,prompt,identifiers):
        data=json.loads(prompt)
        self.selects.append(data)
        opts=data["options"]
        long=[(k,item) for k,item in opts.items() if isinstance(item,dict)
              and item["goal_id"].startswith("long_goal:CONDITION:") and item["skill"]["skill_id"]=="DIG"]
        if long:
            self.physical_prompts.append(data)
            nth=len(self.physical_prompts)
            self.capture(f"l1-{nth}.json",dict(prompt=data,identifiers=list(identifiers)))
            external=os.getenv("TERRAIN_PLAN_L1_ANSWERS")
            if external:
                answers=json.loads(Path(external).read_text())
                if nth<=len(answers):
                    assert answers[nth-1] in identifiers
                    return answers[nth-1]
            return max(long,key=lambda v:v[1]["score"])[0]
        if not self.questions:
            for k,item in opts.items():
                if isinstance(item,dict) and item["goal_id"]==ROUTE_REVIEW_GOAL:
                    return k
        return next(k for k,v in opts.items() if v=="DEFER")

    def begin_question(self,source,*,max_tokens=None,admit=None):
        async def run():
            if admit and not admit():
                return ""
            payload=question_payload(source,model="fixture",max_tokens=max_tokens)
            data=json.loads(payload["messages"][1]["content"])
            self.questions.append(data)
            self.capture("l2.json",payload)
            choices=data.get("long_goal_options",{})
            self.waiting.set()
            if self.mode=="stale":
                await self.release.wait()
            result={"intent":{"kind":"REFLECT"},"question":"どこに通路を作れるだろうか？","hypotheses":[]}
            external=os.getenv("TERRAIN_PLAN_L2_ANSWER")
            if external:
                return Path(external).read_text()
            target=WEST if self.mode=="hidden" else EAST
            refs=[next((k for k,v in choices.items() if v["kind"]=="terrain" and
                       tuple(v["cell"])==cell and v["subject"]=="air"),None) for cell in target]
            if all(refs):
                result["intent"]={"kind":"LONG_GOAL","proposal":{"purpose":"観測した同じ方向に二段の開口を作る",
                    "steps":[{"ref":ref} for ref in refs],
                    "maintain":["足元・頭上・出口を再確認する"]}}
            self.capture("l2-answer-mechanical.json",{"result":result})
            return json.dumps({"result":result},ensure_ascii=False)
        return MockInference(asyncio.create_task(run()))


@pytest.mark.parametrize("mode",["normal","hidden","matched","no-walls","stale"])
def test_actual_blocked_move_two_same_kind_walls_normal_route_plan(tmp_path, monkeypatch, mode):
    async def run():
        root=tmp_path/"self"
        journal=EffectJournal.create(root/"world.sqlite3",create(root,"慎重に移動する。",[]))
        child=WallChild(journal,mode)
        async def launch(*args,**kwargs):
            return child
        monkeypatch.setattr(MineflayerProcessSession,"launch",launch)
        monkeypatch.setattr(v02_move,"monotonic_ns",count(1_000_000_000,220_000_000).__next__)
        body=LiveBody(child.started.config,journal=journal,operations=frozenset({"MOVE","LOOK","DIG"}))
        backend=PlanBackend(mode)
        stop,worker,s=await started(root,backend,body)
        try:
            # Establish the actual matched MOVE:NO_ROUTE/NO_LANE incident
            # through existing Action/WAL before ordinary autonomous SELECT.
            result=await s.execution.action.run(Skill("MOVE","MOVE","StepOpen",TARGET),s.execution._ref())
            assert result.reason=="DESTINATION_BLOCKED" and journal.ready()
            frame=s.perception.body_frame
            assert frame.route_obstruction is not None and frame.route_obstruction.cell==ANCHOR
            assert len(frame.terrain_choices)==(0 if mode=="no-walls" else 4 if mode=="matched" else 8)
            await until(lambda:backend.waiting.is_set())
            data=backend.questions[0]
            choices={k:v for k,v in data.get("long_goal_options",{}).items() if v["kind"]=="terrain"}
            if mode=="stale":
                child.world_epoch=2
                child.emit("move")
                await s.perception.wait_through(child.seq)
                backend.release.set()
            if mode in ("no-walls","stale"):
                await until(lambda:any(e["skill_id"]=="QUESTION" for e in events(s,"RUN_ENDED")))
                await asyncio.sleep(.04)
                assert child.sent==["start","stop"] and journal.ready()
                assert not s.execution.capability.long_goals.view()
                assert not child.applied
                if mode=="no-walls":
                    assert not choices and not data.get("next_goal_options")
                return
            assert len(choices)>=2
            assert set(data["long_goal_terrain"])==set(choices)
            assert all(row=={"operation":"DIG","block":"dirt"} for row in data["long_goal_terrain"].values())
            if mode=="hidden":
                # West is outside the compact req:N window but it remains an
                # actual fitted lg:N condition and current physical binding.
                shown={tuple(v["cell"]) for v in data["next_goal_options"].values()}
                assert not shown.intersection(WEST)
            await until(lambda:len([e for e in events(s,"RUN_ENDED") if e["skill_id"]=="DIG"])==2)
            expected=WEST if mode=="hidden" else EAST
            external=os.getenv("TERRAIN_PLAN_L2_ANSWER")
            if external:
                raw_result=json.loads(Path(external).read_text())["result"]
                proposal=raw_result.get("long_goal") or raw_result["intent"]["proposal"]
                expected=tuple(tuple(data["long_goal_options"][step["ref"]]["cell"]) for step in proposal["steps"])
                assert len(expected)==2 and any(set(expected)==set(CELLS[i:i+2]) for i in range(0,len(CELLS),2))
            assert tuple(child.applied)==expected
            book=s.execution.capability.long_goals.view()
            assert len(book)==1 and book[0]["state"]=="COMPLETED" and book[0]["index"]==2
            ends=[e for e in events(s,"RUN_ENDED") if e["skill_id"]=="DIG"]
            assert all(e["reason"]=="OBSERVED_BLOCK_REMOVAL" and e["long_goal_selection"] for e in ends)
            assert child.sent==["start","stop","dig_block","dig_block"] and journal.ready()
            assert s.perception.body_frame.route_obstruction is None
            # A new fixture lane was independently offered only once both walls
            # were actually removed. Existing Body and Capability requalify it.
            assert s.perception.body_frame.walk is not None
            # Normal long-goal edits did not need a prior ACT_OBSERVE
            # prediction. Their independently corroborated individual
            # effects are eligible for ordinary DREAM, not global passage.
            assert all(e["ordinary_observed_outcome"]["observed_outcome"]=="SUCCESS" for e in ends)
            backend.capture("result.json",dict(cells=child.applied,book=book,events=events(s,"RUN_ENDED"),
                physical_prompts=backend.physical_prompts,wal=records(journal),route_cleared=True))
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
        if mode == "normal":
            from relay_v02.memory import memory
            from relay_v02.storage import restore
            saved=restore(root)
            with memory(root,saved.self_id) as db:
                dreams=db.dream_candidates(str(saved.self_id),saved.generation)
                learned=next(dict(row.facts)["local_action_observation"] for row in dreams
                             if "local_action_observation" in dict(row.facts))
                assert learned["basis"]=="SINGLE_ORDINARY_OBSERVED_ACTION_CURRENT_UNVERIFIED"
                assert learned["subject"]=="dirt" and learned["observed_outcome"]=="SUCCESS"
    asyncio.run(run())


def test_live_binding_not_discarded_by_compact_window_or_mixed_place():
    p=Perception("self","session")
    cap=Capability(p,SimpleNamespace(classified=lambda _:(),classify=lambda _:None))
    cap.operations=frozenset({"MOVE","DIG","PLACE"})
    route=RouteObstruction(SCOPE,ANCHOR,1)
    walls=tuple(ObservedBlock(*c,"dirt") for c in CELLS)
    digs=tuple(TerrainChoice("DIG","dig:"+format(i+1,"032x"),cell,"dirt",route)
               for i,cell in enumerate(CELLS))
    place=TerrainChoice("PLACE","minecraft:overworld@1:0:63:3#oak_planks",(0,63,3),"oak_planks",route)
    states=(State("BodyHealth",20),State("BodyHunger",20),State("Threat",0),State("HandReady",1),
            State("NearbyReady",1),State("PositionX",0),State("PositionY",64),State("PositionZ",2),
            State("Inventory",2,"oak_planks"),State("PlaceCell",0,place.target))
    frame=Frame("self","session",1,0,states,observed_objects=ObservedObjects(*SCOPE,(),(),adjacent_walls=walls),
        route_obstruction=route,terrain_choices=(*digs,place),terrain_dig_refs=tuple(c.target for c in digs),
        gather_offers=tuple(("DIG",c.target) for c in digs),gather_kinds=tuple((c.target,c.block) for c in digs))
    assert p.receive(frame)
    assert len(cap.terrain_bindings())==9
    visible=cap.terrain_options()
    assert len(visible)==4 and place in visible
    chosen=next(c for c in visible if c.operation=="DIG")
    source=SimpleNamespace(review=route,goal_id=ROUTE_REVIEW_GOAL,next_goal_refs=(("req:1",chosen),))
    assert cap.offer_terrain(source,chosen)
    shifted=replace(frame,sequence=2,terrain_choices=(*reversed(digs),place))
    assert p.receive(shifted)
    assert chosen not in cap.terrain_options()
    assert cap.construction_candidate().skill.target==chosen.target
    assert len([c for c in cap.long_goal_options() if c.kind=="terrain"])==9
