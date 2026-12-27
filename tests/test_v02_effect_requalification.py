"""Current actual Runtime and SQLite, scripted Native, exactly after reservation."""

import asyncio
import json

import pytest

from adapters.mineflayer import v02_effects, v02_sleep
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import GameChild, records
from test_v02_c_agro import AGRO_OPERATIONS, CropChild
from test_v02_c_creation import CreateChild
from test_v02_c_equipment import EquipmentChild
from test_v02_c_sleep import SleepChild
from test_v02_gather_runtime import GatherChild


@pytest.mark.parametrize(
    "operation", ["CRAFT", "PLACE", "DIG", "USE", "UNUSE", "HARVEST", "SOW", "EAT", "SLEEP"]
)
def test_post_reserve_before_send_release(tmp_path, monkeypatch, operation):
    async def exercise():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "fixture", []))

        class TwoChoices(MockBackend):
            # Verify ordinary menu re-presentation without triggering a third
            # asynchronous write while the fixture deliberately shuts down.
            choices = 0

            async def select(self, prompt, identifiers):
                data = json.loads(prompt)
                options = data["options"]
                matches = [
                    k
                    for k in identifiers
                    if isinstance(options[k], dict)
                    and options[k]["skill"]["operation"] == operation
                ]
                if matches and self.choices < 2:
                    if data["profile"] == "DECISION":
                        self.choices += 1
                    return max(matches, key=lambda k: options[k]["score"])
                if matches and data["profile"] == "PICK":
                    return max(matches, key=lambda k: options[k]["score"])
                return next(k for k in identifiers if options[k] == "DEFER")

        backend = TwoChoices()
        module = v02_effects
        if operation in ("CRAFT", "PLACE"):
            child = CreateChild(journal)
            if operation == "PLACE":
                child.logs, child.planks = 0, 4
            ops = frozenset({"CRAFT", "PLACE"})

            def lose():
                if operation == "CRAFT":
                    child.logs = 0
                else:
                    child.site = None

            def restore():
                if operation == "CRAFT":
                    child.logs = 1
                else:
                    from adapters.mineflayer.v02_creation import PlaceCell

                    child.site = PlaceCell("minecraft:overworld", 1, 1, 64, 0)
        elif operation in ("USE", "UNUSE"):
            child = EquipmentChild(journal, None)
            if operation == "USE":
                child.gear[0] = 0
            ops = frozenset({"USE", "UNUSE"})

            def lose():
                child.gear[1] = 0

            def restore():
                child.gear[1] = 2
        elif operation in ("SOW", "HARVEST"):
            child = CropChild(journal, operation, "ok")
            ops = AGRO_OPERATIONS

            def lose():
                child.has_crop = False

            def restore():
                child.has_crop = True
        elif operation == "DIG":
            child = GatherChild(journal, "both")
            ops = frozenset({"DIG", "ACQUIRE"})

            def lose():
                child.broken = True

            def restore():
                child.broken = False
        elif operation == "EAT":
            child = GameChild(journal, "eat")
            ops = frozenset({"EAT"})

            def lose():
                child.bread = 0

            def restore():
                child.bread = 1
        else:
            child = SleepChild(journal, "natural")
            ops = frozenset({"SLEEP"})
            module = v02_sleep

            def lose():
                child.ok = False

            def restore():
                child.ok = True

        async def launch(*a, **kw):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        body = LiveBody(child.started.config, journal=journal, operations=ops)
        original = module.joined_io
        ready = asyncio.Event()
        tripped = False

        async def joined(func, *args, **kwargs):
            nonlocal tripped
            answer = await original(func, *args, **kwargs)
            if func == journal.prepare_effect and not tripped:
                tripped = True
                await ready.wait()
                assert records(journal)[0][2] == "PREPARED_UNRESOLVED"
                lose()
                child.emit("move")
                await until(lambda: body.channel.latest.seq == child.seq)
            return answer

        monkeypatch.setattr(module, "joined_io", joined)
        stop, worker, session = await started(root, backend, body)
        ready.set()
        try:
            await until(lambda: bool(events(session, "RUN_ENDED")))
            assert child.sent == []
            assert records(journal) == []
            assert events(session, "RUN_ENDED")[0]["reason"] == "STALE_TARGET"
            assert not body._hold and journal.ready()
            restore()
            child.emit("move")
            await until(lambda: body.channel.latest.seq == child.seq)
            assert not body._hold
            await until(lambda: bool(child.sent))
            await until(lambda: len(events(session, "RUN_ENDED")) >= 2)
            assert any(
                r["operation"] == operation and r["outcome"] == "SUCCESS"
                for r in events(session, "RUN_ENDED")[1:]
            )
            assert journal.ready() and not body._hold
            print(operation, "new ordinary execution after restored target:", child.sent)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(exercise())
