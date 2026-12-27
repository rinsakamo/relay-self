"""The private optional Skills share one ordinary Runtime/native owner."""

import asyncio
import json
from dataclasses import asdict

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerObservation, MineflayerStreamDecoder
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.minecraft_dev import configured_world
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_mineflayer_process_session import observation_line, started_line
from test_v02_a2 import until
from test_v02_b1_stop import started
from test_v02_b2_live_effects import records
from test_v02_b2_live_move import ScriptedChild

ALIASES = frozenset({"LOOK", "DROP", "USE", "UNUSE"})


class ObservedOpenings(ScriptedChild):
    def __init__(self, journal, config):
        super().__init__(journal)
        row = json.loads(started_line())
        row.update(session_id="native", config={
            key: value for key, value in asdict(config).items() if value not in ("off", False)
        })
        self.scoped = MineflayerStreamDecoder()
        self.started = self.scoped.decode(json.dumps(row))
        assert self.started.config == config

    async def receive(self):
        row = await super().receive()
        if not isinstance(row, MineflayerObservation):
            return row
        line = json.loads(observation_line())
        line.update(session_id=row.session_id, seq=row.seq, kind=row.kind)
        snap = line["snapshot"]
        snap.update(
            actor={"entity_id": 10, "spawn_seq": self.spawn_seq}, health=20, food=20,
            readiness={"hand": True, "nearby": True}, position={"x": 0.5, "y": 64, "z": 0.5},
            inventory=[
                {"name": {9: "leather_helmet", 11: "dirt"}.get(slot, "cobblestone"),
                 "slot": slot, "count": 1 if slot in (9, 11) else 64}
                for slot in range(9, 45)
            ],
            equipment={"slots": [0, 1] + [3] * 35, "proof": None},
            release={"level": "minecraft:overworld", "epoch": 1, "slot": 11, "readback": None},
            look_focus={"level": "minecraft:overworld", "epoch": 1, "yaw": 0},
            observed_objects={"level": "minecraft:overworld", "epoch": 1,
                              "blocks": [{"x": 0, "y": 64, "z": -3, "block": "oak_log"}],
                              "drops": []},
            environment_cells=[{
                "level": "minecraft:overworld", "epoch": 1,
                "x": 1, "y": 64, "z": 0, "kind": "flower",
            }],
        )
        if row.request_id is not None:
            line["request_id"] = row.request_id
        return self.scoped.decode(json.dumps(line))


class AlwaysDefer(MockBackend):
    def __init__(self):
        self.views = []

    async def select(self, prompt, identifiers):
        view = json.loads(prompt)
        self.views.append(view)
        return next(label for label in identifiers if view["options"][label] == "DEFER")


def test_coeligible_look_drop_and_use_keep_normal_select_and_shared_owner(tmp_path, monkeypatch):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "私は見守る。", []))
    startup = configured_world({
        "world": "minecraft_dev", "minecraft_dev": {
            "isolated_dev": True, "port": 25579, "username": "RelayTrial",
            "operations": sorted(ALIASES), "chat": "off",
        }, "llama_cpp": {"profile": "known", "budget": {}},
    }, "llama_cpp")

    async def run():
        config = startup.native(look=True, equipment=True, release=True)
        child = ObservedOpenings(journal, config)

        async def launch(*args, **kwargs):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(config, journal=journal, operations=startup.operations)
        backend = AlwaysDefer()
        stop, worker, session = await started(root, backend, body)
        try:
            await until(lambda: backend.views)
            cap = session.execution.capability
            assert {c.skill.operation for c in cap.candidates(goal_limit=None)} == {"LOOK", "DROP", "USE"}
            assert [
                option["skill"]["skill_id"] for option in backend.views[0]["options"].values()
                if option != "DEFER"
            ] == ["DROP", "EQUIP"]
            passive = {"reproduction:INCREASE:self", "destruction:REMOVE:self"}
            assert passive <= {key for key, goal in cap.goals.items() if goal.advisory}
            assert passive.isdisjoint(goal["goal_id"] for goal in backend.views[0]["goals"])
            assert body.serialized_operations == ALIASES
            assert not child.sent and not child.probes and not records(journal) and journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(run())
