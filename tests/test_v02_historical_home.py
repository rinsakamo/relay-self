"""A persisted historical sleep site is not a current HOME route after restart."""
import asyncio
import json
import math
from contextlib import asynccontextmanager
from dataclasses import replace

from adapters.mineflayer import v02_sleep
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerObservation
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02 import control
from relay_v02.decision import HOME_GOAL
from relay_v02.memory import attributed_scope
from relay_v02.observations import EnvironmentCell
from relay_v02.route_construction import ShelterGeometry
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c_sleep import BED, SETTINGS, SelectSleep, SleepChild
from test_v02_choice_restoration import ignoring_defer_for_qualification


class ScopedSleep(SleepChild):
    async def receive(self):
        row = await super().receive()
        if isinstance(row, MineflayerObservation):
            pos = row.snapshot.position
            anchor = [math.floor(n) for n in (pos.x,pos.y,pos.z)]
            geometry = ShelterGeometry.decode({
                "level":"minecraft:overworld", "epoch":1, "anchor":anchor,
                "floor":True,"headroom":True,"cover":True,"connected":[anchor],
                "boundary":[], "fixtures":[],
            })
            return replace(
                row, shelter_geometry=geometry, snapshot=replace(row.snapshot, environment_cells= (
                    EnvironmentCell("minecraft:overworld", 1, 1, 64, 0, "air"),
                )),
            )
        return row


def test_actual_sleep_records_historical_bed_but_cannot_restore_home(tmp_path, monkeypatch):
    async def run():
        root = tmp_path / "self"
        owner = create(root, "慎重", [])
        journal = EffectJournal.create(root / "world.sqlite3", owner)
        child = ScopedSleep(journal, "natural")

        async def launch(*_args, **_kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        monkeypatch.setattr(v02_sleep, "_ENTER_TIMEOUT", 0.18)
        monkeypatch.setattr(v02_sleep, "_REST_TIMEOUT", 0.14)
        monkeypatch.setattr(v02_sleep, "_WAKE_TIMEOUT", 0.14)
        monkeypatch.setattr(v02_sleep, "_SAMPLE_DELAY", 0.025)
        body = LiveBody(SETTINGS, journal=journal, operations=frozenset({"SLEEP"}))
        stop, worker, first = await started(root, SelectSleep(), body)
        try:
            await until(lambda: bool(events(first, "RUN_ENDED")))
            ended, = events(first, "RUN_ENDED")
            assert (ended["outcome"], ended["reason"]) == ("SUCCESS", "OBSERVED_SLEEP")
            cap = first.execution.capability
            scope = attributed_scope(first.perception, cap.motive_scope())
            assert scope
            await until(lambda: len(first.memory.retrieve(scope, "shelter")) == 1)
            assert not first.memory.historical_beds(scope)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
        assert journal.ready()
        child = ScopedSleep(journal, "natural")
        resumed_config = replace(SETTINGS, move="observed_steps")
        child.started.config = resumed_config
        body = LiveBody(resumed_config, journal=journal, operations=frozenset({"SLEEP", "MOVE"}))
        model = SelectSleep(defer=True)
        stop, worker, second = await started(root, model, body)
        try:
            await until(lambda: second.perception.sequence >= 3)
            cap = second.execution.capability
            new_scope = attributed_scope(second.perception, cap.motive_scope())
            assert new_scope and new_scope.session_id != scope.session_id
            hint, = second.memory.historical_beds(new_scope)
            assert hint.cell == BED
            assert hint.geometry["cover"] is True
            assert hint.geometry["completion"] == "UNVERIFIED"
            assert hint.view()["scope_relationship"] == "PAST_SESSION_CURRENT_WORLD_BODY_UNKNOWN"
            assert not second.memory.historical_beds(replace(new_scope, self_id="foreign"))
            assert not second.memory.historical_beds(replace(new_scope, level="minecraft:nether"))
            assert not second.memory.retrieve(new_scope, "shelter")
            handler = None

            @asynccontextmanager
            async def endpoint(_path, dispatch):
                nonlocal handler
                handler = dispatch
                yield

            # This executor cannot create Unix sockets. Test the exact normal
            # Runtime request handler, not a separately constructed view.
            monkeypatch.setattr(control, "endpoint", endpoint)
            async with control.runtime_window(second, stop):
                response = await handler({"op": "inspect", "target": "home_history"})
                assert response["status"] == "OK" and response["data"] == [hint.view()]
                assert (await handler({"op":"inspect","target":"home_history","ref":"other"}))["status"] == "REJECTED"
            await until(lambda: bool(model.offered))
            candidate = next(c for c in cap.candidates(goal_limit=None) if c.skill.operation == "SLEEP")
            assert candidate.historical_bed_match
            # A subsequent ordinary SELECT compile may include the current
            # hint; no new L1 request is forced merely by the annotation.
            with ignoring_defer_for_qualification(second.execution.cognition.context):
                compiled, _, _ = second.execution.cognition.context.compile(4096)
            visible = next(v for v in json.loads(compiled)["options"].values()
                           if v != "DEFER" and v["skill"]["skill_id"]=="SLEEP")
            assert visible["remembered_bed"]["relationship"] == "MATCHES_CURRENT_OBSERVED_BED_CELL_WORLD_IDENTITY_UNKNOWN"
            assert not cap.matches_historical_bed("bed:9:64:9")
            assert "MOVE" in cap.operations
            assert HOME_GOAL not in cap.goals
            assert child.sent == []
            assert not any(c.goal_id == HOME_GOAL for c in cap.candidates(goal_limit=None))
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())
