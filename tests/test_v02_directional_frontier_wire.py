import asyncio
import json
from dataclasses import replace
from itertools import count

import pytest

from adapters.mineflayer import v02_move
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    OBSERVED_STEPS,
    MineflayerAdapterProtocolError,
    MineflayerEntityFact,
    MineflayerObservation,
    bind_witness,
    encode_set_control,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.storage import create
from relay_v02.walk import FrontierDirection
from test_v02_b1_stop import started
from test_v02_b2_adjacent import incoming
from test_v02_b2_move import rows
from test_v02_c_move_destination_runtime import CONFIG_WITH_LOOK, journal_runs
from test_v02_frontier_move_wire import RoutedFrontierChild, WaitBackend


class SideChild(RoutedFrontierChild):
    def __init__(self, journal):
        super().__init__(journal, 0, 15.5, 0)
        self.target = "frontier:2:left:16"

    def offer(self, seq, *, destination=None):
        site = super().offer(seq, destination=destination)
        site["walk"]["frontiers"] = [{"control":"left","dx":1,"dz":0}]
        return site

    async def send_set_control(self, key, **fields):
        prefix, _, ending = key.rpartition(":")
        assert ending == "start" and prefix not in self.pulses
        assert len(rows(self.journal.path)) == 1
        request, state, stored = rows(self.journal.path)[0]
        assert (request,state) == (prefix,"PREPARED_UNRESOLVED")
        assert json.loads(stored)["footing"] == self.site
        assert fields == dict(control="left", state=True, pulse_ms=200, witness=self.probes[-1],
                              step_seq=self.site["source_seq"], remaining=pytest.approx(1), destination=self.target)
        self.source = self.site["source_seq"]
        self.site = None
        self.pulses.append(prefix)
        self.sent.append("start")
        self.ack(key, "set_control")

    async def send_observe(self, key, *, settled_step=None, destination=None):
        if ":watch:" in key:
            self.watch.append(key)
            self.tick += 20
            self.lateral += 15.5
            self.drive_end = "ARRIVED"
            self.terminal_status = dict(target=self.target, status="ARRIVED")
            self.emit("probe", key)
        else:
            await super().send_observe(key, settled_step=settled_step, destination=destination)


def test_side_route_uses_selected_control_and_observed_heading(tmp_path, monkeypatch):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "Explore", []))
    child = SideChild(journal)
    async def launch(*args, **kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)

    async def scenario():
        body = LiveBody(CONFIG_WITH_LOOK, journal=journal, operations=frozenset({"LOOK","MOVE"}))
        stop, worker, session = await started(root, WaitBackend(), body)
        try:
            assert session.perception.body_frame.walk.frontiers == (FrontierDirection("left", (1,0)),)
            for bad in ("frontier:1:left:16", "frontier:2:right:16", "frontier:2:16"):
                result = await body.operate("MOVE", bad, session.execution._ref())
                assert result.reason == "STALE_TARGET" and not child.sent
            # A retained native primary may withdraw then reissue its alternate set.
            original = child.site["walk"]["frontiers"]
            child.site["walk"]["frontiers"] = []
            child.emit("move")
            await session.perception.wait_through(child.seq)
            assert session.perception.body_frame.walk.frontiers == ()
            assert session.perception.body_frame.walk.frontiers_checked
            denied = await body.operate("MOVE", "frontier:2:16", session.execution._ref())
            assert denied.reason == "STALE_TARGET" and not child.sent
            child.site["walk"]["frontiers"] = original
            child.emit("move")
            await session.perception.wait_through(child.seq)
            assert session.perception.body_frame.walk.frontiers == (FrontierDirection("left", (1,0)),)
            ref = session.execution._ref()
            result = await body.operate("MOVE", child.target, ref)
            assert result.reason == "DESTINATION_ARRIVED"
            assert result.forward == pytest.approx(15.5)
            assert child.sent == ["start","stop"]
            assert journal_runs(journal.path, child) == {ref.run_id}
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


@pytest.mark.parametrize("frontiers,issued", [
    ([dict(control="left",dx=0,dz=1)],False),  # vector differs from declared control
    ([dict(control="left",dx=1,dz=0)]*2,False),
    ([dict(control="left",dx=1,dz=0)],True),
    ([],True),
    ([dict(control="left",dx=True,dz=0)],False),
    ([dict(control="left",dx=1,dz=0,source_seq=2)],False),
])
def test_malformed_independent_frontiers_fail_at_native_codec(frontiers,issued):
    site = dict(source_seq=2,dx=0,dz=1,issued=issued,
                walk=dict(control="forward",observed=None,frontiers=frontiers))
    with pytest.raises(MineflayerAdapterProtocolError):
        parse_mineflayer_line(json.dumps(incoming(2,site=site)),move=OBSERVED_STEPS,look=True)


def test_explicit_direction_token_must_match_command_control():
    command = encode_set_control("run:start",control="forward",state=True,pulse_ms=200)
    with pytest.raises(MineflayerAdapterProtocolError):
        bind_witness(command,witness="run:before",remaining=1,step_seq=2,
                     move=OBSERVED_STEPS,destination="frontier:2:left:16")


@pytest.mark.parametrize("stale_after_preflight", [False, True])
def test_independent_retreat_checks_self_intent_before_start_without_primary_veto(tmp_path,monkeypatch,stale_after_preflight):
    root=tmp_path/"self"
    journal=EffectJournal.create(root/"world.sqlite3",create(root,"Retreat.",[]))
    child=SideChild(journal)
    receive=child.receive
    traced=[]
    monkeypatch.setattr(v02_move.trace,"emit",lambda event, **detail: traced.append((event,detail)))

    async def live_hazard():
        item=await receive()
        if not isinstance(item,MineflayerObservation):
            return item
        snap=item.snapshot
        # The actual threat is behind left (-X) and inward of the primary
        # lane (+Z). Only the independent left (+X) grant moves away.
        if snap.position.x > 2:
            return item
        hazard=MineflayerEntityFact(99,"skeleton","hostile",5**.5,
             replace(snap.position,x=snap.position.x-2,z=snap.position.z+1),born_seq=1)
        return replace(item,snapshot=replace(
            snap,nearby_entities=(hazard,),
            nearby_entities_coverage=replace(snap.nearby_entities_coverage,candidate_count=1),
        ))

    child.receive=live_hazard
    async def launch(*args,**kwargs):
        return child
    monkeypatch.setattr(MineflayerProcessSession,"launch",launch)
    monkeypatch.setattr(v02_move,"monotonic_ns",count(1_000_000_000,220_000_000).__next__)

    async def scenario():
        body=LiveBody(CONFIG_WITH_LOOK,journal=journal,operations=frozenset({"LOOK","MOVE"}))
        stop,worker,session=await started(root,WaitBackend(),body)
        try:
            assert session.perception.get("Threat").state.value==1
            assert not session.perception.body_frame.walk.retreat_clearance
            assert session.perception.body_frame.walk.frontiers==(FrontierDirection("left",(1.,0.)),)
            checks=[]
            def current():
                checks.append(body.channel.latest.seq)
                return not stale_after_preflight or len(checks)==1
            result=await body.operate_retreat(child.target,session.execution._ref(),current)
            assert len(checks)>=2
            if stale_after_preflight:
                assert result.reason=="STALE_TARGET"
                assert child.sent==[] and rows(journal.path)==[] and journal.ready()
                assert any(event=="world.move_denial" and d["phase"]=="BEFORE_START"
                           and d["reason"]=="RETREAT_INTENT_CHANGED" for event,d in traced)
            else:
                assert result.reason=="DESTINATION_ARRIVED"
                assert child.sent==["start","stop"] and journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(scenario())


def test_retreat_rejects_old_grant_then_admits_only_new_directional_witness(tmp_path, monkeypatch):
    """A renewed positive route cannot silently spend the old signed grant."""
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "Retreat.", []))

    class RenewedSideChild(SideChild):
        renewed = False

        async def send_observe(self, key, *, settled_step=None, destination=None):
            if not self.renewed and key.endswith(":before"):
                self.renewed = True
                source = self.seq + 1
                self.site = self.offer(source)
                self.target = f"frontier:{source}:left:16"
            await super().send_observe(key, settled_step=settled_step, destination=destination)

    child = RenewedSideChild(journal)

    async def launch(*args, **kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)

    async def scenario():
        body = LiveBody(CONFIG_WITH_LOOK, journal=journal, operations=frozenset({"LOOK", "MOVE"}))
        stop, worker, session = await started(root, WaitBackend(), body)
        try:
            # The supplied Self callback stays current; Body must nonetheless
            # reject old authority even though the fresh direction agrees.
            original = child.target
            rejected = await body.operate_retreat(original, session.execution._ref(), lambda: True)
            assert rejected.reason == "STALE_TARGET"
            assert child.target != original and child.sent == [] and rows(journal.path) == [] and journal.ready()
            assert not body.physical_authority_held
            # A subsequent real read exposes the new positive source to Self.
            child.emit("move")
            await session.perception.wait_through(child.seq)
            assert session.perception.body_frame.walk.frontiers == (FrontierDirection("left", (1, 0)),)
            assert (await body.operate_retreat(original, session.execution._ref(), lambda: True)).reason == "STALE_TARGET"
            admitted = await body.operate_retreat(child.target, session.execution._ref(), lambda: True)
            assert admitted.reason == "DESTINATION_ARRIVED"
            assert child.sent == ["start", "stop"] and len(rows(journal.path)) == 1 and journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())
