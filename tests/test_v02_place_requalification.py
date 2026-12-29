"""CPU audit of scoped PLACE preflight with no World writes."""
import asyncio
from dataclasses import replace
from unittest.mock import patch

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import MineflayerObservation
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records
from test_v02_c_creation import CreateChild
from test_v02_c_walk_native import WalkOnce
from test_v02_choice_restoration import ordinary_context_fit


class Site(CreateChild):
    def __init__(self, journal):
        super().__init__(journal)
        self.logs, self.planks = 0, 4
        self.valid_site = True

    async def receive(self):
        row = await super().receive()
        if isinstance(row, MineflayerObservation) and not self.valid_site:
            return replace(row, snapshot=replace(row.snapshot, creation=replace(
                row.snapshot.creation, site=None,
            )))
        return row

    async def send_observe(self, key):
        assert key.endswith(":before")
        self.probes.append(key)
        self.valid_site = False
        self.emit("probe", key)


async def audit(root):
    journal = EffectJournal.create(root / "body.sqlite3", create(root, "近い空き地に板を置きたい。", []))
    child, model = Site(journal), WalkOnce()
    async def launch(*args, **kwargs):
        return child
    body = LiveBody(child.started.config, journal=journal, operations=frozenset({"CRAFT", "PLACE"}))
    with patch.object(MineflayerProcessSession, "launch", launch):
        stop, worker, session = await started(root, model, body)
        p, capability, context = session.perception, session.execution.capability, session.execution.cognition.context
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            event, = events(session, "RUN_ENDED")
            assert (event["skill_id"], event["outcome"], event["reason"]) == ("PLACE", None, "STALE_TARGET")
            assert event["before"]["place_site"] == child.site.target and event["after"]["place_site"] is None
            assert event["after"]["hand_ready"] == event["after"]["nearby_ready"] == 1
            assert len(model.decisions) == 1 and not ordinary_context_fit(context)
            assert not child.sent and not records(journal)
            child.valid_site = True
            for _ in range(20):
                child.emit("move")
                await p.wait_through(child.seq)
            await asyncio.sleep(.04)
            actual = tuple((c.skill.operation, c.skill.target) for c in capability.candidates())
            assert actual == (("PLACE", child.site.target),)
            assert len(model.decisions) == 2
            assert [(c.skill.operation, c.skill.target) for c in ordinary_context_fit(context)] == list(actual)
            assert session.execution.defers == 1
            candidate, = ordinary_context_fit(context)
            for unconfirmed in (dict(outcome="UNKNOWN", reason="HOLD"),
                                dict(outcome="UNKNOWN", reason="STALE_TARGET")):
                assert not context._preflight_requalified(event | unconfirmed, candidate.skill)
            for target in ("minecraft:overworld@1:2:64:0", "minecraft:the_nether@1:1:64:0"):
                assert not context._preflight_requalified(
                    event, replace(candidate.skill, target=target),
                )
            assert not child.sent and not records(journal)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

def test_place_requalified_only_by_same_fresh_site_after_preflight_refusal(tmp_path):
    asyncio.run(audit(tmp_path / "self"))
