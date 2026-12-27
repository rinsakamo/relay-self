"""Optional current HOME observation, independent from movement."""
import json

import pytest

from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    parse_mineflayer_line,
)
from relay_v02.home_knowledge import CurrentHome
from test_mineflayer_process_session import observation_line


def wire(home):
    doc = json.loads(observation_line())
    doc["snapshot"]["actor"] = {"entity_id":10,"spawn_seq":1}
    doc["life_view"] = {"bed_reachable": None, "current_home": home}
    doc["sleep"] = None
    return doc


def parse(doc, **kw):
    return parse_mineflayer_line(json.dumps(doc), life_view="v1", sleep=True, **kw)


def test_current_home_optional_and_scope_validated():
    home = dict(level="minecraft:overworld", epoch=1, cell=[0,64,0])
    doc = wire(home)
    assert parse(doc).current_home == CurrentHome("minecraft:overworld",1,(0,64,0))
    doc["life_view"].pop("current_home")
    assert parse(doc).current_home is None
    doc=wire(None)
    assert parse(doc).current_home is None
    for bad in (home|{"epoch":0}, home|{"cell":[0,64,False]}, home|{"cell":[0,64]},
                home|{"extra":1}):
        with pytest.raises(MineflayerAdapterProtocolError):
            parse(wire(bad))
    missing=wire(home)
    missing["snapshot"].pop("actor")
    with pytest.raises(MineflayerAdapterProtocolError):
        parse(missing)


def test_runtime_repair_without_move_then_lost_bed_revokes(tmp_path, monkeypatch):
    import asyncio
    from dataclasses import replace

    from adapters.mineflayer.process_session import MineflayerProcessSession
    from adapters.mineflayer.python_protocol import MineflayerObservation
    from adapters.mineflayer.v02_effects import EffectJournal
    from adapters.mineflayer.v02_live import LiveBody
    from relay_v02.plugins import MockBackend
    from relay_v02.storage import create
    from test_v02_a2 import until
    from test_v02_b1_stop import events, started
    from test_v02_c_creation import CreateChild

    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root,"拠点を維持したい", []))

    class Child(CreateChild):
        home = CurrentHome("minecraft:overworld",1,(0,64,0))

        async def receive(self):
            row = await super().receive()
            return replace(row,current_home=self.home) if isinstance(row,MineflayerObservation) else row

    child=Child(journal)
    child.logs,child.planks=0,4
    child.started.config=replace(child.started.config, sleep=True, life_view="v1")

    class Once(MockBackend):
        done=False
        async def select(self, prompt, identifiers):
            options=json.loads(prompt)["options"]
            if not self.done:
                self.done=True
                return next(k for k,v in options.items() if isinstance(v,dict) and v["skill"]["operation"]=="PLACE")
            return next(k for k,v in options.items() if v=="DEFER")

    async def launch(*args, **kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession,"launch",launch)

    async def scenario():
        body=LiveBody(child.started.config,journal=journal,operations=frozenset({"CRAFT","PLACE","SLEEP"}))
        stop, worker, session = await started(root,Once(),body)
        try:
            await until(lambda: bool(events(session,"RUN_ENDED")))
            assert events(session,"RUN_ENDED")[0]["reason"]=="OBSERVED_PLACEMENT"
            assert not session.perception.body_frame.walk
            child.readback=None
            child.emit("inventory")
            await session.perception.wait_through(child.seq)
            cap=session.execution.capability
            await until(lambda: bool(cap.exploration.home_maintenance.targets))
            assert cap.exploration.home_maintenance.targets==(child.site.target,)
            child.home=None
            child.emit("inventory")
            await session.perception.wait_through(child.seq)
            await until(lambda: not cap.exploration.home_maintenance.targets)
            assert child.sent==["place_oak_plank"] and journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)

    asyncio.run(scenario())
