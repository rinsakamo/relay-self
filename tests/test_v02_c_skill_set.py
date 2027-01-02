"""All C operation families through one Runtime and owner; synthetic game/model only."""

import asyncio
import json
from dataclasses import asdict
from itertools import count

from adapters.mineflayer import v02_move
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerStreamDecoder, parse_mineflayer_line
from relay_v02.minecraft_dev import configured_world
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_mineflayer_process_session import started_line
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_adjacent import OPEN, incoming
from test_v02_b2_live_effects import records
from test_v02_b2_live_move import ScriptedChild
from test_v02_b2_move import rows

LEVEL = "minecraft:overworld"
TRUNK = (1, 65, 3)  # beside the movement lane
BED = (0, 64, 3)
SITE = dict(level=LEVEL, epoch=1, x=1, y=64, z=1)
OPERATIONS = ("MOVE", "DIG", "ACQUIRE", "CRAFT", "PLACE", "SLEEP")
SKILLS = ("MOVE", "DIG", "PICKUP", "CRAFT", "PLACE", "SLEEP")


def settings():
    return configured_world({
        "world": "minecraft_dev",
        "minecraft_dev": dict(
            isolated_dev=True, port=25579, username="CComposite", chat="off",
            life_view="v1", move="observed_steps", operations=list(OPERATIONS),
        ),
        "llama_cpp": {"profile": "known", "budget": {}},
    }, "llama_cpp")


class CompositeChild(ScriptedChild):
    def __init__(self, journal, config):
        self.site = None
        self.z = 0.5
        self.next_step = None
        self.walk, self.before, self.born = None, None, None
        self.logs = self.planks = 0
        self.picked = self.placed = self.slept = self.sleeping = False
        self.creation = None
        super().__init__(journal)
        launch = json.loads(started_line())
        launch.update(session_id="native", config={
            k: v for k, v in asdict(config).items() if v not in ("off", False)
        })
        self.started = MineflayerStreamDecoder().decode(json.dumps(launch))
        assert self.started.config == config
        self.site = OPEN
        self.emit("move")

    def emit(self, kind, request_id=None):
        self.seq += 1
        drop = self.born is not None and not self.picked
        row = incoming(self.seq, z=self.z, kind=kind, site=None if drop else self.site)
        snap = row["snapshot"]
        snap["health"] = 12 if self.placed else 20
        snap["readiness"]["hand"] = True
        snap["time"]["time_of_day"] = 13000 + self.tick
        snap["inventory"] = [
            dict(name=name, slot=slot, count=amount)
            for name, slot, amount in (("oak_log", 9, self.logs), ("oak_planks", 10, self.planks))
            if amount
        ]
        block = [
            dict(zip(("x", "y", "z"), TRUNK, strict=True), block="oak_log")
        ] if self.born is None and self.seq > 1 else []
        drops = [dict(entity_id=8, born_seq=self.born, item="oak_log")] if drop else []
        if drop:
            snap["nearby_entities"] = [
                dict(id=8, name="item", type="other", distance=0.25,
                     position={**snap["position"], "x": 0.75})
            ]
            snap["nearby_entities_coverage"]["candidate_count"] = 1
        if block or drops:
            snap["observed_objects"] = dict(level=LEVEL, epoch=1, blocks=block, drops=drops)
        if request_id and ":after:" in request_id and self.born is not None:
            if drop or (self.picked and self.creation is None):
                snap["gather"] = dict(
                    witness=self.before, level=LEVEL, epoch=1, removed=list(TRUNK) if drop else None,
                    collected=[] if drop else [dict(entity_id=8, born_seq=self.born, count=1)],
                )
        creation = self.creation
        if not request_id or ":after:" not in request_id:
            creation = None
        snap["creation"] = dict(
            craft_ready=self.logs > 0, site=None if self.placed else SITE, readback=creation,
        )
        bed = self.placed and not self.slept
        row["life_view"] = dict(bed_reachable=bed)
        row["sleep"] = dict(bed=list(BED) if bed else None, sleeping=self.sleeping,
                            at=list(BED) if self.sleeping else None, safe=True)
        if request_id:
            row["request_id"] = request_id
        self.inbox.put_nowait(parse_mineflayer_line(
            json.dumps(row), move="observed_steps", life_view="v1",
            gather="both", creation="both", sleep=True,
        ))

    async def send_observe(self, key, *, settled_step=None):
        self.probes.append(key)
        if settled_step is not None:
            assert settled_step == 2 and self.journal.ready()
            self.next_step = self.seq + 1
            self.site = dict(OPEN, source_seq=self.next_step)
        elif key.endswith(":before"):
            self.before = key
        elif self.walk and key.startswith(self.walk + ":after:"):
            self.z = 1.1418188768690334
            self.tick += 20
        elif ":after:" in key and self.born is not None and not self.picked:
            if records(self.journal)[0][2] == "OBSERVED":
                self.picked = True
                self.logs = 1
        elif ":sleep_end:" in key:
            self.sleeping = False
        self.emit("probe", key)

    async def send_set_control(self, key, **fields):
        assert rows(self.journal.path)[0][1] == "PREPARED_UNRESOLVED"
        assert fields["step_seq"] == 2 and fields["witness"] == self.before
        self.walk = key.removesuffix(":start")
        self.site = dict(OPEN, issued=True)
        self.sent.append("start")
        self.ack(key, "set_control")

    async def send_clear_controls(self, key, *, witness):
        assert witness == self.before
        self.sent.append("stop")
        self.ack(key, "clear_controls")

    async def send_dig_block(self, key, *, witness, cell):
        assert self.next_step and witness == self.before and cell == TRUNK
        op, _, state, _ = records(self.journal)[-1]
        assert (op, state) == ("DIG", "PREPARED_UNRESOLVED")
        self.sent.append("dig_block")
        self.ack(key, "dig_block")
        self.born = self.seq + 1

    async def send_creation(self, key, *, witness, effect_name):
        assert witness == self.before and self.picked
        prior = records(self.journal)[-1]
        assert prior[2] == "PREPARED_UNRESOLVED"
        self.sent.append(effect_name)
        if effect_name == "craft_oak_planks":
            assert (prior[0], self.logs, self.planks) == ("CRAFT", 1, 0)
            self.logs, self.planks = 0, 4
        else:
            assert (prior[0], self.planks) == ("PLACE", 4)
            self.planks, self.placed = 3, True
        self.creation = dict(witness=witness, effect=effect_name, logs=self.logs, planks=self.planks,
                             cell=SITE if self.placed else None)
        self.ack(key, effect_name)

    async def send_sleep_at_bed(self, key, *, witness, bed):
        assert witness == self.before and bed == BED and self.placed
        assert records(self.journal)[-1][:3] == ("SLEEP", "bed:0:64:3", "PREPARED_UNRESOLVED")
        self.slept = self.sleeping = True
        self.sent.append("sleep_at_bed")
        self.ack(key, "sleep_at_bed")


class SelectAvailable(MockBackend):
    def __init__(self):
        self.selected, self.offered = [], []

    async def select(self, prompt, identifiers):
        options = json.loads(prompt)["options"]
        offered = {v["skill"]["skill_id"]: k for k, v in options.items() if isinstance(v, dict)}
        self.offered.append(set(offered))
        index = len(self.selected)
        if index < len(SKILLS) and SKILLS[index] in offered:
            self.selected.append(SKILLS[index])
            return offered[SKILLS[index]]
        return next(k for k, v in options.items() if k in identifiers and v == "DEFER")


def test_registered_c_families_compete_and_share_one_effect_owner(tmp_path, monkeypatch):
    world = settings()
    root = tmp_path / "self"
    world.provision(root, create(root, "よく観察してから、できることをする。", []))
    body = world.body(root)
    assert body.operations == frozenset(OPERATIONS)
    times = count(1_000_000_000, 220_000_000)
    monkeypatch.setattr(v02_move, "monotonic_ns", times.__next__)

    async def scenario():
        child = CompositeChild(body.journal, body.config)

        async def launch(config, **kwargs):
            assert config == child.started.config
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        backend = SelectAvailable()
        stop, task, session = await started(root, backend, body, explore_regions=False)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) >= len(SKILLS))
            result = events(session, "RUN_ENDED")
            assert backend.selected == list(SKILLS)
            assert any({"MOVE", "DIG"} <= offered for offered in backend.offered)
            assert [x["skill_id"] for x in result] == list(SKILLS)
            assert [x["reason"] for x in result] == [
                "OBSERVED_ARRIVAL", "OBSERVED_BLOCK_REMOVAL", "OBSERVED_PICKUP",
                "OBSERVED_CRAFT", "OBSERVED_PLACEMENT", "OBSERVED_SLEEP",
            ]
            assert {x["native_evidence"]["native_session"] for x in result} == {"native"}
            assert result[2]["native_evidence"]["ack"] is None  # passive game collection
            assert child.sent == [
                "start", "stop", "dig_block", "craft_oak_planks", "place_oak_plank", "sleep_at_bed",
            ]
            assert len(child.readers) == 1 and body.journal.ready()
            assert all(row[2] == "OBSERVED" for row in records(body.journal))
            assert session.perception.get("Sleeping").state.value == 0
            assert (child.logs, child.planks) == (0, 3)
        except TimeoutError as error:
            raise AssertionError((backend.selected, backend.offered, child.sent, [
                (e["skill_id"], e["reason"]) for e in events(session, "RUN_ENDED")
            ])) from error
        finally:
            stop.set()
            await asyncio.wait_for(task, 2)

    asyncio.run(scenario())
