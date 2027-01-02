"""Matched CPU fixtures for V31's empty menu, repetition and interrupted escape."""
import asyncio
from dataclasses import replace

import pytest

from relay_v02.decision import FOOD_RESERVE_GOAL, Schema
from relay_v02.look import LookView, look_targets
from relay_v02.perception import State
from relay_v02.plugins import FrontierMoveReceipt, Receipt
from relay_v02.storage import create
from relay_v02.walk import MoveIntentDirection
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_context_opportunity_gates import context
from test_v02_escape_automatic import Pursuit
from test_v02_hunt_automatic import OneSelection
from test_v02_move_intent_cognition import frame, offers, publish, setup
from test_v02_reflex_escape_handoff import CooperativePursuit

DIRECTIONS = (("forward", (0., -1.)), ("left", (-1., 0.)), ("back", (0., 1.)), ("right", (1., 0.)))


def four(seq, at, *, look=True, reason="STANCE", blocked=False):
    row = frame(seq)
    return replace(row, observed_at=at,
        move_intent_directions=tuple(MoveIntentDirection(name, vector,
            "BLOCKED" if blocked else "UNKNOWN", "FOOT_CLEARANCE" if blocked else reason,
            f"{i+1:064x}") for i, (name, vector) in enumerate(DIRECTIONS)),
        look_focus=LookView("minecraft:overworld", 1, 0., (.5,64.,.5), directional=True) if look else None)


def capability(look):
    p, cap = setup()
    cap.operations = frozenset({"MOVE", "LOOK"} if look else {"MOVE"})
    cap.exploration = Schema(cap.replace, frontier=True, danger_known=lambda _, hint: hint)
    p.subscribe_frames(cap.exploration.observe_surroundings)
    return p, cap, context(cap)


def feed(p, cap, row):
    publish(p, cap, row)
    cap.exploration.observe_look(p, cap.operations)


def sampled(p, cap):
    # The existing directional LOOK episode already witnessed every cone.
    cap.exploration._look_sampled.update(look_targets(p))
    cap.exploration.observe_look(p, cap.operations)


@pytest.mark.parametrize("trigger", ["stance", "defer"])
def test_speculative_page_has_independent_reobservation_once(trigger):
    p, cap, ctx = capability(True)
    feed(p, cap, four(1, 1000))
    sampled(p, cap)
    assert len(offers(cap)) == 4 and not cap.look_options()
    if trigger == "defer":
        choices = ctx.compile(4096)[1]
        assert {c.skill.operation for c in choices.values() if c is not None} == {"MOVE"}
        assert ctx.note_defer(ctx.deferred_offer(choices))
    else:
        candidate = offers(cap)[0]
        assert cap.admit_move_intent(candidate)
        cap.finish_move_intent(candidate, "MOVE_INTENT_STANCE")
    menu = ctx.presentable()
    assert any(c.skill.operation == "LOOK" for c in menu)
    look = next(c for c in menu if c.skill.operation == "LOOK")
    assert look.skill.target in look_targets(p)
    assert p.body_frame.walk is None  # no synthesized MOVE
    sampled(p, cap)
    for seq in range(2, 12):
        feed(p, cap, four(seq, 1000 + seq))
        assert not cap.reconsider_movement_observation()
        assert not cap.look_options()
    # An actual new pose opens ordinary exploration, not an old resampling grant.
    row = four(20, 2000)
    feed(p, cap, replace(row, look_focus=replace(row.look_focus, origin=(1.5,64.,.5)),
                         subject_origin=(1.5,64.,.5),
                         percepts=tuple(replace(r,value=1) if r.type=="PositionX" else r
                                        for r in row.percepts)))
    assert cap.look_options()


@pytest.mark.parametrize("kind", ["STANCE", "TERRAIN_UNKNOWN"])
def test_four_direction_read_refusals_wait_for_new_observations(kind):
    p, cap, ctx = capability(False)
    base = 1000
    feed(p, cap, four(1, base, look=False, reason=kind))
    for c in offers(cap):
        assert cap.admit_move_intent(c)
        cap.finish_move_intent(c, "MOVE_INTENT_" + kind)
    assert not ctx.presentable()
    for seq, at in enumerate((1001, 8500, 61000, 601000, 3601000), 2):
        feed(p, cap, four(seq, at, look=False, reason=kind))
        assert not ctx.presentable() and p.body_frame.walk is None
    # A changed observed direction is evaluated independently, not all four.
    renewed = four(7, 3601001, look=False, reason=kind)
    first, *rest = renewed.move_intent_directions
    feed(p, cap, replace(renewed, move_intent_directions=(replace(first, evidence_key="b"*64), *rest)))
    assert len(ctx.presentable()) == 1 and p.body_frame.walk is None
    feed(p, cap, four(8, 3601002, look=False, blocked=True))
    assert not ctx.presentable()


def defer_count():
    # Same four UNKNOWN bindings in a 300-second observation sequence; no
    # route, no LOOK, no Action. L1 is scripted to explicitly decline every
    # lawful menu. The original half-life alone repeatedly opens the page.
    p, cap, ctx = capability(False)
    cap.operations |= {"EAT", "ACQUIRE"}
    cap.memory.classified = lambda category: ("bread",) if category == "Food" else ()
    cap.memory.classify = lambda name: "Food" if name == "bread" else None
    decisions = []
    for i in range(301):
        row = four(i+1, 1000+1000*i, look=False)
        feed(p, cap, replace(row, percepts=(*row.percepts,
                  State("BodyHunger", 20), State("Inventory", 0, "bread"))))
        cap.observe_food_reserve()
        cap.refresh_target_need()
        choices = ctx.presentable(observe_defer=True)
        if not choices:
            continue
        menu = ctx.compile(4096)[1]
        assert sum(c is not None for c in menu.values()) == 4
        assert all(c.move_intent and c.goal_id == FOOD_RESERVE_GOAL
                   for c in menu.values() if c is not None)
        assert ctx.note_defer(ctx.deferred_offer(menu))
        decisions.append(i)
    return decisions


def test_unchanged_speculative_defer_does_not_repeat_during_300_seconds():
    assert defer_count() == [0]


class GapPursuit(Pursuit):
    def __init__(self, kind):
        super().__init__("clear")
        self.kind = kind
        self.gap = kind == "stance"
        if self.gap:
            self.walk = self.source = None
        self.reads = 0
        self.read_done = asyncio.Event()
        self.effect_done = asyncio.Event()
        self.blocked = False

    def confirmed_available(self, operation, self_id, session_id):
        return (self.identity == (self_id, session_id) and operation in self.handlers
                and not self.physical_authority_held)

    def publish(self, **kwargs):
        seq = super().publish(**kwargs)
        if self.gap and self.walk is None:
            f = self.frames.get_nowait()
            uncertain = self.kind != "initial" or self.blocked
            directions = (MoveIntentDirection("left", (-1.,0.),
                "BLOCKED" if self.blocked else "UNKNOWN", "FOOT_CLEARANCE" if self.blocked else "STANCE",
                "a"*64),) if uncertain else ()
            self.frames.put_nowait(replace(f, move_intent_directions=directions,
                percepts=tuple(replace(r, value=int(uncertain)) if r.type == "Stationary" else r
                               for r in f.percepts)))
        return seq

    async def resolve_move_intent(self, target, ref):
        self.reads += 1
        assert self.gap and self.reads == 1
        await self.session.perception.wait_through(self.publish())
        self.read_done.set()
        return Receipt(ref, None, "MOVE_INTENT_STANCE")

    async def operate_retreat(self, target, ref, still_current):
        if self.kind != "released" or self.operations:
            return await super().operate_retreat(target, ref, still_current)
        assert still_current()
        self.operations.append(("MOVE", target))
        self.walk = self.source = None
        self.gap = True
        seq = self.publish(probe=f"{ref.request_id}:part:0:next")
        await self.session.perception.wait_through(seq)
        # First ordinary frame is not yet an independent changed pose.
        await self.session.perception.wait_through(self.publish())
        self.effect_done.set()
        return FrontierMoveReceipt(ref, seq, "DESTINATION_UNCONFIRMED", target,
            self.native_session, outcome="UNKNOWN", segments=1, forward=3.,
            horizontal_distance=3., pose_confirmed=False, control_released=True, cause="POSE_UNCONFIRMED")

    def qualify(self, moved=False):
        self.gap = False
        if moved:
            self.x -= 3
        self.new_lane()
        self.source = self.sequence+1
        return self.publish()


@pytest.mark.parametrize("mode", ["resume", "blocked", "hold", "stop", "replacement"])
def test_stance_first_child_keeps_only_released_current_parent(tmp_path, mode):
    async def scenario():
        body, model = GapPursuit("stance"), OneSelection(choose="MOVE")
        root = tmp_path/"self"
        create(root,"危険から離れたい。",[])
        stop, worker, session = await started(root, model, body, explore_regions=True)
        body.session = session
        try:
            await asyncio.wait_for(body.read_done.wait(),2)
            await until(lambda: any(r["reason"] == "MOVE_INTENT_STANCE" for r in events(session,"RUN_ENDED")))
            assert not body.operations
            assert not any("automatic_escape_scope" in r for r in events(session,"RUN_ENDED"))
            if mode == "resume":
                await session.perception.wait_through(body.qualify())
            elif mode == "blocked":
                body.blocked = True
                await session.perception.wait_through(body.publish())
            elif mode == "hold":
                body.physical_authority_held = True
                await session.perception.wait_through(body.publish())
            elif mode == "replacement":
                body.skeleton = replace(body.skeleton, born_seq=body.sequence+1)
                await session.perception.wait_through(body.qualify())
            else:
                stop.set()
                await asyncio.wait_for(worker,2)
            await until(lambda: any("automatic_escape_scope" in r for r in events(session,"RUN_ENDED")))
            parents = [r for r in events(session,"RUN_ENDED") if "automatic_escape_scope" in r]
            assert len(parents) == 1 and body.reads == 1
            assert len(body.operations) == int(mode == "resume")
            assert parents[0]["reason"] == {"resume":"AUTOMATIC_ESCAPE_CLEAR",
                "blocked":"AUTOMATIC_ESCAPE_NO_ROUTE","hold":"HOLD","stop":"AUTOMATIC_STOPPED",
                "replacement":"AUTOMATIC_ESCAPE_NO_ROUTE"}[mode]
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(scenario())


def test_release_unknown_first_sample_no_pose_then_fresh_qualification(tmp_path):
    async def scenario():
        body, model = GapPursuit("released"), OneSelection(choose="MOVE")
        root = tmp_path/"self"
        create(root,"危険から離れたい。",[])
        stop, worker, session = await started(root, model, body, explore_regions=False)
        body.session = session
        try:
            await asyncio.wait_for(body.effect_done.wait(),2)
            await until(lambda: any(r["reason"]=="DESTINATION_UNCONFIRMED" for r in events(session,"RUN_ENDED")))
            assert len(body.operations)==1
            assert not any("automatic_escape_scope" in r for r in events(session,"RUN_ENDED"))
            await session.perception.wait_through(body.qualify(moved=True))
            await until(lambda: any("automatic_escape_scope" in r for r in events(session,"RUN_ENDED")))
            parent, = [r for r in events(session,"RUN_ENDED") if "automatic_escape_scope" in r]
            children = [r for r in events(session,"RUN_ENDED") if r.get("parent_run_id")==parent["run_id"]]
            assert len(body.operations)==len(children)==2
            assert children[0]["outcome"]=="UNKNOWN" and parent["reason"]=="AUTOMATIC_ESCAPE_CLEAR"
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(scenario())


def test_initial_selected_escape_waits_for_new_grant_and_same_direction(tmp_path):
    class Delayed(OneSelection):
        def __init__(self):
            super().__init__(choose="MOVE")
            self.selected=asyncio.Event()
            self.go=asyncio.Event()
        async def select(self,prompt,identifiers):
            result=await super().select(prompt,identifiers)
            if len(self.prompts)==1:
                self.selected.set()
                await self.go.wait()
            return result
    async def scenario():
        body, model = GapPursuit("initial"), Delayed()
        root = tmp_path/"self"
        create(root,"危険から離れたい。",[])
        stop, worker, session = await started(root,model,body,explore_regions=False)
        body.session=session
        try:
            await asyncio.wait_for(model.selected.wait(),2)
            body.gap=True
            await session.perception.wait_through(body.offer(None))
            model.go.set()
            await until(lambda: any("automatic_escape_scope" in r for r in events(session,"RUN_STARTED")))
            assert not body.operations
            await session.perception.wait_through(body.qualify(moved=True))
            await until(lambda: any("automatic_escape_scope" in r for r in events(session,"RUN_ENDED")))
            parent, = [r for r in events(session,"RUN_ENDED") if "automatic_escape_scope" in r]
            assert len(body.operations)==1 and parent["reason"]=="AUTOMATIC_ESCAPE_CLEAR"
        finally:
            model.go.set()
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(scenario())


def test_reflex_handoff_temporary_gap_continues_original_parent(tmp_path):
    class GappedReflex(CooperativePursuit):
        def __init__(self):
            super().__init__(3,"settled")
            self.reflex_done=asyncio.Event()
            self.gap=False
        def publish(self,**kwargs):
            seq=super().publish(**kwargs)
            if self.gap and self.walk is None:
                f=self.frames.get_nowait()
                self.frames.put_nowait(replace(f,move_intent_directions=(MoveIntentDirection(
                    "left",(-1.,0.),"UNKNOWN","STANCE","a"*64),)))
            return seq
        async def operate_reflex_retreat(self,direction,ref,still_current):
            assert self.current is None and not self.physical_authority_held and still_current()
            self.order.append("REFLEX")
            self.reflexes.append(ref)
            self.gap=True
            self.walk=self.source=None
            await self.session.perception.wait_through(self.publish())
            self.reflex_done.set()
            return Receipt(ref,None,"STALE_TARGET")
    async def scenario():
        body, model=GappedReflex(),OneSelection(choose="MOVE")
        root=tmp_path/"self"
        create(root,"危険から離れたい。",[])
        stop,worker,session=await started(root,model,body,explore_regions=False)
        body.session=session
        try:
            await asyncio.wait_for(body.started.wait(),2)
            await session.perception.wait_through(body.hit())
            await asyncio.wait_for(body.reflex_done.wait(),2)
            await until(lambda: any(r.get("pattern_id")=="EVADE" for r in events(session,"RUN_ENDED")))
            assert len(body.operations)==1
            assert not any("automatic_escape_scope" in r for r in events(session,"RUN_ENDED"))
            body.gap=False
            body.new_lane()
            body.source=body.sequence+1
            await session.perception.wait_through(body.publish())
            await until(lambda: any("automatic_escape_scope" in r for r in events(session,"RUN_ENDED")))
            parent,=[r for r in events(session,"RUN_ENDED") if "automatic_escape_scope" in r]
            assert parent["reason"]=="AUTOMATIC_ESCAPE_CLEAR" and len(body.operations)==2
            assert body.order==["OLD_STARTED","OLD_RELEASED","REFLEX","RESUMED_MOVE"]
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(scenario())
