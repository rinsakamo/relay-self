"""Runtime menu path without granting a real Minecraft operation."""
import asyncio
import json

import pytest

from relay_v02.menu import MENU_OPERATIONS, MENU_REASONS
from relay_v02.perception import Frame, State
from relay_v02.plugins import MockBackend, MockWorldBody, ObservedReceipt
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started

TARGETS = (
    ("OPEN", "open:chest:minecraft:overworld@1:0:64:1"),
    ("WITHDRAW", "withdraw:1:1:1:1:1:2:3:cobblestone"),
    ("DEPOSIT", "deposit:1:1:1:2:28:3:4:dirt"),
    ("CLOSE", "close:1:1:1"),
)


class Body(MockWorldBody):
    native_session = "menu-cpu"

    def __init__(self, mode, advertised):
        super().__init__()
        self.handlers = dict.fromkeys(advertised, True)
        self.stage = 0
        self.mode = mode
        self.sent = []
        self.x = 0

    def publish(self, probe=None, proof=None):
        self.sequence += 1
        states = (
            State("BodyHealth", 20), State("BodyHunger", 20), State("Stationary", 1),
            State("Threat", 0), State("NearbyReady", 1), State("HandReady", 1 if self.stage == 0 else None),
            State("PositionX", self.x), State("PositionY", 64), State("PositionZ", 0),
            State("MenuStock", 40, "dirt"), State("MenuStock", 0, "cobblestone"), State("MenuOwned", 1),
        )
        if self.stage < len(TARGETS):
            states += (State("MenuOffer", 1, TARGETS[self.stage][1]),)
        else:
            states += (State("MenuOffer", 1, TARGETS[0][1]),)
        if proof is not None:
            states += (State("MenuProof", 1, proof),)
        self.frames.put_nowait(Frame(*self.identity, self.sequence, self.sequence, states, native_probe=probe))
        return self.sequence

    async def operate(self, operation, target, ref):
        assert (operation, target) == TARGETS[self.stage]
        self.sent.append((operation, target))
        before = self.publish(f"{ref.request_id}:before")
        ack = self.publish()
        self.stage += 1
        proof = f"{ref.request_id}:after|{target}" if self.mode == "valid" else None
        after = self.publish(f"{ref.request_id}:after:0", proof)
        return ObservedReceipt(ref, after, MENU_REASONS[operation], operation, target,
                               self.native_session, before, ack, None, "SUCCESS")


class SelectMenu(MockBackend):
    def __init__(self):
        self.prompts = []

    async def select(self, prompt, identifiers):
        options = json.loads(prompt)["options"]
        self.prompts.append(options)
        return next((key for key, row in options.items()
                     if row != "DEFER" and row["skill"]["operation"] in MENU_OPERATIONS), identifiers[-1])


@pytest.mark.parametrize("mode", ["valid", "missing"])
def test_runtime_exact_menu_chain(tmp_path, mode):
    async def scenario():
        root = tmp_path / "self"
        create(root, "周囲を観察して必要な物資を扱いたい。", [], world="minecraft")
        # Explicit synthetic prior Material understanding, not inferred from a name.
        import sqlite3
        from uuid import uuid4
        with sqlite3.connect(root / "memory.sqlite3") as db:
            db.executemany("INSERT INTO records VALUES (?,'CLASSIFICATION',?,'LEARNED',?)",
                           [(str(uuid4()), item, '{"category":"Material"}') for item in ("dirt", "cobblestone")])
        body = Body(mode, MENU_OPERATIONS)
        model = SelectMenu()
        stop, worker, session = await started(root, model, body)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) >= 4)
            rows = events(session, "RUN_ENDED")
            assert body.sent[:4] == list(TARGETS)
            if mode == "valid":
                assert [row["outcome"] for row in rows[:4]] == ["SUCCESS"] * 4
                for _ in range(5):
                    await session.perception.wait_through(body.publish())
                assert len(body.sent) == 4
                # Independent relocation makes the same observed chest a new
                # encounter, whereas repeated closed frames never re-opened it.
                body.stage = 0
                body.x = 1
                await session.perception.wait_through(body.publish())
                await until(lambda: len(body.sent) >= 5)
                assert body.sent[4] == TARGETS[0]
            else:
                assert all(row["outcome"] != "SUCCESS" for row in rows)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


def test_no_advertisement_no_menu_inference(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        create(root, "周囲を観察する。", [])
        body, model = Body("valid", ()), SelectMenu()
        stop, worker, session = await started(root, model, body)
        try:
            for _ in range(5):
                await session.perception.wait_through(body.publish())
            assert not body.sent and not model.prompts
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())
