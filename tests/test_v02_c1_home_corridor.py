"""Normal armed CLI and one MOVE owner, only external CPU fixtures."""

import asyncio
import json
import math
from contextlib import asynccontextmanager
from dataclasses import replace
from itertools import count
from unittest.mock import AsyncMock

import pytest

from adapters.mineflayer import v02_move
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_home_corridor import NativeCorridorBinding
from relay_v02 import cli
from relay_v02.llama_profile import llama_profile_preparation
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_compact_select import Recording, observed
from test_v02_b1_stop import events
from test_v02_b2_adjacent import CONFIGURED, incoming
from test_v02_b2_adjacent_cli import adjacent
from test_v02_b2_live_move import ScriptedChild
from test_v02_b2_move import rows

MODE = "home_corridor"
LIFE = "paper_home_return_v1"
LEVEL = "minecraft:overworld"
CONFIG = replace(CONFIGURED, move=MODE, life_view=LIFE)
SCOPE = NativeCorridorBinding("isolated-world", LEVEL, 13000, 100)


class Child(ScriptedChild):
    """Exercise the real Python decoder with explicit external wire fixtures."""

    def __init__(self, journal, trial):
        self.leg = None
        self.z = 0.5
        self.registered = False
        self._level = LEVEL
        self.trial = trial
        super().__init__(journal)
        self.started.config = CONFIG
        self.tick = 12600
        self.offer("enter")

    def offer(self, leg):
        self.leg = leg
        self.source = self.seq + 1
        self.issued = False
        self.emit("time")

    def emit(self, kind, key=None):
        self.seq += 1
        foot = None
        if self.leg is not None:
            foot = dict(source_seq=self.source, dx=0, dz=-1 if self.leg == "leave" else 1,
                        issued=self.issued, leg=self.leg)
        data = incoming(self.seq, site=foot, kind=kind, z=self.z)
        tick = self.tick + 100
        data["snapshot"]["time"].update(time_of_day=tick, is_day=tick < 13000)
        if key is not None:
            data["request_id"] = key
        on_pad = math.floor(self.z) == 1
        data["life_view"] = dict(
            bed_reachable=None,
            home_access=dict(level=self._level, pad=[0, 64, 1], present=on_pad,
                             forward_clear=False) if self.registered else None,
        )
        self.inbox.put_nowait(parse_mineflayer_line(json.dumps(data), move=MODE, life_view=LIFE))

    async def send_observe(self, key):
        self.probes.append(key)
        if ":after:" in key:
            self.tick += 20
            self.z = {"enter": 1.14, "leave": 0.48, "return": 1.12}[self.leg]
            if self.trial == "short-depart" and self.leg == "leave":
                self.z = 1.05
            if self.trial == "missing-return-witness" and self.leg == "return":
                self.registered = False
        self.emit("probe", key)

    async def send_set_control(self, key, **fields):
        active = [row for row in rows(self.journal.path) if row[1] == "PREPARED_UNRESOLVED"]
        assert len(active) == 1 and key == active[0][0] + ":start"
        assert json.loads(active[0][2])["footing"]["leg"] == self.leg
        direction, goal = ("back", 0.5) if self.leg == "leave" else ("forward", 1.5)
        assert fields == dict(
            control=direction, state=True, pulse_ms=200, witness=self.probes[-1],
            remaining=pytest.approx(abs(goal - self.z)), step_seq=self.source,
        )
        self.sent.append((direction, key))
        self.issued = True
        self.ack(key, "set_control")


def setup_config(path):
    adjacent(path)
    path.write_text(path.read_text().replace(
        'move="adjacent_once"', 'move="home_corridor"\nlife_view="paper_home_return_v1"'
    ))


def test_c1_wire_never_accepts_a_leg_without_negotiation():
    data = incoming(2, site=dict(source_seq=2, dx=0, dz=1, issued=False, leg="enter"))
    with pytest.raises(MineflayerAdapterProtocolError):
        parse_mineflayer_line(json.dumps(data), move="adjacent_once")
    data["life_view"] = dict(bed_reachable=None, home_access=None)
    data["snapshot"]["footing"]["leg"] = "invented"
    with pytest.raises(MineflayerAdapterProtocolError, match="leg"):
        parse_mineflayer_line(json.dumps(data), move=MODE, life_view=LIFE)


@pytest.mark.parametrize("scenario", ["round-trip", "no-mark", "wrong-level", "short-depart", "missing-return-witness"])
def test_normal_cli_c1_sequences_real_wal_and_independent_shelter_facts(
    tmp_path, monkeypatch, scenario,
):
    path = tmp_path / "relay.toml"
    setup_config(path)
    with pytest.raises(ValueError, match="read-only"):
        cli.config(path, False)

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
        path, False, return_binding=SCOPE,
    )
    individual = create(root, "fixture", [])
    world.provision(root, individual)
    journal = world.body(root).journal
    child = Child(journal, scenario)
    attached = []

    async def bridge(config, **kwargs):
        assert config == CONFIG
        attached.append(config)
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", bridge)
    times = count(10**9, 220_000_000)
    monkeypatch.setattr(v02_move, "monotonic_ns", times.__next__)
    manage = None
    checks, tasks = [], []

    @asynccontextmanager
    async def endpoint(_, handler):
        nonlocal manage
        manage = handler
        yield

    def active(session):
        async def finish():
            try:
                await until(lambda: len(events(session, "RUN_ENDED")) >= 1)
                child.registered = scenario != "no-mark"
                child.offer("leave")
                if not child.registered:
                    await session.perception.wait_through(child.seq)
                    assert session.perception.get("AtShelter").state.value is None
                else:
                    await until(lambda: len(events(session, "RUN_ENDED")) >= 2)
                    child._level = "minecraft:the_end" if scenario == "wrong-level" else LEVEL
                    child.offer("return")
                    if scenario in ("wrong-level", "short-depart"):
                        await session.perception.wait_through(child.seq)
                        assert session.perception.get("ReturnMargin").state.value is None
                    else:
                        await until(lambda: len(events(session, "RUN_ENDED")) >= 3)
                        present = 1 if scenario == "round-trip" else None
                        assert session.perception.get("AtShelter").state.value == present
                        child.offer("return")  # A new-looking fourth grant must not rearm.
                        await session.perception.wait_through(child.source)
                checks.append(events(session, "RUN_ENDED"))
            finally:
                await manage({"op": "shutdown"})

        tasks.append(asyncio.create_task(finish()))

    monkeypatch.setattr(cli, "endpoint", endpoint)
    monkeypatch.setattr(cli, "runtime_window", None)
    monkeypatch.setattr(cli, "active", active)

    async def run():
        args = (root, interval, world, backup)
        opts = dict(backend=backend, budget_targets=budget, profile_preparation=profile)
        with pytest.raises(ValueError, match="not armed"):
            await cli.launch(*args, **opts)
        assert not attached and not child.sent
        await asyncio.wait_for(cli.launch(*args, arm_isolated_dev=True, **opts), 5)
        assert len(tasks) == 1
        await tasks[0]

    asyncio.run(run())
    assert attached == [CONFIG] and len(child.readers) == 1
    expected = 1 if scenario == "no-mark" else 2 if scenario in ("wrong-level", "short-depart") else 3
    assert len(backend.inputs) == expected
    [ended] = checks
    assert [row["goal_id"] for row in ended] == [
        "exploration:INSPECT:self", "exploration:INSPECT:self", "route:RETURN:self"
    ][:expected]
    reasons = ["OBSERVED_ARRIVAL"] * expected
    if scenario == "short-depart":
        reasons[-1] = "OBSERVED_PROGRESS"
    if scenario == "missing-return-witness":
        reasons[-1] = "TARGET_LOST"
    assert [row["reason"] for row in ended] == reasons
    assert len({row["native_evidence"]["native_session"] for row in ended}) == 1
    wire = ["forward", "stop", "back", "stop", "forward", "stop"]
    assert [row[0] for row in child.sent] == wire[:2 * expected]
    assert len(rows(journal.path)) == expected and journal.ready()
    assert child.process_returncode == 0
