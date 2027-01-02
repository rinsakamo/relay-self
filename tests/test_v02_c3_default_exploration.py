"""C3 entry-point regressions: historical thought, ordinary exploration and diagnostics."""

import asyncio
import json
from dataclasses import replace
from threading import Event

import pytest

from relay_v02.area_exploration import AREA_GOAL
from relay_v02.cli import config
from relay_v02.control import inspect
from relay_v02.plugins import MockWorldBody
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c2_question import QuestionBackend
from test_v02_c_walk_runtime import Trace
from test_v02_open_frontier_context import KnownCarpet


class HistoricalCarpet(KnownCarpet):
    kinds = ("bee",)

    async def observe(self):
        return replace(await super().observe(), observed_entity_kinds=self.kinds)


class HistoricalThenExplore(QuestionBackend):
    def __init__(self):
        super().__init__()
        self.paused = Event()

    def _http(self, path, payload=None):
        if path == "/v1/chat/completions":
            ctx = json.loads(payload["messages"][1]["content"])
            if ctx["profile"] == "THINK_QUESTION" and not self.release.is_set():
                self.paused.set()
                assert self.release.wait(3)
        result = super()._http(path, payload)
        if path == "/v1/chat/completions" and "grammar" in payload and self.release.is_set():
            choice = next((k for k, row in ctx["options"].items()
                           if isinstance(row, dict) and row["goal_id"] == AREA_GOAL
                           and row["skill"]["operation"] == "MOVE"), None)
            result["choices"][0]["message"]["content"] = choice or next(
                k for k, row in ctx["options"].items() if row == "DEFER")
        return result


@pytest.mark.parametrize("enabled", [None, False])
def test_historical_question_terminal_only_default_frontier_can_explore(tmp_path, enabled):
    async def scenario():
        root = tmp_path / "self"
        create(root, "知らない場所を観測する", [])
        model, body = HistoricalThenExplore(), HistoricalCarpet()
        kwargs = {} if enabled is None else {"explore_regions": enabled}
        stop, worker, session = await started(root, model, body, **kwargs)
        cap = session.execution.capability
        try:
            await until(model.paused.is_set)
            body.kinds = ()
            await asyncio.wait_for(session.perception.wait_through(body.publish()), 3)
            model.release.set()
            await until(lambda: any(row["reason"] == "QUESTION_HISTORICAL"
                                    for row in events(session, "RUN_ENDED")))
            assert cap.frontier is (enabled is None)
            assert (AREA_GOAL in cap.goals) is (enabled is None)
            # No invented action from repeated unqualified observations.
            for _ in range(300):
                seq = body.publish()
            await asyncio.wait_for(session.perception.wait_through(seq), 10)
            assert not body.operations
            assert session.execution.recognition_diagnostics()["wake_counts"].get("TERMINAL", 0)
            await until(lambda: not session.execution.pending.is_set()
                        and not session.execution.recognition.locked())
            screen = inspect(session, "runtime", {})["recognition"]
            assert screen["screens"]["observation"]["reason"] == "NO_CONTEXT_OPTIONS"
            assert not screen["active_runs"]
            # Actual independent new direction, not a clock-based wake.
            await asyncio.wait_for(session.perception.wait_through(body.offer_directions(("forward",))), 3)
            if enabled is None:
                await until(lambda: any(r["operation"] == "MOVE"
                                        for r in events(session, "RUN_ENDED")))
                assert len(body.operations) == 1
                assert any(r["reason"] == "DESTINATION_ARRIVED" or r["reason"] == "OBSERVED_ARRIVAL"
                           for r in events(session, "RUN_ENDED"))
            else:
                assert not any(o == "MOVE" for o, _ in body.operations)
            for _ in range(300):
                seq = body.publish()
            await asyncio.wait_for(session.perception.wait_through(seq), 10)
            assert len(body.operations) == (1 if enabled is None else 0)
        finally:
            model.release.set()
            stop.set()
            await asyncio.wait_for(worker, 4)
    asyncio.run(scenario())


@pytest.mark.parametrize("idle", [None, 5])
def test_nonsupported_world_never_auto_enables_frontier(tmp_path, idle):
    async def scenario():
        root = tmp_path / "self"
        create(root, "会話する", [])
        stop, worker, session = await started(root, Trace(), MockWorldBody(), idle_explore_seconds=idle)
        try:
            assert not session.execution.capability.frontier
            assert AREA_GOAL not in session.execution.capability.goals
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


@pytest.mark.parametrize("setting", ["", "explore_regions=true\n", "explore_regions=false\n"])
def test_cli_explicit_setting_distinguished_from_default(tmp_path, setting):
    path = tmp_path / "relay.toml"
    path.write_text('directory="self"\nworld="mock"\n'+setting)
    options = {}
    config(path, False, launch_options=options)
    assert options.get("explore_regions") is (None if not setting else "true" in setting)


@pytest.mark.parametrize("setting", ['"yes"', '1', '[]'])
def test_cli_rejects_nonboolean_exploration(tmp_path, setting):
    path = tmp_path / "relay.toml"
    path.write_text('directory="self"\nworld="mock"\nexplore_regions='+setting+'\n')
    with pytest.raises(ValueError, match="explore_regions"):
        config(path, False)
