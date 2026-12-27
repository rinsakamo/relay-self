"""The actual Self Schema interprets current evidence instead of enemy-specific radii."""
import asyncio
import sqlite3
from dataclasses import replace

from relay_v02.decision import THREAT_GOAL, Capability, Schema
from relay_v02.memory import memory
from relay_v02.perception import DamageEvent, Frame, NearbySubject, Perception, State
from relay_v02.plugins import Receipt
from relay_v02.storage import create
from relay_v02.walk import FrontierDirection, WalkView
from test_v02_a2 import until
from test_v02_b1_stop import started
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
    assert len(set(result.values())) == 1 and 0 < next(iter(result.values())) < .95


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
        assert THREAT_GOAL not in cap.goals and schema.danger_status is None
        assert p.receive(frame(p, 2, "strange_gamma", 8, hint=True))
        assert THREAT_GOAL not in cap.goals and schema.danger_status == 0
        assert cap.current()["threat"] == 0
        assert p.receive(frame(p, 3, "strange_alpha", 15, hint=False))
        assert THREAT_GOAL in cap.goals and schema.danger_status == 1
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
    assert schema.danger_status == 1 and goals[THREAT_GOAL].strength == .95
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


def test_retreat_intention_rebinds_only_same_current_danger_world_after_selected_direction_lost(tmp_path):
    from relay_v02.observations import ObservedBlock, ObservedObjects

    class ScopedRisk(RiskBody):
        world = "minecraft:overworld"
        extra = ()
        def publish(self, **kwargs):
            seq = super().publish(**kwargs)
            f = self.frames.get_nowait()
            self.frames.put_nowait(replace(f, nearby_subjects=(self.skeleton,*self.extra),
                observed_objects=ObservedObjects(self.world, 1, (ObservedBlock(1,64,2,"chest"),), ())))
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
            # While the same private probe is pending, an actual nearer
            # opponent invalidates the selected danger, irrespective of the
            # absent menu. A distant additional enemy need not invalidate it.
            self.extra = (NearbySubject(19,self.sequence+1,"zombie",(0.,0.,-2.),True),)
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
            # The exact previous left grant is now unavailable. A current
            # tangential forward grant still improves distance from the same threat.
            walk = WalkView("forward", origin_xz=(0.,0.), direction_xz=(0.,-1.),
                            frontiers=(FrontierDirection("forward",(0.,-1.)),), frontiers_checked=True)
            await session.perception.wait_through(body.offer(walk))
            rebound = session.execution.current_move(original)
            assert rebound is not None and rebound.skill.target.endswith(":forward:16")
            body.extra = (NearbySubject(18,1,"zombie",(0.,0.,-15.),True),)
            await session.perception.wait_through(body.publish())
            assert session.execution.current_move(original) is not None  # far enemy is not global veto
            body.extra = (NearbySubject(18,1,"zombie",(0.,0.,-2.),True),)
            await session.perception.wait_through(body.publish())
            assert session.execution.current_move(original) is None  # new nearest danger needs selection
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
        assert any(c.goal_id==THREAT_GOAL and c.skill.target=="7:1" for c in cap.candidates(goal_limit=None))
        # The offer is physically valid but lacks same-incarnation known-danger corroboration.
        assert p.receive(replace(frame(p, 2, "skeleton", 2, birth=2), attack_offers=(("skeleton","7:1"),)))
        assert cap.defensive_attacks() == ()
        assert p.receive(replace(frame(p, 3, "pig", 2, hint=False), attack_offers=(("pig","7:1"),)))
        assert cap.defensive_attacks() == ()
