"""CPU native-effect and ordinary selection witnesses for the first CREATE skills."""

import asyncio
import json
from dataclasses import replace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    MineflayerInventoryItem,
    MineflayerObservation,
    MineflayerStreamDecoder,
    encode_creation,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_creation import CreateReadback, CreationView, PlaceCell
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.creation import creation_target
from relay_v02.decision import Capability, Schema
from relay_v02.perception import Frame, Perception, State
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_mineflayer_process_session import observation_line, started_line
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records
from test_v02_b2_live_move import CONFIG, ScriptedChild


def test_material_and_site_produce_distinct_ordinary_candidates():
    p = Perception("self", "session")
    cap = Capability(p, None)
    cap.operations = frozenset({"CRAFT", "PLACE"})
    schema = Schema(cap.replace)
    cap.exploration = schema
    site = "overworld@1:1:64:0"
    p.receive(Frame("self", "session", 1, 0, (
        State("CraftReady", 1), State("CraftReady", 1, "oak_planks"), State("Inventory", 1, "oak_log"),
        State("Inventory", 0, "oak_planks"), State("PlaceCell", 0, site),
    )))
    assert schema.observe_creation(p, cap.operations)
    choices = tuple(cap.candidates())
    assert [(c.skill.skill_id, c.skill.target) for c in choices] == [("CRAFT", "oak_planks")]

    p.receive(Frame("self", "session", 2, 1, (
        State("CraftReady", 0), State("Inventory", 0, "oak_log"),
        State("Inventory", 4, "oak_planks"), State("PlaceCell", 0, site),
    )))
    assert schema.observe_creation(p, cap.operations)
    choices = tuple(cap.candidates())
    assert [(c.skill.skill_id, c.skill.target) for c in choices] == [("PLACE", site)]
    assert not schema.observe_creation(p, cap.operations)  # Resampling is not a new opening.

    p.receive(Frame("self", "session", 3, 2, (
        State("Inventory", 4, "oak_planks"), State("CraftReady", None),
    )))
    assert creation_target(p, "PLACE") is None  # An omitted cell is not an active binding.
    assert schema.observe_creation(p, cap.operations)
    assert not tuple(cap.candidates())


def test_generic_readiness_does_not_invent_historical_oak_recipe():
    p = Perception("self", "session")
    assert p.receive(Frame("self", "session", 1, 0, (
        State("HandReady", 1), State("CraftReady", 1),
        State("Inventory", 1, "oak_log"), State("Inventory", 0, "oak_planks"),
    )))
    assert creation_target(p, "CRAFT") is None


def test_wire_creation_is_negotiated_and_cannot_carry_extra_effect_authority():
    start = json.loads(started_line())
    start["config"].update(port=25579, version="1.21.8", creation="both")
    decoder = MineflayerStreamDecoder()
    assert decoder.decode(json.dumps(start)).config.creation == "both"
    row = json.loads(observation_line())
    cell = dict(level="minecraft:overworld", epoch=1, x=1, y=64, z=2)
    row["snapshot"]["creation"] = dict(
        craft_ready=False, site=None,
        readback=dict(witness="r:before", effect="place_oak_plank", logs=0, planks=3, cell=cell),
    )
    assert decoder.decode(json.dumps(row)).snapshot.creation.readback.cell.target == (
        "minecraft:overworld@1:1:64:2"
    )
    for mode in ("off", "craft"):
        with pytest.raises(MineflayerAdapterProtocolError):
            parse_mineflayer_line(json.dumps(row), creation=mode)
    for change in (dict(cell=None), dict(logs=True), dict(witness="x"), dict(effect="craft_oak_planks")):
        altered = row["snapshot"]["creation"]
        original = altered["readback"]
        altered["readback"] = {**original, **change}
        with pytest.raises(MineflayerAdapterProtocolError):
            parse_mineflayer_line(json.dumps(row), creation="both")
        altered["readback"] = original
    ack = dict(
        type="effect_result", session_id="session-1", seq=2,
        action_id="r:place_oak_plank", effect="place_oak_plank", result="applied", error=None,
    )
    assert decoder.decode(json.dumps(ack)).effect == "place_oak_plank"
    with pytest.raises(MineflayerAdapterProtocolError):
        parse_mineflayer_line(json.dumps(ack), creation="craft")
    assert "cell" not in json.loads(encode_creation("r:place_oak_plank", "place_oak_plank", "r:before"))
    with pytest.raises(MineflayerAdapterProtocolError):
        encode_creation("foreign:place_oak_plank", "place_oak_plank", "r:before")


class CreateChild(ScriptedChild):
    def __init__(self, journal, failure=None):
        self.logs, self.planks = 1, 0
        self.site = PlaceCell("minecraft:overworld", 1, 1, 64, 0)
        self.readback = None
        self.failure = failure
        super().__init__(journal)
        self.started.config = replace(CONFIG, creation="both")

    async def receive(self):
        msg = await super().receive()
        if not isinstance(msg, MineflayerObservation):
            return msg
        return replace(msg, snapshot=replace(
            msg.snapshot,
            inventory=tuple(
                MineflayerInventoryItem(name, count, slot)
                for slot, name, count in ((9, "oak_log", self.logs), (10, "oak_planks", self.planks))
                if count
            ),
            creation=CreationView(
                self.logs > 0, self.site if (
                    self.readback is None or self.readback.effect == "craft_oak_planks"
                ) else None,
                self.readback,
            ),
        ))

    async def send_creation(self, key, *, witness, effect_name):
        assert records(self.journal)[-1][2:] == ("PREPARED_UNRESOLVED", None)
        assert witness == self.probes[-1] == key.split(":" + effect_name)[0] + ":before"
        self.sent.append(effect_name)
        if self.failure == "stop-inflight":
            await asyncio.Future()
        self.ack(key, effect_name)
        cell = None
        if effect_name == "craft_oak_planks":
            self.logs, self.planks = 0, 4
        else:
            self.planks -= 1
            cell = self.site
        if self.failure == "ack-only":
            return
        if self.failure == "foreign-witness":
            witness = "other:before"
        if self.failure == "foreign-place" and cell is not None:
            cell = replace(self.site, x=8)
        self.readback = CreateReadback(witness, effect_name, self.logs, self.planks, cell)


class DeferBackend(MockBackend):
    async def select(self, prompt, identifiers):
        options = json.loads(prompt)["options"]
        assert any(isinstance(value, dict) and value["skill"]["skill_id"] == "CRAFT"
                   for value in options.values())
        return next(label for label, value in options.items() if value == "DEFER")


@pytest.mark.parametrize(
    "failure", [None, "ack-only", "foreign-witness", "foreign-place", "defer", "stop-inflight"]
)
def test_runtime_create_requires_correlated_world_witness_and_journal(tmp_path, monkeypatch, failure):
    async def scenario():
        individual = tmp_path / "individual"
        journal = EffectJournal.create(individual / "world.sqlite3", create(individual, "test", []))
        child = CreateChild(journal, failure)

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"CRAFT", "PLACE"}))
        backend = DeferBackend() if failure == "defer" else MockBackend()
        stop, worker, session = await started(individual, backend, body)
        try:
            if failure == "defer":
                await until(lambda: session.execution.cognition.latest
                            and session.execution.cognition.latest["status"] == "DEFER")
                assert child.sent == [] and records(journal) == []
                return
            if failure == "stop-inflight":
                await until(lambda: child.sent == ["craft_oak_planks"])
                stop.set()
                await asyncio.wait_for(worker, 2)
                assert [r["reason"] for r in events(session, "RUN_ENDED")] == ["CANCELLED_AFTER_DISPATCH"]
                assert len(child.sent) == 1 and not journal.ready()
                assert records(journal)[0][2:] == ("PREPARED_UNRESOLVED", None)
                assert not body.restart_safe
                return
            count = 2 if failure in (None, "foreign-place") else 1
            await until(lambda: len(events(session, "RUN_ENDED")) >= count)
            runs = events(session, "RUN_ENDED")
            assert child.sent == ["craft_oak_planks", "place_oak_plank"][:count]
            assert len(child.readers) == 1
            assert len(records(journal)) == count
            if failure is None:
                assert [r["reason"] for r in runs] == ["OBSERVED_CRAFT", "OBSERVED_PLACEMENT"]
                assert all(row[2] == "OBSERVED" and json.loads(row[3]) for row in records(journal))
                assert journal.ready()
            else:
                assert runs[-1]["outcome"] == "UNKNOWN" and records(journal)[-1][2] == "PREPARED_UNRESOLVED"
                assert not journal.ready()
                assert body._hold
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(scenario())


def test_first_restored_body_frame_qualifies_ordinary_creation_without_an_extra_probe(
    tmp_path, monkeypatch
):
    async def scenario():
        individual = tmp_path / "individual"
        journal = EffectJournal.create(individual / "world.sqlite3", create(individual, "test", []))
        child = CreateChild(journal)
        child.logs = 0

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"CRAFT", "PLACE"}))
        stop, worker, session = await started(individual, DeferBackend(), body)
        try:
            assert not session.execution.capability.goals
            child.health = 0
            child.emit("death")
            await until(lambda: not session.execution.capability.operations)
            child.health, child.logs = 20, 1
            child.emit("respawn")
            child.emit("spawn")
            await until(lambda: session.execution.cognition.latest
                        and session.execution.cognition.latest["status"] == "DEFER")
            assert child.probes == [] and child.sent == [] and records(journal) == []
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(scenario())


class MultiCreationChild(CreateChild):
    """Wire-backed body fixture with simultaneous physically feasible alternatives."""
    def __init__(self, journal):
        super().__init__(journal)
        self.stock = {"oak_log": 2, "oak_planks": 1, "birch_log": 1, "spruce_log": 1}
        self.selected = []
        self.done = set()
        self.east = self.site
        self.west = replace(self.site, x=-1, material="birch_planks")

    async def receive(self):
        msg = await ScriptedChild.receive(self)
        if not isinstance(msg, MineflayerObservation):
            return msg
        inventory = tuple(MineflayerInventoryItem(name, count, 9 + i)
                          for i, (name, count) in enumerate(self.stock.items()) if count)
        recipes = tuple(name for name in ("oak_planks","birch_planks","spruce_planks")
                        if self.stock.get(name.replace("_planks","_log"),0))
        sites = tuple(site for site in (self.east,self.west)
                      if site.target not in self.done and self.stock.get(site.material or "oak_planks",0))
        # Exercise the actual checked wire decoder for every fixture frame.
        row = json.loads(observation_line())
        def cell(value):
            return {key:getattr(value,key) for key in ("level","epoch","x","y","z","material")
                    if getattr(value,key) is not None}
        proof = self.readback
        row["snapshot"]["creation"] = {
            "craft_ready":bool(recipes),"site":None,"readback":None,
            "recipes":list(recipes),"sites":[cell(x) for x in sites],
        }
        if proof:
            row["snapshot"]["creation"]["readback"] = dict(
                witness=proof.witness,effect=proof.effect,logs=proof.logs,planks=proof.planks,
                cell=cell(proof.cell) if proof.cell else None,
                **({"recipe":proof.recipe} if proof.recipe else {}),
            )
        view=parse_mineflayer_line(json.dumps(row),creation="both").snapshot.creation
        return replace(msg,snapshot=replace(msg.snapshot,inventory=inventory,creation=view))

    async def send_creation(self,key,*,witness,effect_name,target):
        assert records(self.journal)[-1][2:]==("PREPARED_UNRESOLVED",None)
        self.selected.append(target)
        self.sent.append(effect_name)
        if effect_name=="craft_oak_planks":
            assert target=="birch_planks"
            self.stock["birch_log"]-=1
            self.stock["birch_planks"]=self.stock.get("birch_planks",0)+4
            self.readback=CreateReadback(witness,effect_name,self.stock["birch_log"],self.stock["birch_planks"],None,target)
        else:
            assert target==self.west.target
            self.stock["birch_planks"]-=1
            self.done.add(target)
            self.readback=CreateReadback(witness,effect_name,self.stock["birch_log"],self.stock["birch_planks"],self.west)
        self.ack(key,effect_name)


class MultiCreationBackend(MockBackend):
    def __init__(self, west):
        super().__init__()
        self.west=west
        self.prompts=[]
        self.choices=[]

    async def select(self,prompt,identifiers):
        data=json.loads(prompt)
        self.prompts.append(data)
        options={k:v["skill"]["target"] for k,v in data["options"].items() if v!="DEFER"}
        target=("birch_planks",self.west)[len(self.choices)] if len(self.choices)<2 else None
        if target in options.values():
            if not self.choices:
                assert "spruce_planks" in options.values()
                assert "oak_planks" not in options.values()  # Existing output: body feasible, Self not short.
            else:
                assert any(t.endswith(":1:64:0") for t in options.values())
            self.choices.append(target)
            return next(k for k,v in options.items() if v==target)
        return next(k for k,v in data["options"].items() if v=="DEFER")


def test_plural_creation_runs_only_explicit_self_targets_through_wire_and_continuity(tmp_path,monkeypatch):
    async def scenario():
        individual=tmp_path/"individual"
        journal=EffectJournal.create(individual/"world.sqlite3",create(individual,"test",[]))
        child=MultiCreationChild(journal)
        async def launch(*args,**kwargs):
            return child
        monkeypatch.setattr(MineflayerProcessSession,"launch",launch)
        body=LiveBody(child.started.config,journal=journal,operations=frozenset({"CRAFT","PLACE"}))
        backend=MultiCreationBackend(child.west.target)
        stop,worker,session=await started(individual,backend,body)
        try:
            await until(lambda:len(events(session,"RUN_ENDED"))>=2)
            rows=events(session,"RUN_ENDED")
            assert child.selected==["birch_planks",child.west.target]
            assert [r["reason"] for r in rows]==["OBSERVED_CRAFT","OBSERVED_PLACEMENT"]
            assert all(row[2]=="OBSERVED" and json.loads(row[3]) for row in records(journal))
            assert journal.ready()
            assert child.stock["oak_log"]==2 and child.stock["oak_planks"]==1
            assert child.stock["birch_planks"]==3 and child.stock["spruce_log"]==1
            for prompt in backend.prompts:
                targets={v["skill"]["target"] for v in prompt["options"].values() if v!="DEFER"}
                for key in ("creation_recipes","creation_sites"):
                    assert set(prompt["current"].get(key,{}))<=targets
        finally:
            stop.set()
            await asyncio.wait_for(worker,2)
    asyncio.run(scenario())


def test_creation_repeat_premise_is_exact_target_not_other_offer():
    from relay_v02.decision import premise

    before={"creation_recipes":{"birch_planks":[2,0],"oak_planks":[2,4]},
            "creation_sites":{"west":4,"east":1}}
    unrelated={"creation_recipes":{"birch_planks":[2,0],"spruce_planks":[3,0]},
               "creation_sites":{"west":4,"north":3}}
    assert premise("CRAFT",before,"birch_planks")==premise("CRAFT",unrelated,"birch_planks")
    assert premise("PLACE",before,"west")==premise("PLACE",unrelated,"west")
    assert premise("CRAFT",before,"oak_planks")!=premise("CRAFT",unrelated,"oak_planks")
    assert premise("PLACE",before,"east")!=premise("PLACE",unrelated,"east")


def test_plural_creation_wire_rejects_duplicate_unadvertised_and_conflicting_alias():
    row=json.loads(observation_line())
    site=dict(level="minecraft:overworld",epoch=1,x=1,y=64,z=0)
    offers=dict(craft_ready=True,site=None,readback=None,recipes=["oak_planks","birch_planks"],sites=[site])
    row["snapshot"]["creation"]=offers
    assert parse_mineflayer_line(json.dumps(row),creation="both").snapshot.creation.offered_recipes==(
        "oak_planks","birch_planks"
    )
    for changes in (
        {"recipes":["oak_planks","oak_planks"]},
        {"recipes":["invented"]},
        {"recipe":"oak_planks"},
        {"sites":[site,{**site,"material":"oak_planks"}]},
        {"sites":[None]},
        {"craft_ready":False},
    ):
        row["snapshot"]["creation"]={**offers,**changes}
        with pytest.raises(MineflayerAdapterProtocolError):
            parse_mineflayer_line(json.dumps(row),creation="both")
    row["snapshot"]["creation"]=offers
    with pytest.raises(MineflayerAdapterProtocolError):
        parse_mineflayer_line(json.dumps(row),creation="craft")
    assert json.loads(encode_creation("r:craft_oak_planks","craft_oak_planks","r:before","birch_planks"))["target"]=="birch_planks"
    with pytest.raises(MineflayerAdapterProtocolError):
        encode_creation("r:craft_oak_planks","craft_oak_planks","r:before","invented")


def test_small_select_view_fits_retained_creation_targets_without_unselected_offer_dump():
    from relay_v02.creation import CREATE_GOALS
    from relay_v02.decision import Candidate, Skill, fit_select_view

    goal_id,description,meter=CREATE_GOALS["PLACE"]
    sites={f"minecraft:overworld@1:{i}:64:0#birch_planks":2 for i in range(80)}
    choices=tuple(Candidate(Skill("PLACE","PLACE",meter,target),goal_id,.3)
                  for target in list(sites)[:24])
    body=dict(current={"creation_sites":sites,"place_site":None},
              goals=[{"goal_id":goal_id,"description":description,"strength":.3}],
              soul="test",understanding=[],recent=[],active=[],profile="DECISION")
    fitted,options=fit_select_view(body,choices,650,ranked=[goal_id])
    assert fitted is not None and len(json.dumps(fitted,ensure_ascii=False,separators=(",",":")))<=650
    selected={c.skill.target for c in options.values() if c is not None}
    assert selected and set(fitted["current"]["creation_sites"])==selected
    assert set(body["current"]["creation_sites"])==set(sites)  # original evidence unchanged
