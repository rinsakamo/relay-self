"""A completed OPEN is not a permanent veto on a meaningfully changed menu."""
import asyncio

import pytest

from relay_v02.menu import MENU_REASONS
from relay_v02.perception import Frame, State
from relay_v02.plugins import MockWorldBody, ObservedReceipt
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import started
from test_v02_menu_core import SelectMenu

TARGET = "open:furnace:minecraft:overworld@1:0:64:1"


class Body(MockWorldBody):
    native_session = "menu-reopen-cpu"

    def __init__(self, *, state_hints):
        super().__init__()
        self.handlers = {"OPEN": True, "CLOSE": True}
        self.open = False
        self.count = 1
        self.actual_block_state = 12
        self.state_hints = state_hints
        self.generation = 0
        self.calls = []

    @property
    def target(self):
        return f"close:{self.generation}:{self.generation}:7" if self.open else TARGET

    def publish(self, probe=None, proof=None):
        self.sequence += 1
        states = (
            State("BodyHealth", 20), State("BodyHunger", 20),
            State("Stationary", 1), State("Threat", 0), State("NearbyReady", 1),
            State("HandReady", None if self.open else 1),
            State("PositionX", 0), State("PositionY", 64), State("PositionZ", 0),
            State("Inventory", self.count, "coal"),
            State("MenuOffer", 1, self.target),
        )
        if self.state_hints and not self.open and self.actual_block_state is not None:
            states += (State("MenuState", self.actual_block_state, TARGET),)
        if proof:
            states += (State("MenuProof", 1, proof),)
        self.frames.put_nowait(Frame(*self.identity, self.sequence, self.sequence, states, native_probe=probe))
        return self.sequence

    async def operate(self, operation, target, ref):
        assert target == self.target and operation == ("CLOSE" if self.open else "OPEN")
        self.calls.append((operation, target))
        before = self.publish(f"{ref.request_id}:before")
        ack = self.publish()
        self.open = not self.open
        if self.open:
            self.generation += 1
        after = self.publish(f"{ref.request_id}:after:0", f"{ref.request_id}:after|{target}")
        return ObservedReceipt(ref, after, MENU_REASONS[operation], operation, target,
                               self.native_session, before, ack, None, "SUCCESS")


@pytest.mark.parametrize("signal", ["stock", "state"])
def test_same_pose_menu_reopens_only_on_new_evidence(tmp_path, signal):
    async def run():
        root = tmp_path / "self"
        create(root, "物資の変化を確認したい。", [])
        body = Body(state_hints=signal == "state")
        stop, worker, session = await started(root, SelectMenu(), body)
        async def sample(n=1):
            for _ in range(n):
                await session.perception.wait_through(body.publish())
                await asyncio.sleep(.015)
        try:
            await until(lambda: len(body.calls) == 2 and not body.open)
            await sample(5)
            assert len(body.calls) == 2
            if signal == "stock":
                body.count = None
                await sample(3)
                body.count = 1
                await sample(3)
                assert len(body.calls) == 2
                body.count = 2  # actual passive pickup, not an invented inventory claim
            else:
                body.actual_block_state = 13  # actual current lit-state mutation
            await sample(6)
            await until(lambda: len(body.calls) >= 4)
            assert [o for o, _ in body.calls] == ["OPEN", "CLOSE", "OPEN", "CLOSE"]
            await sample(5)
            assert len(body.calls) == 4
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())


def test_current_open_state_hint_needs_exact_offered_target():
    from adapters.mineflayer.v02_menu import decode_menu
    row = dict(offers=[TARGET], lease=None, proof=None, window_open=False,
               stock_ids=None, recipe_offers=[], open_states={TARGET: 42})
    assert decode_menu(row, extended=True).open_states == {TARGET: 42}
    for hints in ({TARGET: -1}, {TARGET: True}, {"open:furnace:minecraft:overworld@1:9:64:1":42}):
        with pytest.raises(ValueError):
            decode_menu(row | {"open_states":hints}, extended=True)
