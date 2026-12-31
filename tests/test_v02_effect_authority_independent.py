"""Independent native queue and journal controls for generic released effects."""
import asyncio
import sqlite3

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    MineflayerEffectResult,
)
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.plugins import Ref
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b2_live_effects import records
from test_v02_c_creation import CreateChild


class ReleasedPlaceChild(CreateChild):
    def __init__(self,journal, mode):
        super().__init__(journal)
        self.mode = mode
        self.stopped = False

    async def send_creation(self,key,*,witness,effect_name):
        if effect_name != "place_oak_plank":
            return await super().send_creation(key,witness=witness,effect_name=effect_name)
        self.sent.append(effect_name)
        self.seq += 1
        self.inbox.put_nowait(MineflayerEffectResult(
            "native",self.seq,key,effect_name,"rejected","placement_witness_lost",
            authority_released=True if self.mode != "no-proof" else None,
        ))
        if self.mode == "stop-after":
            self.stopped = True

    async def send_observe(self,key,**kwargs):
        if key.endswith(":authority_release") and self.mode == "missing-probe":
            raise OSError("unavailable probe")
        return await super().send_observe(key,**kwargs)


@pytest.mark.parametrize("mode",["released","no-proof","missing-probe","stop-after"])
def test_place_unknown_cannot_equal_success_and_new_work_is_independent(tmp_path,monkeypatch,mode):
    async def scenario():
        root=tmp_path/"self"
        ident=create(root,"Explore",[])
        journal=EffectJournal.create(root/"world.sqlite3",ident)
        child=ReleasedPlaceChild(journal,mode)
        async def launch(*args,**kwargs):
            return child
        monkeypatch.setattr(MineflayerProcessSession,"launch",launch)
        body=LiveBody(child.started.config,journal=journal,operations=frozenset({"CRAFT","PLACE"}))
        body.bind_action_stop(lambda: child.stopped)
        await body.connect(ident,"session")
        async def read():
            while True:
                await body.observe()
        reader=asyncio.create_task(read())
        try:
            await until(lambda: body.channel is not None and body.channel.latest is not None)
            crafted=await body.operate("CRAFT","oak_planks",Ref(ident,"session","craft-run","craft"))
            assert crafted.outcome=="SUCCESS"
            placed=await body.operate("PLACE",child.site.target,Ref(ident,"session","place-run","place"))
            assert placed.sequence is None
            assert placed.reason==("EFFECT_AUTHORITY_RELEASED" if mode in {"released", "stop-after"} else "HOLD")
            assert child.sent==["craft_oak_planks","place_oak_plank"] and child.planks==4
            if mode in {"released", "stop-after"}:
                assert journal.ready() and not body._hold and len(records(journal))==1
                with sqlite3.connect(journal.path) as db:
                    row=db.execute("SELECT request_id,outcome,reason FROM retired_operations").fetchone()
                assert row==("place","UNKNOWN","EFFECT_AUTHORITY_RELEASED")
                child.logs, child.planks = 1, 0
                child.emit("inventory")
                await until(lambda: body.channel.latest.snapshot.inventory[0].name=="oak_log")
                again=await body.operate("CRAFT","oak_planks",Ref(ident,"session","new-run","new"))
                if mode == "stop-after":
                    assert again.reason == "STALE_TARGET" and child.sent == ["craft_oak_planks", "place_oak_plank"]
                else:
                    assert again.outcome=="SUCCESS" and child.sent[-1]=="craft_oak_planks"
                assert journal.ready()
            else:
                assert body._hold and not journal.ready()
                assert records(journal)[-1][2]=="PREPARED_UNRESOLVED"
        finally:
            reader.cancel()
            await asyncio.gather(reader,return_exceptions=True)
            await body.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("effect",["equip_item","consume_held","clear_controls","menu_open","sleep_at_bed"])
def test_non_audited_effect_never_admits_generic_release(effect):
    with pytest.raises(MineflayerAdapterProtocolError):
        MineflayerEffectResult("native",2,"request:"+effect,effect,"rejected","test",authority_released=True)


@pytest.mark.parametrize("reason", ("dig_target_changed", "dig_scope_changed"))
def test_audited_dig_rejection_may_carry_only_authority_release(reason):
    # An acknowledged writer retirement is not proof of block removal.
    ack = MineflayerEffectResult("native", 2,"request:dig_block", "dig_block",
        "rejected", reason, authority_released=True)
    assert ack.result == "rejected" and ack.dispatch is None
    assert ack.authority_released is True
    with pytest.raises(MineflayerAdapterProtocolError):
        MineflayerEffectResult("native", 2,"request:dig_block", "dig_block",
            "rejected", reason, dispatch="NOT_APPLIED", authority_released=True)
