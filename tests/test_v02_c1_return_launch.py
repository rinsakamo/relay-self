"""The real DEV entry with deterministic CPU-only model/native communication fixtures."""

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from adapters.mineflayer import v02_move
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import parse_mineflayer_line
from adapters.mineflayer.v02_return_evidence import NativeReturnBinding
from relay_v02 import cli
from relay_v02.llama_profile import llama_profile_preparation
from relay_v02.storage import restore
from test_v02_a2 import until
from test_v02_b1_compact_select import Recording, observed
from test_v02_b1_stop import events
from test_v02_b2_adjacent import CONFIGURED, incoming
from test_v02_b2_adjacent_cli import adjacent
from test_v02_b2_live_move import ScriptedChild
from test_v02_b2_move import rows
from test_v02_c1_adjacent_return_source import LEVEL, PAD, WORLD, settled_step

CONFIG = replace(CONFIGURED, move="off", life_view="paper_home_return_v1")


class ReturnChild(ScriptedChild):
    """Already-correlated CPU input, never an assertion of a real visited pad."""

    def __init__(self, journal, current_access):
        self.z = 0.5
        self.current_access = current_access
        super().__init__(journal)
        self.started.config = CONFIG
        self.started.session_id = "live-native"
        self.tick = 600
        self.emit("time")

    def emit(self, kind, request_id=None):
        self.seq += 1
        data = incoming(self.seq, kind=kind, z=self.z)
        data.update(session_id="live-native")
        del data["snapshot"]["footing"]
        data["snapshot"]["time"].update(time_of_day=100 + self.tick, is_day=True)
        if request_id:
            data["request_id"] = request_id
        on_pad = self.z >= 1
        access = dict(level=LEVEL, pad=list(PAD), present=on_pad, forward_clear=not on_pad)
        data["life_view"] = dict(
            bed_reachable=None, home_access=access if self.current_access and kind != "spawn" else None,
        )
        self.inbox.put_nowait(parse_mineflayer_line(json.dumps(data), life_view=CONFIG.life_view))

    def ack(self, key, kind):
        # Use the real parser for the separate return attachment, too.
        self.seq += 1
        self.inbox.put_nowait(parse_mineflayer_line(json.dumps(dict(
            type="effect_result", session_id="live-native", seq=self.seq, action_id=key,
            effect=kind, result="applied", error=None,
        ))))

    async def send_observe(self, key):
        self.probes.append(key)
        if ":after:" in key:
            self.tick += 20
            self.z = 1.142
        self.emit("probe", key)

    async def send_set_control(self, key, **fields):
        pending = [row for row in rows(self.journal.path) if row[1] == "PREPARED_UNRESOLVED"]
        assert len(pending) == 1 and key == pending[0][0] + ":start"
        expected = dict(control="forward", state=True, pulse_ms=200,
                        witness=self.probes[-1], remaining=1.0)
        assert fields == expected
        self.sent.append(("start", key))
        self.ack(key, "set_control")


def config_file(path):
    adjacent(path)
    path.write_text(path.read_text().replace('move="adjacent_once"', 'life_view="paper_home_return_v1"'))


def test_return_requires_owner_binding_and_cannot_widen_the_candidate(tmp_path, monkeypatch):
    path = tmp_path / "relay.toml"
    config_file(path)
    with pytest.raises(ValueError, match="read-only"):
        cli.config(path, False)
    journal, runtime = settled_step(tmp_path / "self", monkeypatch)
    [(request, _, _)] = rows(journal.path)
    binding = NativeReturnBinding(journal.path, runtime, "native", request, WORLD, LEVEL, 1100, 100)
    for find, swap in [
        ('operations=["MOVE"]', 'operations=["MOVE","ATTACK"]'),
        ('chat="off"', 'chat="reply_public"'),
        ('life_view="paper_home_return_v1"', 'move="adjacent_once"'),
        ('backend = "llama_cpp"', 'backend = "mock"'),
    ]:
        config_file(path)
        text = path.read_text()
        if find not in text:
            find, swap = find.replace(" = ", "="), swap.replace(" = ", "=")
        assert find in text
        path.write_text(text.replace(find, swap))
        with pytest.raises(ValueError):
            cli.config(path, False, return_binding=binding)
    config_file(path)
    root, _, _, _, world, *_ = cli.config(path, False, return_binding=replace(binding, native_session="unknown"))
    with pytest.raises(ValueError, match="settled"):
        world.body(root)


@pytest.mark.parametrize("current_access", [True, False])
def test_armed_cli_checks_live_access_before_issuing_and_distinguishes_actual_arrival(
    tmp_path, monkeypatch, current_access,
):
    path = tmp_path / "relay.toml"
    config_file(path)
    journal, runtime = settled_step(tmp_path / "self", monkeypatch)
    [(request, _, _)] = rows(journal.path)
    binding = NativeReturnBinding(journal.path, runtime, "native", request, WORLD, LEVEL, 1100, 100)
    captured = []
    child = ReturnChild(journal, current_access)

    async def bridge(config, **kwargs):
        assert config == CONFIG
        captured.append(config)
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", bridge)
    times = iter(range(1_000_000_000, 100_000_000_000, 220_000_000))
    monkeypatch.setattr(v02_move, "monotonic_ns", times.__next__)

    class Backend(Recording):
        def __init__(self, *args):
            super().__init__()

    monkeypatch.setattr(cli, "LlamaBackend", Backend)
    monkeypatch.setattr(
        cli, "llama_profile_preparation",
        lambda *a, **kw: replace(llama_profile_preparation(*a, **kw),
                                 measure=AsyncMock(return_value=observed())),
    )
    root, _, _, interval, world, backup, backend, budget, profile = cli.config(
        path, False, return_binding=binding,
    )
    manage = None
    outcome = []
    diagnostics = []

    @asynccontextmanager
    async def endpoint(_, handler):
        nonlocal manage
        manage = handler
        yield

    def active(session):
        async def finish():
            try:
                if current_access:
                    await until(lambda: events(session, "RUN_ENDED"))
                else:
                    await session.perception.wait_through(2)
                    assert session.perception.get("ReturnMargin").state.value is None
                outcome.append((events(session, "RUN_ENDED"), session.perception.get("AtShelter")))
            finally:
                diagnostics.append(
                    (session.execution.capability.current(), list(session.execution.capability.goals),
                     session.execution.cognition.latest, backend.inputs, child.probes)
                )
                assert (await manage({"op": "shutdown"}))["status"] == "ACCEPTED"

        asyncio.create_task(finish())

    monkeypatch.setattr(cli, "endpoint", endpoint)
    monkeypatch.setattr(cli, "runtime_window", None)
    monkeypatch.setattr(cli, "active", active)

    async def scenario():
        args = (root, interval, world, backup)
        options = dict(backend=backend, budget_targets=budget, profile_preparation=profile)
        with pytest.raises(ValueError, match="not armed"):
            await cli.launch(*args, **options)
        assert captured == [] and child.sent == []
        await asyncio.wait_for(cli.launch(*args, arm_isolated_dev=True, **options), 4)

    asyncio.run(scenario())
    assert captured == [CONFIG] and len(child.readers) == 1
    assert outcome, diagnostics
    [(events_, at_shelter)] = outcome
    if not current_access:
        assert events_ == [] and child.sent == [] and backend.inputs == []
        assert at_shelter.state.value is None
        assert [row[0] for row in rows(journal.path)] == [request]
        return
    [event] = events_
    assert (event["goal_id"], event["target"], event["reason"]) == (
        "route:RETURN:self", "shelter", "OBSERVED_ARRIVAL",
    )
    assert event["native_evidence"]["native_session"] == "live-native"
    assert at_shelter.state.value == 1 and at_shelter.frame.sequence == event["native_evidence"]["after"]
    assert [item[0] for item in child.sent] == ["start", "stop"]
    assert len(rows(journal.path)) == 2 and journal.ready()
    assert any(row["payload"].get("reason") == "OBSERVED_ARRIVAL"
               for row in restore(root).continuity.recent())
