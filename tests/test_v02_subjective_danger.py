"""The actual Self Schema interprets current evidence instead of enemy-specific radii."""
import asyncio
import sqlite3
from dataclasses import replace

import pytest

from relay_v02.decision import COMBAT_GOAL, THREAT_GOAL, Capability, Schema
from relay_v02.memory import memory
from relay_v02.perception import DamageEvent, Frame, NearbySubject, Perception, State
from relay_v02.plugins import FrontierMoveReceipt, Receipt
from relay_v02.storage import create
from relay_v02.walk import FrontierDirection, WalkView
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c_walk_runtime import Flat, Trace


def frame(p, seq, kind="skeleton", distance=12, health=20, hint=True, birth=1, complete=True, empty=False):
    rows = () if empty else (NearbySubject(7, birth, kind, (distance, 0., 0.), hint),)
    return Frame(p.self_id, p.session_id, seq, seq, (
        State("BodyHealth", health), State("BodyHunger", 20), State("Stationary", 1),
        State("Threat", int(bool(rows and hint))), State("HandReady", 1), State("NearbyReady", 1),
        State("StepTarget", seq), State("StepOpen", 1), State("AtStep", 0),
        State("HostileEntity", None), State("HostileInReach", 0), State("HostileSeenSince", None),
    ), nearby_subjects=rows, nearby_subjects_complete=complete, nearby_subjects_range=16,
       observed_entity_kinds=(kind,) if kind else ())


def test_species_radius_absent_and_relative_pressure_changes():
    p = Perception("self", "session")
    result = {}
    for kind in ("skeleton", "creeper", "zombie", "strange_animal"):
        goals = {}
        schema = Schema(lambda g: goals.update({g.goal_id: g}), danger_known=lambda _, hint: hint)
        schema.observe_surroundings(frame(p, 1, kind, 15))
        result[kind] = goals[THREAT_GOAL].strength
        first = result[kind]
        schema.observe_surroundings(frame(p, 2, kind, 8))
        assert goals[THREAT_GOAL].strength > first
        schema.observe_surroundings(frame(p, 3, kind, 15, health=2))
        assert goals[THREAT_GOAL].strength > first
    assert len(set(result.values())) == 1 and .58 <= next(iter(result.values())) < .95


def test_known_classification_overrides_hint_and_unknown_is_not_certified_clear(tmp_path):
    root = tmp_path / "self"
    ident = create(root, "fixture", [], world="minecraft")
    with sqlite3.connect(root / "memory.sqlite3") as db:
        db.executemany("INSERT INTO records VALUES (?,?,?,?,?)", [
            ("hazard", "CLASSIFICATION", "strange_alpha", "Learned", '{"category":"HostileEntity"}'),
            ("unclear", "CLASSIFICATION", "strange_beta", "Learned", '{"category":"Unknown"}'),
            ("not-hazard", "CLASSIFICATION", "strange_gamma", "Learned", '{"category":"FoodSource"}'),
        ])
    p = Perception(ident,"session")
    with memory(root, ident) as db:
        cap = Capability(p,db)
        schema = cap.exploration = Schema(cap.replace, danger_known=db.danger_assessment)
        p.subscribe_frames(schema.observe_surroundings)
        assert p.receive(frame(p, 1, "strange_beta", 8, hint=True))
        assert not {THREAT_GOAL, COMBAT_GOAL}.intersection(cap.goals) and schema.danger_status is None
        assert p.receive(frame(p, 2, "strange_gamma", 8, hint=True))
        assert THREAT_GOAL not in cap.goals and schema.danger_status == 0
        assert cap.current()["threat"] == 0
        assert p.receive(frame(p, 3, "strange_alpha", 15, hint=False))
        assert {THREAT_GOAL, COMBAT_GOAL} <= cap.goals.keys() and schema.danger_status == 1
        assert cap.current()["threat"] == 1
        assert p.receive(frame(p, 4, empty=True, complete=False))
        assert not cap.witnessed_danger() and not cap.danger_clear()
        assert p.receive(frame(p, 5, empty=True, complete=True))
        assert THREAT_GOAL not in cap.goals and cap.danger_clear()


def test_actual_damage_is_ephemeral_same_subject_not_species_or_recycled_id():
    p = Perception("self", "session")
    goals = {}
    schema = Schema(lambda g: goals.update({g.goal_id: g}), danger_known=lambda *_: None)
    schema.observe_surroundings(frame(p, 1, "unknown_kind", 10, hint=None))
    assert schema.danger_subjects == ()
    schema.observe_surroundings(Frame("self","session",2,2,(),damage=DamageEvent(7,1)))
    assert schema.danger_status == 1 and goals[THREAT_GOAL].strength >= .95 and goals[THREAT_GOAL].crisis
    assert tuple(row.entity_id for row in schema.danger_subjects) == (7,)
    schema.observe_surroundings(frame(p, 3, "unknown_kind", 9, hint=None, birth=1))
    assert schema.danger_subjects and schema.danger_status == 1
    schema.observe_surroundings(frame(p, 4, "unknown_kind", 8, hint=None, birth=4))
    assert schema.danger_subjects == () and schema.danger_status is None
    schema.observe_surroundings(frame(p, 5, empty=True))
    assert schema.danger_status == 0 and goals[THREAT_GOAL].strength == 0


class RiskBody(Flat):
    supports_frontier_move = True

    def __init__(self):
        super().__init__(walk=WalkView("forward",origin_xz=(0.,0.),direction_xz=(0.,-1.),
                                       frontiers=(FrontierDirection("forward",(0.,-1.)),
                                                  FrontierDirection("left",(-1.,0.)),
                                                  FrontierDirection("right",(1.,0.))),
                                       frontiers_checked=True),look=False)
        self.handlers["ATTACK"] = str
        self.skeleton = NearbySubject(17,1,"skeleton",(12.,0.,0.),True)
        self.checked = False

    def publish(self, **kwargs):
        seq = super().publish(**kwargs)
        f = self.frames.get_nowait()
        self.frames.put_nowait(replace(f, percepts=f.percepts + (
            State("Threat",1), State("HostileInReach",0), State("HostileEntity",None),
            State("HostileSeenSince",None), State("Stationary",1),
        ), nearby_subjects=(self.skeleton,), nearby_subjects_complete=True, nearby_subjects_range=16))
        return seq

    async def operate_retreat(self, target, ref, still_current):
        self.checked = still_current()
        self.operations.append(("MOVE",target))
        return Receipt(ref,None,"STALE_TARGET")  # no fake physical arrival


def test_real_runtime_early_retreat_not_dependent_on_exploration_or_attack_reach(tmp_path):
    async def scenario():
        root=tmp_path/"self"
        create(root,"安全に離れたい。",[])
        body=RiskBody()
        model=Trace(choose="MOVE")
        stop, worker, session=await started(root,model,body,explore_regions=False)
        try:
            await until(lambda: bool(body.operations))
            moves=[r for r in model.prompts[0].values() if r!="DEFER"]
            assert len(moves)==1 and moves[0]["goal_id"]==THREAT_GOAL
            assert moves[0]["action_motive"]=="RETREAT" and ":left:16" in body.operations[0][1]
            assert body.checked
            assert all(r["skill"]["operation"]!="ATTACK" for r in moves)
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(scenario())


def test_far_known_danger_and_hunger_compete_as_ordinary_l1_options(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        create(root,"危険と身体の状態を考えて決めたい。",[])
        body = RiskBody()
        body.hunger = 5
        body.skeleton = NearbySubject(17,1,"skeleton",(15.,0.,0.),True)
        model = Trace()  # DEFER, no action forced.
        stop, worker, session = await started(root,model,body,explore_regions=False)
        try:
            await until(lambda: session.execution.defers == 1)
            options = tuple(row for row in model.prompts[0].values() if row != "DEFER")
            assert {r["skill"]["skill_id"] for r in options} == {"EAT", "MOVE"}
            assert options[0]["skill"]["skill_id"] == "EAT"  # low distant threat does not dominate hunger
            before = session.execution.capability.goals[THREAT_GOAL].strength
            body.skeleton = NearbySubject(17,1,"skeleton",(2.,0.,0.),True)
            await session.perception.wait_through(body.publish())
            assert session.execution.capability.goals[THREAT_GOAL].strength > before
            for _ in range(20):
                await session.perception.wait_through(body.publish())
            assert not body.operations  # no automatic forced retreat on a changing score
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(scenario())


def test_retreat_intention_rebinds_same_world_direction_and_current_danger(tmp_path):
    from relay_v02.observations import ObservedBlock, ObservedObjects

    class ScopedRisk(RiskBody):
        world = "minecraft:overworld"
        extra = ()
        objects_visible = True
        def publish(self, **kwargs):
            seq = super().publish(**kwargs)
            f = self.frames.get_nowait()
            x, z = self.walk.origin_xz if self.walk is not None else (0.,0.)
            self.frames.put_nowait(replace(f, nearby_subjects=(self.skeleton,*self.extra),
                subject_scope=(self.world,1), subject_origin=(x,64.,z),
                observed_objects=ObservedObjects(self.world, 1, (ObservedBlock(1,64,2,"chest"),), ())
                if self.objects_visible else None))
            return seq
        async def operate_retreat(self, target, ref, still_current):
            # A Body-owned :before probe may withhold menu grants without
            # changing the already admitted private route. Same danger and
            # body/world must not force a false no-dispatch at that boundary.
            previous = self.walk
            sequence = self.offer(None)
            await self.session.perception.wait_through(sequence)
            assert not self.session.execution.capability.retreat_candidate()
            assert still_current()
            # An additional nearer danger is not a replacement for the
            # original, and does not veto a lane that moves away from both.
            self.extra = (NearbySubject(19,self.sequence+1,"zombie",(2.,0.,0.),True),)
            await self.session.perception.wait_through(self.publish())
            assert still_current()
            self.extra = (NearbySubject(19,self.sequence+1,"zombie",(-2.,0.,0.),True),)
            await self.session.perception.wait_through(self.publish())
            assert not still_current()
            self.extra = ()
            await self.session.perception.wait_through(self.publish())
            assert still_current()
            self.checked = True
            self.operations.append(("MOVE", target))
            self.walk = previous
            return Receipt(ref, None, "STALE_TARGET")

    class Delayed(Trace):
        def __init__(self):
            super().__init__(choose="MOVE")
            self.request = asyncio.Event()
            self.resume = asyncio.Event()
        async def select(self, prompt, identifiers):
            selected = await super().select(prompt, identifiers)
            if len(self.prompts) == 1:
                self.request.set()
                await self.resume.wait()
                return selected
            return identifiers[-1]

    async def scenario():
        root = tmp_path / "self"
        create(root, "危険から離れたい。", [])
        body, model = ScopedRisk(), Delayed()
        stop, task, session = await started(root, model, body, explore_regions=False)
        body.session = session
        try:
            await model.request.wait()
            cap = session.execution.capability
            original = next(cap.retreat_candidates())
            assert original.retreat_scope is not None and original.skill.target.endswith(":left:16")
            await session.perception.wait_through(body.offer(None))
            assert session.execution.current_move(original) is None
            assert THREAT_GOAL in cap.goals and cap.goals[THREAT_GOAL].strength > 0
            # A physically available orthogonal escape must return to L1,
            # not silently replace L1's selected world direction.
            walk = WalkView("forward", origin_xz=(0.,0.), direction_xz=(0.,-1.),
                            frontiers=(FrontierDirection("forward",(0.,-1.)),), frontiers_checked=True)
            await session.perception.wait_through(body.offer(walk))
            assert session.execution.current_move(original) is None
            # A fresh token, with changed pose/yaw and another local control,
            # still belongs to the selected world-direction sector.
            from math import sqrt
            walk = WalkView("forward", origin_xz=(1.,0.), direction_xz=(-sqrt(.75),-.5),
                            frontiers=(FrontierDirection("forward",(-sqrt(.75),-.5)),), frontiers_checked=True)
            await session.perception.wait_through(body.offer(walk))
            rebound = session.execution.current_move(original)
            assert rebound is not None and rebound.skill.target.endswith(":forward:16")
            assert rebound.skill.target != original.skill.target
            assert rebound.retreat_heading == original.retreat_heading
            assert rebound.retreat_vector == walk.direction_xz
            # The second dispatch recheck is anchored to the original
            # direction; consecutive 30-degree rotations cannot drift 60.
            rotated = WalkView("forward", origin_xz=(1.,0.), direction_xz=(-.5,-sqrt(.75)),
                         frontiers=(FrontierDirection("forward",(-.5,-sqrt(.75))),), frontiers_checked=True)
            await session.perception.wait_through(body.offer(rotated))
            assert session.execution.current_move(rebound) is None
            await session.perception.wait_through(body.offer(walk))
            body.objects_visible = False
            await session.perception.wait_through(body.publish())
            assert cap.motive_scope() is None
            assert session.execution.current_move(original).retreat_scope == original.retreat_scope
            body.extra = (NearbySubject(18,1,"zombie",(0.,0.,-15.),True),)
            await session.perception.wait_through(body.publish())
            assert session.execution.current_move(original) is not None  # far enemy is not global veto
            body.extra = (NearbySubject(18,1,"zombie",(2.,0.,0.),True),)
            await session.perception.wait_through(body.publish())
            assert session.execution.current_move(original).retreat_scope == original.retreat_scope
            body.extra = (NearbySubject(18,1,"zombie",(-2.,0.,0.),True),)
            await session.perception.wait_through(body.publish())
            assert session.execution.current_move(original) is None  # new nearest danger crosses the route
            body.extra = ()
            await session.perception.wait_through(body.publish())
            model.resume.set()
            await until(lambda: bool(body.operations))
            assert len(body.operations) == 1 and body.operations[0][1].endswith(":forward:16")
            assert body.checked
            # STALE_TARGET is a definite unissued refusal in this fixture.
            # A different observed safe direction can reopen ordinary SELECT;
            # no automatic retry chooses it and the first operation stays once.
            back = WalkView("back", origin_xz=(0.,0.), direction_xz=(0.,1.),
                            frontiers=(FrontierDirection("back",(0.,1.)),), frontiers_checked=True)
            await session.perception.wait_through(body.offer(back))
            await until(lambda: any(isinstance(row,dict) and row["skill"]["target"].endswith(":back:16")
                                    for choices in model.prompts for row in choices.values()))
            assert len(body.operations) == 1
            # Changed world / replacement individual never silently inherit the original intention.
            body.world = "minecraft:nether"
            await session.perception.wait_through(body.publish())
            assert session.execution.current_move(original) is None
            body.skeleton = NearbySubject(17,body.sequence+1,"skeleton",(12.,0.,0.),True)
            await session.perception.wait_through(body.publish())
            assert session.execution.current_move(original) is None
        finally:
            model.resume.set()
            stop.set()
            await asyncio.wait_for(task,3)
    asyncio.run(scenario())


@pytest.mark.parametrize("change", ["orthogonal", "grant_missing", "true_hold"])
def test_selected_retreat_waits_for_normal_reconsideration_when_no_same_safe_grant(tmp_path, change):
    async def quiet(session, body):
        for _ in range(16):
            await session.perception.wait_through(body.publish())
        await asyncio.sleep(0)

    class Delayed(Trace):
        def __init__(self):
            super().__init__(choose="MOVE")
            self.request = asyncio.Event()
            self.resume = asyncio.Event()

        async def select(self, prompt, identifiers):
            selected = await super().select(prompt, identifiers)
            if len(self.prompts) == 1:
                self.request.set()
                await self.resume.wait()
                return selected
            return identifiers[-1]

    async def scenario():
        root = tmp_path / "self"
        create(root, "危険から離れたい。", [])
        body, model = RiskBody(), Delayed()
        body.physical_authority_held = False
        stop, task, session = await started(root, model, body, explore_regions=False)
        try:
            await model.request.wait()
            original = next(session.execution.capability.retreat_candidates())
            assert original.retreat_heading == (-1000, 0)
            sideways = WalkView("forward", origin_xz=(0.,0.), direction_xz=(0.,-1.),
                                frontiers=(FrontierDirection("forward",(0.,-1.)),), frontiers_checked=True)
            if change == "orthogonal":
                await session.perception.wait_through(body.offer(sideways))
            elif change == "grant_missing":
                await session.perception.wait_through(body.offer(None))
            else:
                body.physical_authority_held = True
                await session.perception.wait_through(body.publish())
            model.resume.set()
            await quiet(session, body)
            assert not body.operations
            if change != "orthogonal":
                await quiet(session, body)
                assert len(model.prompts) == 1
                body.physical_authority_held = False
                await session.perception.wait_through(body.offer(sideways))
            await until(lambda: len(model.prompts) >= 2 and session.execution.defers >= 1)
            assert any(isinstance(row, dict) and row["skill"]["target"].endswith(":forward:16")
                       for row in model.prompts[-1].values())
            assert not body.operations  # replacement was presented, not executed autonomously
            count = len(model.prompts)
            await quiet(session, body)
            assert len(model.prompts) == count
        finally:
            model.resume.set()
            stop.set()
            await asyncio.wait_for(task,3)
    asyncio.run(scenario())


@pytest.mark.parametrize("change", ["same_token", "different_subject", "renewed_token"])
def test_provisional_retreat_anchor_requires_same_observed_id_and_exact_grant(tmp_path, change):
    class Delayed(Trace):
        def __init__(self):
            super().__init__(choose="MOVE")
            self.request = asyncio.Event()
            self.resume = asyncio.Event()

        async def select(self, prompt, identifiers):
            selected = await super().select(prompt, identifiers)
            if len(self.prompts) == 1:
                self.request.set()
                await self.resume.wait()
                return selected
            return identifiers[-1]

    async def scenario():
        root = tmp_path / "self"
        create(root, "観測した危険から離れたい。", [])
        body, model = RiskBody(), Delayed()
        body.skeleton = NearbySubject(17,None,"skeleton",(12.,0.,0.),True)
        stop, task, session = await started(root, model, body, explore_regions=False)
        try:
            await model.request.wait()
            cap = session.execution.capability
            selected = next(cap.retreat_candidates())
            assert selected.retreat_scope[1] == (17,None,"skeleton")
            if change == "different_subject":
                body.skeleton = NearbySubject(99,None,"skeleton",(12.,0.,0.),True)
                await session.perception.wait_through(body.publish())
                replacement = next(cap.retreat_candidates())
                assert replacement.skill.target == selected.skill.target
                assert replacement.retreat_scope[1] == (99,None,"skeleton")
                assert not cap.retreat_still_current(selected)
                assert session.execution.current_move(selected) is None
            elif change == "renewed_token":
                await session.perception.wait_through(body.offer(body.walk))
                assert next(cap.retreat_candidates()).skill.target != selected.skill.target
                assert session.execution.current_move(selected) is None
            else:
                await session.perception.wait_through(body.publish())
                assert cap.retreat_still_current(selected)
                assert session.execution.current_move(selected) is not None
            model.resume.set()
            if change == "same_token":
                await until(lambda: bool(body.operations))
                assert body.operations == [("MOVE",selected.skill.target)]
                assert body.checked
            elif change == "different_subject":
                await until(lambda: len(model.prompts) >= 2 and session.execution.defers >= 1)
                assert not body.operations
            else:
                for _ in range(16):
                    await session.perception.wait_through(body.publish())
                assert not body.operations
        finally:
            model.resume.set()
            stop.set()
            await asyncio.wait_for(task,3)
    asyncio.run(scenario())


def test_general_defense_intersects_danger_incarnation_and_live_attack_offers(tmp_path):
    root = tmp_path / "self"
    ident = create(root, "危険を避けたい。", [])
    p = Perception(ident, "session")
    with memory(root, ident) as db:
        cap = Capability(p, db)
        cap.operations = frozenset({"ATTACK"})
        schema = cap.exploration = Schema(cap.replace, danger_known=lambda _, hint: hint)
        p.subscribe_frames(schema.observe_surroundings)
        base = frame(p, 1, "skeleton", 2)
        assert p.receive(replace(base, attack_offers=(("skeleton","7:1"),)))
        assert [(s.target, s.meter) for s in cap.defensive_attacks()] == [("7:1","Mob")]
        assert any(c.goal_id==COMBAT_GOAL and c.skill.target=="7:1" for c in cap.candidates(goal_limit=None))
        # The offer is physically valid but lacks same-incarnation known-danger corroboration.
        assert p.receive(replace(frame(p, 2, "skeleton", 2, birth=2), attack_offers=(("skeleton","7:1"),)))
        assert cap.defensive_attacks() == ()
        assert p.receive(replace(frame(p, 3, "pig", 2, hint=False), attack_offers=(("pig","7:1"),)))
        assert cap.defensive_attacks() == ()


@pytest.mark.parametrize("birth", [1, None])
def test_retreat_arrival_records_observed_distance_not_safety(tmp_path, birth):
    from relay_v02.observations import ObservedBlock, ObservedObjects

    class PursuedRetreat(RiskBody):
        x, health = 0, 20
        arrival = None

        def publish(self, **kwargs):
            seq = super().publish(**kwargs)
            f = self.frames.get_nowait()
            states = tuple(row for row in f.percepts if row.type != "BodyHealth")
            self.frames.put_nowait(replace(f, percepts=states + (
                State("BodyHealth", self.health), State("PositionX", self.x),
                State("PositionY", 64), State("PositionZ", 0)),
                observed_objects=ObservedObjects("minecraft:overworld", 1,
                    (ObservedBlock(1,64,2,"chest"),), ()),
                frontier_arrival=self.arrival, subject_scope=("minecraft:overworld", 1),
                subject_origin=(float(self.x),64.,0.)))
            return seq

        async def operate_retreat(self, target, ref, still_current):
            assert still_current()
            self.operations.append(("MOVE", target))
            self.x = -16
            self.health = 14
            # The same enemy pursued us; a successful 16-block movement
            # did not escape it. No additional action is assumed.
            self.skeleton = replace(self.skeleton, relative_position=(2.,0.,0.))
            self.walk = self.source = None
            self.arrival = target, (-16.,64.,0.)
            seq = self.publish(probe=f"{ref.request_id}:part:0:next")
            await self.session.perception.wait_through(seq)
            self.arrival = None
            self.publish()
            return FrontierMoveReceipt(ref, seq, "DESTINATION_ARRIVED", target,
                self.native_session, outcome="SUCCESS", segments=1, forward=16.,
                horizontal_distance=16.)

    async def scenario():
        root = tmp_path / "self"
        create(root, "安全に離れたい。", [])
        body, model = PursuedRetreat(), Trace(choose="MOVE")
        body.skeleton = replace(body.skeleton, born_seq=birth)
        stop, task, session = await started(root, model, body, explore_regions=False)
        body.session = session
        try:
            await until(lambda: bool(events(session, "RUN_ENDED")))
            rows = events(session, "RUN_ENDED")
            ended, = [r for r in rows if r["reason"] == "DESTINATION_ARRIVED"]
            assert ended["outcome"] == "SUCCESS"
            if birth is None:
                assert "retreat_observation" not in ended
            else:
                parent, = [r for r in rows if "automatic_escape_scope" in r]
                assert parent["reason"] == "AUTOMATIC_REAPPRAISAL"
                assert parent["outcome"] is None
                assert ended["parent_run_id"] == parent["run_id"]
                evidence = ended["retreat_observation"]
                assert evidence["before"]["distance"] == 12.
                assert evidence["after"]["distance"] == 2.
                assert (evidence["before"]["health"], evidence["after"]["health"]) == (20, 14)
            assert session.execution.capability.threat_active()
            assert THREAT_GOAL in session.execution.capability.goals
        finally:
            stop.set()
            await asyncio.wait_for(task, 3)

    asyncio.run(scenario())
