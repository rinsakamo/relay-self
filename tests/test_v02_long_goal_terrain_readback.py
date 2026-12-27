"""Wire-backed DIG / PLACE terrain facts and exact condition advancement."""
import asyncio
from dataclasses import replace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerAdapterProtocolError
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody, _correlated_terrain_readback
from relay_v02.long_goal import LongGoalBook, LongGoalCondition, LongGoalProposal
from relay_v02.observations import EnvironmentCell, ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, Perception, State
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c_creation import CreateChild
from test_v02_gather_runtime import CELL, LEVEL, GatherChild


class RecordingBody(LiveBody):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.observations = []

    async def observe(self):
        frame = await super().observe()
        self.observations.append((frame, self._raw))
        return frame


@pytest.mark.parametrize("case", ["DIG", "PLACE", "DIG_UNPROVED", "PLACE_FOREIGN"])
def test_actual_runtime_projects_only_exact_terrain_effect_readback(tmp_path, monkeypatch, case):
    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "fixture", []))
        if case.startswith("DIG"):
            child = GatherChild(journal, "local_only" if case == "DIG_UNPROVED" else "both")
            operations = frozenset({"DIG", "ACQUIRE"})
            expected = EnvironmentCell(LEVEL, 1, *CELL, "air")
        else:
            child = CreateChild(journal, "foreign-place" if case == "PLACE_FOREIGN" else None)
            operations = frozenset({"CRAFT", "PLACE"})
            site = child.site
            expected = EnvironmentCell(site.level, site.epoch, site.x, site.y, site.z,"oak_planks")
        async def launch(*args, **kwargs):
            return child
        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = RecordingBody(child.started.config, journal=journal, operations=operations)
        stop,worker,session = await started(root, MockBackend(), body)
        try:
            await until(lambda:len(events(session,"RUN_ENDED")) >= (1 if case=="DIG_UNPROVED" else 2))
            rows=[(f,r) for f,r in body.observations if f.terrain_readback is not None]
            if case in ("DIG_UNPROVED","PLACE_FOREIGN"):
                assert not rows
                return
            assert len(rows)==1
            frame, raw = rows[0]
            assert frame.terrain_readback==expected
            assert frame.native_probe==raw.request_id
            run=next(e for e in events(session,"RUN_ENDED") if e["operation"]==case)
            prior=next(r for f,r in body.observations if f.native_probe==run["request_id"]+":before")
            assert _correlated_terrain_readback(prior,raw,case,run["target"])==expected
            # A receipt alone and unread object absence cannot satisfy the Book.
            condition=LongGoalCondition("terrain",expected.kind,cell=expected.key[2:])
            scope=(frame.session_id,session.perception.body_epoch,*expected.key[:2])
            assert condition.truth(frame,scope) is True
            if case=="DIG":
                assert condition.truth(replace(frame,terrain_readback=None),scope) is None
            # Foreign after probe, actor or contradictory current block may not produce a fact.
            try:
                foreign = replace(raw,request_id="foreign:after:0")
            except MineflayerAdapterProtocolError:
                pass  # The Native decoder may reject even before projection.
            else:
                assert _correlated_terrain_readback(prior,foreign,case,run["target"]) is None
            bad_actor=replace(raw.snapshot.actor,entity_id=raw.snapshot.actor.entity_id+1)
            assert _correlated_terrain_readback(prior,replace(raw,snapshot=replace(raw.snapshot,actor=bad_actor)),case,run["target"]) is None
            objects=ObservedObjects(*expected.key[:2],(ObservedBlock(*expected.key[2:],"stone"),),())
            assert _correlated_terrain_readback(prior,replace(raw,snapshot=replace(raw.snapshot,observed_objects=objects)),case,run["target"]) is None
            # No later cached readback is projected even if the Native proof stays readable.
            assert all(f.terrain_readback is None for f,r in body.observations if f.sequence>frame.sequence)
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(scenario())


def test_frame_exact_readback_only_and_wait_then_advance():
    session="session"
    scope=(session,0,LEVEL,1)
    cell=EnvironmentCell(LEVEL,1,*CELL,"air")
    condition=LongGoalCondition("terrain","air",cell=CELL)
    book=LongGoalBook()
    book.accept(LongGoalProposal("生活空間の確認",(condition,)),scope)
    states=(State("BodyHealth",20),State("BodyHunger",20))
    unknown=Frame("self",session,1,0,states)
    assert condition.truth(unknown,scope) is None
    book.observe(unknown,scope)
    assert book.view()[0]["index"]==0
    positive=Frame("self",session,2,0,states,native_probe="req:after:0",
                   gather_proofs=("dig:"+"1"*32,),terrain_readback=cell)
    per=Perception("self",session)
    assert per.receive(unknown)
    for bad in (replace(positive,native_probe="req:before"),replace(positive,gather_proofs=()),
                replace(positive,observed_objects=ObservedObjects(LEVEL,1,(ObservedBlock(*CELL,"stone"),),()))):
        with pytest.raises(ValueError,match="terrain readback"):
            per.receive(bad)
    assert per.receive(positive)
    book.observe(positive,scope)
    assert book.view()[0]["state"]=="COMPLETED"
    assert book.view()[0]["index"]==1
    assert condition.truth(positive,(session,0,LEVEL,2)) is None
    target=f"{LEVEL}@1:1:64:0#crafting_table"
    placed=Frame("self",session,3,0,states+(State("PlaceCell",1,target),),native_probe="req2:after:0",
                 terrain_readback=EnvironmentCell(LEVEL,1,1,64,0,"crafting_table"))
    assert per.receive(placed)
    assert LongGoalCondition("fixture","crafting_table").truth(placed,scope) is True
