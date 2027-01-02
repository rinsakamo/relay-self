"""CB02–04: deterministic synthetic cases through the ordinary Context serializer.

No directory, Self, live memory, World, previous prompt or backend is taken as input.
These are size samples, not a benchmark of action quality or a simulated model.
"""

import json
from hashlib import sha256
from types import SimpleNamespace
from uuid import UUID

from .capability import Capability
from .chat import Speech, SpeechBinding
from .context import Context
from .equipment import EquipmentView
from .memory import INNATE
from .perception import Frame, NearbySubject, Perception, State
from .plugins import Ref
from .schema import Schema
from .state import Continuity, Soul, Understanding

_NOTES = (
    "I remember a path going uphill from the river. I have not checked it today.",
    "前に橋を渡ったのは昼だった。雨の後に同じ道が使えるかは分からない。",
    "The east bank once had a wooden sign. A teammate mentioned a second crossing.",
    "食料を分ける前に今の所持数を確かめる。箱の中は見ていない。",
    "The return path from the farm went past a tall tree, but the water level can change.",
    "前に聞いた小屋の場所は、今の身体で確認したものではない。",
)


def _id(i):
    return str(UUID(bytes=sha256(f"probe-{i}".encode()).digest()[:16], version=4))


# A longer evidence comparison, then a second full span. Actual output may
# be shorter than the configured reserve, so the largest probe does not
# necessarily qualify its own input size (CB03–04).
_REMEMBERED_NOTES = _NOTES + (
    "昨日の朝、小屋の近くでパンを食べた。二切れあったパンが一切れになり、空腹が和らいだ。今日の持ち物についてはまだ調べていない。",
    "The previous evening I tried to eat by the river, but I saw no change in my supply. I was hungrier when I checked again.",
    "その二回は場所も違う。どちらの記憶だけからも、いま手にしている食べ物や仲間が見ているものまでは分からない。",
    "パンを食べたつもりでも空腹が増したときがあった。あの一回でパンが役に立たないと決めてはいけない。",
    "A friend said the east chest had food. That was a report, not a count of the bread in my hand.",
    "リンゴを拾った直後に走ったら、丘の上でまた空腹になった。同時に起きたことを区別したい。前にいた川のこちら側で二人分の食料があっても、向こう岸に渡ったときには所持品を改めて確かめる必要があった。",
    "I need the inventory and hunger readings from the same attempt before I can compare two outcomes.",
    "橋を渡った後に別の場所でパンを分けた。その経験は、いま目の前の相手にも同じ食料がある証拠ではない。",
    "The roof looked complete from below. From the path I could see a gap, so I should check again.",
    "夜に近道を使ったときは水路の手前で引き返した。昼に通れた場所も今は同じ状態とは限らない。",
    "I had three loaves by the farm. My companion took one and I put another away before returning.",
    "小屋に戻ったときは雨だった。川辺の道が暗いと聞いたけれど、その時に自分で見たわけではない。",
    "When I could not see my companion, I waited on the near bank rather than assume they had crossed.",
    "目印は石の柱と白い花だった。花が見つからなくても、以前の場所まで戻ったと決めつけない。石の柱がいくつも並んで見えた日は、川の流れる向きと小屋の入口を両方確かめた。",
)


def _notes(texts):
    notes = Understanding.initial(texts)
    for i, entry in enumerate(notes.entries):
        entry["id"] = _id(100 + i)
    return notes


def _long_replies(context):
    # B-only: ordinary remembered notes, not live facts or a retrieval result.
    p = context.capability.perception
    question = "前のパンの話、どうなった？ Did both attempts help, or should we check again?"
    binding = SpeechBinding(p.session_id, Speech(18, question, None, "synthetic"))
    for n in (14, len(_REMEMBERED_NOTES)):
        context.state.understanding = _notes(_REMEMBERED_NOTES[:n])
        ref = Ref(p.self_id, p.session_id, _id(200 + n), _id(300 + n))
        request = context.compile_reply(binding, ref, 4096)
        if request is None or len(request.presented_ids) != n:
            raise ValueError("ordinary long THINK context unavailable")
        yield request


def _case(index, soul, question):
    # No database is opened. Never read an individual's classifications.
    food = SimpleNamespace(
        classify=INNATE["mock"].get,
        classified=lambda category: tuple(k for k, v in INNATE["mock"].items() if v == category),
    )
    p = Perception(_id(1), _id(2))
    cap = Capability(p, food)
    cap.operations = frozenset(("EAT", "REST", "MOVE", "CHAT"))
    schema = Schema(cap.replace, subject_judgement=(lambda *_: ("HARDER", 2)) if index == 2 else None)
    if index == 2:
        cap.exploration = schema
    p.subscribe(schema.rules, schema.observe)
    facts = (
        State("BodyHealth", (20, 17, 14)[index]),
        State("BodyHunger", (12, 8, 13)[index]),
        State("Inventory", 2, "bread"),
        State("Inventory", 1 if index else 0, "apple"),
        State("Stationary", 1),
        State("ReturnMargin", 3 if index == 2 else 18),
    )
    speech = (Speech(17, question, None, "synthetic"),) if question else ()
    frame = Frame(p.self_id, p.session_id, 17, 1700000000000, facts + ((State("BodyOxygen", 13), State("BodyInWater", 1),
                                             State("BodySubmerged", 1), State("WaterReturnStatus", 2),
                                             State("WaterReturnDistance", 12)) if index == 2 else ()), speech)
    p.receive(frame)
    if index == 2:
        # Synthetic historical judgment exercises the actual optional L1 projection.
        from dataclasses import replace
        evidence = replace(frame, equipment=EquipmentView((0,) * 40),
                           nearby_subjects=(NearbySubject(7, 1, "fixture", (8., 0., 0.), False),),
                           nearby_subjects_complete=True, nearby_subjects_range=16.,
                           subject_origin=(0., 0., 0.), subject_scope=("minecraft:overworld", 1))
        schema.appraisal.observe(evidence, {"BodyHealth": 14, "BodyInWater": 0, "BodySubmerged": 0})
    schema.observe_speech(frame, lambda: None)

    notes = _notes(_NOTES[: (0, 2, 6)[index]])
    history = Continuity()
    if index == 2:
        # A typical full terminal record, including both meter snapshots. Its
        # projection is owned by Context, not a second boot-only prompt format.
        current = cap.current()
        event = dict(
            session_id=p.session_id,
            event_id=_id(5),
            event_type="RUN_ENDED",
            source="Execution",
            accepted_at="2023-11-14T22:13:19+00:00",
            sequence=4,
            payload=dict(
                run_id=_id(3),
                request_id=_id(4),
                skill_id="EAT",
                operation="EAT",
                version=1,
                target="bread",
                goal_id=Schema.rules["BodyHunger"][0],
                identifier="A",
                before=dict(current, hunger=8, bread=3),
                before_sequence=12,
                after=current,
                after_sequence=16,
                outcome="SUCCESS",
                reason="OBSERVED_CONSUMPTION",
                native_evidence=dict(native_session=_id(8), before=13, ack=15, stop=None, after=16),
            ),
        )
        history = Continuity(sequence=4, history=[event])
    state = SimpleNamespace(soul=Soul(soul), understanding=notes, continuity=history)
    context = Context(state, cap)
    pick = cap.goals[Schema.rules["BodyHunger"][0]] if index == 1 else None
    compiled = context.compile(4096, pick)
    if compiled is None:
        raise ValueError("ordinary SELECT calibration context unavailable")
    prompt, options, _ = compiled
    replies = []
    if speech:
        ref = Ref(p.self_id, p.session_id, _id(10 + index), _id(20 + index))
        reply = context.compile_reply(SpeechBinding(p.session_id, speech[0]), ref, 3072)
        if reply is None:
            raise ValueError("ordinary THINK calibration context unavailable")
        replies.append(reply)
    if index == 2:
        replies.extend(_long_replies(context))
    return (prompt, tuple(options)), replies


def _combat_case():
    """Bounded actual SELECT shape for a current fight-or-retreat choice."""
    from .perception import DamageEvent
    from .walk import WalkView

    food = SimpleNamespace(
        classify=INNATE["mock"].get,
        classified=lambda category: tuple(k for k, v in INNATE["mock"].items() if v == category),
    )
    p = Perception(_id(500), _id(501))
    cap = Capability(p, food)
    cap.operations = frozenset(("ATTACK", "MOVE", "BRACE"))
    schema = cap.exploration = Schema(cap.replace, danger_known=lambda _, hint: hint)
    p.subscribe(schema.rules, schema.observe)
    p.subscribe_frames(schema.observe_surroundings)

    def sample(sequence, hp, distance):
        return Frame(
            p.self_id, p.session_id, sequence, 1700000000000 + sequence * 1000,
            (State("BodyHealth", hp), State("BodyHunger", 20), State("Stationary", 1),
             State("Inventory", 2, "bread"), State("Threat", 1),
             State("StepTarget", sequence), State("StepOpen", 1), State("AtStep", 0),
             State("HandReady", 1), State("NearbyReady", 1),
             State("BodyInWater", 0), State("BodySubmerged", 0)),
            nearby_subjects=(NearbySubject(7, 1, "fixture", (distance, 0., 0.), True),),
            nearby_subjects_complete=True, nearby_subjects_range=16,
            subject_origin=(0., 0., 0.), subject_scope=("minecraft:overworld", 1),
            equipment=EquipmentView((0,) * 40 + (26,)),
            defense_available=True,
            walk=WalkView("left", origin_xz=(0., 0.), direction_xz=(-1., 0.), retreat_clearance=True),
            attack_offers=(("fixture", "7:1"),),
        )
    p.receive(sample(16, 16, 2.))
    p.receive(Frame(p.self_id, p.session_id, 17, 1700000017000, (), damage=DamageEvent(7, 1)))
    p.receive(sample(18, 12, 1.5))
    context = Context(SimpleNamespace(
        soul=Soul("Compare the present options carefully. Do not confuse an observed fact with an estimate."),
        understanding=_notes(_NOTES[:2]), continuity=Continuity(),
    ), cap)
    compiled = context.compile(4096)
    if compiled is None:
        raise ValueError("ordinary combat SELECT calibration context unavailable")
    prompt, options, _ = compiled
    from .survival import COMBAT_GOAL, THREAT_GOAL
    if {(c.skill.operation, c.goal_id) for c in options.values() if c} != {
        ("ATTACK", COMBAT_GOAL), ("MOVE", THREAT_GOAL),
    }:
        raise ValueError("ordinary combat SELECT lacks independent fight and flight motives")
    return (prompt, tuple(options)), ()


def calibration_inputs():
    cases = (
        _case(0, "仲間のことも気にしながら、元気に過ごしたい。", None),
        _case(1, "Help your teammates. Be honest when you are unsure.", "一緒に帰れる？"),
        _case(
            2,
            "仲間との約束を大切にする。Remember the difference between a report and a sighting.",
            "Can you still see the bridge, or should we wait by the farm until morning?",
        ),
        _combat_case(),
    )
    return tuple(s for s, _ in cases), tuple(t for _, group in cases for t in group)


def talk_calibration_input():
    """A real synthetic shared TALK context, with no authorized past evidence."""
    from .disclosure import SharedContext
    from .talk import Audience, TalkTarget, Topic

    p = Perception(_id(610), _id(611))
    cap = Capability(p, SimpleNamespace())
    cap.operations = frozenset({"CHAT"})
    soul = Soul("わたしは試験用のSelf。自分の経験と人から聞いた話を区別したい。")
    state = SimpleNamespace(self_id=p.self_id, soul=soul,
                            continuity=Continuity(), understanding=Understanding.initial(()))
    speech = Speech(1, "前に一緒に見た場所を覚えている？", "viewer", "synthetic")
    p.receive(Frame(p.self_id, p.session_id, 1, 1700000000000,
                    (State("InterfaceReady", 1),), (speech,)))
    target = TalkTarget(Topic.observed(speech.words), Audience("INDIVIDUAL", ("viewer",)), speech.route)
    binding = SpeechBinding(p.session_id, speech, target)
    context = Context(state, cap, disclosure=SharedContext(p.self_id, soul.version))
    ref = Ref(p.self_id, p.session_id, _id(612), _id(613))
    request = context.compile_reply(binding, ref, 4096, minimum=True, talk_remaining=1)
    if request is None or not request.shared_context or request.shared_observations:
        raise ValueError("ordinary shared TALK calibration context unavailable")
    return request


def question_calibration_inputs():
    """Measure ordinary QUESTION's real Context and strict response contract.

    One short missing-resource query and two progressively denser observed
    route reviews. All observations, references and stock are synthetic; no
    live Memory, Self, file, World or previous request supplies a premise.
    """
    from .home_knowledge import CurrentHome
    from .observations import ObservedBlock, ObservedObjects
    from .prerequisites import ProductionRule
    from .route_construction import RouteObstruction, TerrainChoice
    from .schema import ROUTE_REVIEW_GOAL
    from .walk import WalkDestination, WalkView

    def empty(*_args, **_kwargs):
        return ()

    requests = []
    for index, (walls, limit) in enumerate(((0, 2048), (6, 4096), (8, 6144))):
        food = SimpleNamespace(
            classify=INNATE["mock"].get,
            classified=lambda category: tuple(k for k, v in INNATE["mock"].items() if v == category),
            recent_experience=empty, retrieve=empty, retrieve_historical=empty,
            action_verification_candidates=empty, verification_candidates=empty, retrieve_questions=empty,
        )
        p = Perception(_id(600 + index), _id(610 + index))
        cap = Capability(p, food)
        cap.operations = frozenset(("MOVE", "DIG", "CRAFT", "TABLE_CRAFT", "EAT"))
        cap.question_enabled = True
        schema = Schema(cap.replace)
        cap.exploration = schema
        p.subscribe(schema.rules, schema.observe)
        scope = ("minecraft:overworld", 1)
        facts = (
            State("BodyHealth", 20), State("BodyHunger", 8 if not walls else 17),
            State("Threat", 0), State("Stationary", 1), State("HandReady", 1), State("NearbyReady", 1),
            State("PositionX", 0), State("PositionY", 64), State("PositionZ", 0),
            State("Inventory", 0, "bread"), State("Inventory", 0, "apple"),
            State("Inventory", 0, "wheat"),
        )
        blocks = tuple(
            ObservedBlock(x, y, z, "dirt" if i % 2 else "stone")
            for i, (x, y, z) in enumerate(
                (x, y, z) for x, z in ((1, 0), (0, 1), (-1, 0), (0, -1)) for y in (64, 65)
            ) if i < walls
        )
        route = RouteObstruction(scope, (0, 64, 0), 17) if walls else None
        choices = tuple(
            TerrainChoice("DIG", f"dig:{i + 1:032x}", row.key[:3], row.block, route)
            for i, row in enumerate(blocks)
        )
        rules = (ProductionRule("probe-bread", "TABLE_CRAFT", "bread", (("wheat", 3),)),)
        if walls:
            rules += tuple(ProductionRule(f"probe-{product}",
                                          "CRAFT" if product in {"oak_planks", "stick", "crafting_table"}
                                          else "TABLE_CRAFT", product, ingredients, count)
                           for product, ingredients, count in (
                               ("oak_planks", (("oak_log", 1),), 4),
                               ("stick", (("oak_planks", 2),), 4),
                               ("crafting_table", (("oak_planks", 4),), 1),
                               ("wooden_pickaxe", (("oak_planks", 3), ("stick", 2)), 1),
                               ("wooden_axe", (("oak_planks", 3), ("stick", 2)), 1),
                           ))
            facts += tuple(State("Inventory", n, item) for item, n in (
                ("oak_log", 2), ("oak_planks", 0), ("stick", 0), ("crafting_table", 0),
                ("wooden_pickaxe", 0), ("wooden_axe", 0), ("dirt", 1), ("stone", 0),
            ))
        if walls == 8:
            rules += tuple(ProductionRule(f"probe-{product}",
                                          "CRAFT" if product == "torch" else "TABLE_CRAFT",
                                          product, ingredients, count)
                           for product, ingredients, count in (
                               ("oak_door", (("oak_planks", 6),), 3),
                               ("chest", (("oak_planks", 8),), 1),
                               ("wooden_shovel", (("oak_planks", 1), ("stick", 2)), 1),
                               ("ladder", (("stick", 7),), 3),
                               ("oak_slab", (("oak_planks", 3),), 6),
                               ("oak_stairs", (("oak_planks", 6),), 4),
                               ("furnace", (("cobblestone", 8),), 1),
                               ("torch", (("coal", 1), ("stick", 1)), 4),
                           ))
            facts += tuple(State("Inventory", n, item) for item, n in (
                ("coal", 2), ("cobblestone", 4), ("oak_door", 0), ("chest", 0),
                ("wooden_shovel", 0), ("ladder", 0), ("oak_slab", 0), ("oak_stairs", 0),
                ("furnace", 0), ("torch", 0),
            ))
        if not walls:
            facts += (State("StepTarget", 17), State("StepOpen", 1), State("AtStep", 0))
        frame = Frame(
            p.self_id, p.session_id, 17, 1700000000000, facts,
            walk=WalkView("forward", route_only=True, origin_xz=(0., 0.), direction_xz=(0., 1.),
                          fixed_destinations=(WalkDestination(17, 0, 64, 4, "nearby", "home"),)) if not walls else None,
            current_home=CurrentHome(*scope,(0,64,4)) if not walls else None,
            observed_objects=ObservedObjects(*scope, (), (), adjacent_walls=blocks) if walls else
            ObservedObjects(*scope, (ObservedBlock(1, 64, 0, "grass_block"),), ()),
            route_obstruction=route, terrain_choices=choices, terrain_dig_refs=tuple(c.target for c in choices),
            gather_offers=tuple((c.operation, c.target) for c in choices),
            gather_kinds=tuple((c.target, c.block) for c in choices),
            production_rules=rules,
        )
        p.receive(frame)
        # Dense calibration also measures the optional historical analogy
        # envelope and its actual constrained QUESTION output contract.
        # Its contents are synthetic, never inserted into a Self or Memory.
        if walls == 8:
            def analogy(_scope, probes):
                if not probes:
                    return ()
                probe = probes[0]
                old = [probe.cell[0]+20, probe.cell[1], probe.cell[2]]
                return ((dict(record_id="probe-prior-measurement", verification_status="SUPPORTED",
                              epistemic_status="REMEMBERED",
                              evidence_scope="HISTORICAL_ANALOGY_CURRENT_OUTCOME_UNVERIFIED",
                              predicate=probe.predicate, operation=probe.operation, subject=probe.subject,
                              expected_outcome="SUCCESS", observed_outcome="SUCCESS",
                              observed_sequence=12, observed_at="2000-01-01T00:00:00+00:00",
                              action_cell=old, related_cell=list(probe.cell),
                              matched_condition="OPERATION_SUBJECT_AND_SCOPE"), probe),)
            food.action_analogy_candidates = analogy
        if walls:
            cap.refresh_route_construction()
            candidate = cap.curiosity_question(ROUTE_REVIEW_GOAL)
        else:
            cap.refresh_target_need()
            candidate = cap.question()
        state = SimpleNamespace(
            soul=Soul(("安全に探索し、足りない物を確かめたい。",
                       "Learn from current evidence and do not mistake an edit for a traversable route.",
                       "安全に帰れる道を確保したい。Check which observations support a possible next condition.")[index]),
            understanding=_notes(()), continuity=Continuity(),
        )
        context = Context(state, cap)
        ref = Ref(p.self_id, p.session_id, _id(620 + index), _id(630 + index))
        if candidate is None:
            raise ValueError("ordinary QUESTION calibration candidate unavailable")
        request = context.compile_question(candidate, ref, limit)
        if request is None or (walls and not request.action_refs):
            raise ValueError("ordinary QUESTION calibration context unavailable")
        requests.append(request)
        if not walls:
            # A distinct synthetic sample through the real Context. Never populate
            # a Self/Memory during calibration, and preserve all old probe inputs.
            food.knowledge_domain = "synthetic:1"
            food.retrieve_external_knowledge = lambda *_: (
                dict(record_id="probe-guide-1", source="Oracle", domain="synthetic:1",
                     text="Grain can make bread.",
                     condition="Same recipe.",
                     certainty="UNVERIFIED_CLAIM", verification="UNVERIFIED", epistemic_status="REMEMBERED",
                     subjects=["bread", "wheat"], prediction=dict(operation="TABLE_CRAFT", subject="bread",
                         predicate="ACTION_INVENTORY_DELTA", before=0, expected_delta=1, recipe_id="probe-bread")),
                dict(record_id="probe-guide-2", source="PlayerGuide", domain="synthetic:1",
                     text="パンについて聞いた。",
                     condition="現地で確認。",
                     certainty="UNVERIFIED_CLAIM", verification="UNVERIFIED", epistemic_status="REMEMBERED",
                     subjects=["bread"]),
            )
            guide_request = context.compile_question(candidate, Ref(p.self_id, p.session_id, _id(696), _id(697)), 4096)
            if guide_request is None or len(guide_request.external_knowledge_refs) != 2:
                raise ValueError("external knowledge calibration input unavailable")

    # Will has additional typed branches (purpose without a method, a
    # grounded condition plan, and revision/withdrawal of a presented Will).
    # Measure its actual QUESTION serializer, not a guessed token multiplier.
    from .long_goal import LongGoalCondition, LongGoalProposal
    from .schema import LONG_GOAL_REVIEW
    from .will import WILL_GOAL
    food = SimpleNamespace(
        classify=INNATE["mock"].get,
        classified=lambda category: tuple(k for k, v in INNATE["mock"].items() if v == category),
        recent_experience=empty, retrieve=empty, retrieve_historical=empty,
        action_verification_candidates=empty, verification_candidates=empty, retrieve_questions=empty,
    )
    p = Perception(_id(690), _id(691))
    cap = Capability(p, food)
    cap.operations = frozenset(("EAT", "CRAFT"))
    cap.question_enabled = True
    schema = Schema(cap.replace)
    cap.exploration = schema
    p.subscribe(schema.rules, schema.observe)
    state = SimpleNamespace(
        soul=Soul("経験したことから、これからの自分の目的を考えたい。"),
        understanding=_notes(("以前の経験を覚えているが、未来の目的の手段はまだ決まっていない。",)),
        continuity=Continuity(),
    )
    for sequence, hunger in enumerate((20, 10, 20, 10, 20), 20):
        p.receive(Frame(p.self_id, p.session_id, sequence, 1700000000000+sequence,
                        (State("BodyHealth", 20), State("BodyHunger", hunger), State("Threat", 0),
                         State("Stationary", 1), State("HandReady", 1), State("NearbyReady", 1),
                         State("Inventory", 2, "oak_log"), State("Inventory", 0, "oak_planks")),
                        observed_objects=ObservedObjects("minecraft:overworld", 1,
                                                         (ObservedBlock(1, 64, 0, "oak_log"),), ()),
                        production_rules=(ProductionRule("probe-planks", "CRAFT", "oak_planks",
                                                         (("oak_log", 1),), 4),)))
        cap.note_motive_frame(p.body_frame)
    context = Context(state, cap)
    candidate = cap.curiosity_question(WILL_GOAL)
    if candidate is None:
        raise ValueError("Will QUESTION calibration candidate unavailable")
    request = context.compile_question(candidate, Ref(p.self_id,p.session_id,_id(692),_id(693)), 4096)
    if request is None or not request.will_enabled:
        raise ValueError("Will QUESTION calibration input unavailable")
    requests.append(request)
    plan_id = cap.long_goals.accept(LongGoalProposal(
        "将来の生活を安定させたい", (), reason="空腹を繰り返した", importance="MID", will_mode="PURPOSE"),
        cap.long_goal_scope())
    if not plan_id or not cap.long_goals.reconsider(plan_id):
        raise ValueError("Will review calibration purpose unavailable")
    completed_id = cap.long_goals.accept(LongGoalProposal(
        "木材を確保したい", (LongGoalCondition("inventory", "oak_log", 2),),
        reason="木材の確保が自分の役に立つと考えた", importance="LOW", will_mode="PLAN"),
        cap.long_goal_scope())
    if not completed_id:
        raise ValueError("Will completion calibration plan unavailable")
    cap.finish_question(candidate)
    # Structured review can include attributed external knowledge too. A
    # separate structured timing/char calibration on only the former tiny
    # Will examples would exclude the actual related-knowledge envelope.
    # Keep the first sample short; measure an ordinary richer review packet
    # through the same compiler, without increasing the probe count or
    # reading from a live Self or importing anything into Memory.
    from dataclasses import replace

    old = p.body_frame
    richer_inventory = tuple(State("Inventory", count, subject) for count, subject in (
        (2, "birch_log"), (0, "birch_planks"), (0, "stick"), (0, "crafting_table"),
        (2, "coal"), (0, "torch"), (2, "red_mushroom"), (2, "brown_mushroom"),
        (0, "bowl"), (0, "mushroom_stew"), (0, "wooden_pickaxe"),
        (0, "wooden_axe"), (0, "wooden_sword"), (0, "wooden_shovel"), (0, "chest"),
    ))
    richer_rules = tuple(ProductionRule("probe-" + product, "CRAFT", product, ingredients, produced)
                         for product, ingredients, produced in (
                             ("birch_planks", (("birch_log", 1),), 4),
                             ("stick", (("oak_planks", 2),), 4),
                             ("crafting_table", (("oak_planks", 4),), 1),
                             ("torch", (("coal", 1), ("stick", 1)), 4),
                             ("bowl", (("oak_planks", 3),), 4),
                             ("mushroom_stew", (("bowl", 1), ("red_mushroom", 1), ("brown_mushroom", 1)), 1),
                         ))
    # The richer review also retains ordinary workbench prerequisites from
    # the Body catalogue. No open menu or physical TABLE_CRAFT is invented.
    richer_rules += tuple(ProductionRule("probe-" + product, "TABLE_CRAFT", product, ingredients)
                          for product, ingredients in (
                              ("wooden_pickaxe", (("oak_planks", 3), ("stick", 2))),
                              ("wooden_axe", (("oak_planks", 3), ("stick", 2))),
                              ("wooden_sword", (("oak_planks", 2), ("stick", 1))),
                              ("wooden_shovel", (("oak_planks", 1), ("stick", 2))),
                              ("chest", (("oak_planks", 8),)),
                          ))
    cap.operations |= {"TABLE_CRAFT"}
    richer = replace(old, sequence=old.sequence+1, observed_at=old.observed_at+1,
                     percepts=(*old.percepts, *richer_inventory, State("CraftReady", 1),
                               State("CraftReady", 1, "oak_planks"), State("CraftReady", 1, "birch_planks")),
                     production_rules=(replace(old.production_rules[0], rule_id="craft:oak_planks"), *richer_rules))
    if not p.receive(richer):
        raise ValueError("structured review calibration observation unavailable")
    cap.note_motive_frame(richer)
    food.knowledge_domain = "synthetic:1"
    food.retrieve_external_knowledge = lambda *_: (
        dict(record_id="probe-review-guide-1", source="Oracle", domain="synthetic:1",
             text="Timber may help make tools.",
             condition="Same observed recipe.",
             certainty="UNVERIFIED_CLAIM", verification="UNVERIFIED", epistemic_status="REMEMBERED",
             subjects=["oak_planks", "oak_log"], prediction=dict(operation="CRAFT", subject="oak_planks",
                     predicate="ACTION_INVENTORY_DELTA", before=0, expected_delta=4, recipe_id="craft:oak_planks")),
        dict(record_id="probe-review-guide-2", source="PlayerGuide", domain="synthetic:1",
             text="木を確かめる。",
             condition="現地で確認。", certainty="UNVERIFIED_CLAIM",
             verification="UNVERIFIED", epistemic_status="REMEMBERED", subjects=["oak_log"]),
    )
    cap.refresh_long_goals()
    review = cap.curiosity_question(LONG_GOAL_REVIEW)
    if review is None:
        raise ValueError("Will review calibration candidate unavailable")
    request = context.compile_question(review, Ref(p.self_id,p.session_id,_id(694),_id(695)), 6144)
    if (request is None or request.will_plan_ids != (plan_id, completed_id)
            or request.will_complete_ids != (completed_id,)
            or not request.external_knowledge_refs
            or not any(row.get("matching_test_refs") for row in json.loads(request.prompt)["external_knowledge"])):
        raise ValueError("Will review calibration input unavailable")
    requests.append(request)
    requests.append(guide_request)
    return tuple(requests)


def move_intent_calibration_inputs():
    """Two appended measured cases: read-only MOVE intent and route review.

    Both samples use the ordinary Context and the same scoped local
    observation. A direction without a physical grant is intentionally not
    turned into one for calibration.
    """
    from .area_exploration import AREA_GOAL
    from .observations import ObservedBlock, ObservedObjects
    from .route_construction import RouteObstruction
    from .schema import ROUTE_REVIEW_GOAL
    from .walk import MoveIntentDirection

    def empty(*_args, **_kwargs):
        return ()

    food = SimpleNamespace(
        classify=INNATE["mock"].get,
        classified=lambda category: tuple(k for k, v in INNATE["mock"].items() if v == category),
        recent_experience=empty, retrieve=empty, retrieve_historical=empty,
        action_verification_candidates=empty, verification_candidates=empty, retrieve_questions=empty,
    )
    p = Perception(_id(700), _id(701))
    cap = Capability(p, food, explore_regions=True, frontier_supported=True)
    cap.operations = frozenset({"MOVE"})
    cap.move_intent_supported = True
    cap.question_enabled = True
    schema = Schema(cap.replace, frontier=True)
    cap.exploration = schema
    p.subscribe(schema.rules, schema.observe)
    scope = ("minecraft:overworld", 1)
    directions = (
        MoveIntentDirection("forward", (0., 1.), "UNKNOWN", "TERRAIN_UNKNOWN", "a"*64),
        MoveIntentDirection("left", (-1., 0.), "UNKNOWN", "MODEL_UNSUPPORTED", "b"*64),
        MoveIntentDirection("right", (1., 0.), "UNKNOWN", "PLAN_NO_PROGRESS", "c"*64),
        MoveIntentDirection("back", (0., -1.), "BLOCKED", "SUPPORT", "d"*64),
    )
    route = RouteObstruction(scope, (0, 64, 0), 17, reason="ROUTE_UNKNOWN",
                             next_walk="UNKNOWN", directions=directions)
    frame = Frame(
        p.self_id, p.session_id, 17, 1700000000000,
        (State("BodyHealth", 20), State("BodyHunger", 20), State("Threat", 0),
         State("Stationary", 1), State("HandReady", 1), State("NearbyReady", 1),
         State("PositionX", 0), State("PositionY", 64), State("PositionZ", 0),
         State("Inventory", 2, "bread"), State("StepOpen", None),
         State("StepTarget", None), State("AtStep", None)),
        observed_objects=ObservedObjects(*scope, (ObservedBlock(0, 63, 0, "stone"),), ()),
        nearby_subjects=(), nearby_subjects_complete=True, nearby_subjects_range=16.,
        subject_origin=(.5, 64., .5), subject_scope=scope,
        route_obstruction=route, move_intent_directions=directions,
    )
    p.receive(frame)
    cap.refresh_area()
    cap.refresh_route_construction()
    context = Context(SimpleNamespace(
        soul=Soul("Explore gently. Observe the route before moving."),
        understanding=_notes(()), continuity=Continuity(),
    ), cap)
    compiled = context.compile(4096)
    if compiled is None:
        raise ValueError("MOVE intent SELECT calibration context unavailable")
    prompt, options, _ = compiled
    offers = [c for c in options.values() if c is not None and c.move_intent is not None]
    if (not offers or any(c.goal_id != AREA_GOAL or c.move_intent.status != "UNKNOWN" for c in offers)):
        raise ValueError("MOVE intent SELECT calibration lacks a read-only direction")
    candidate = cap.curiosity_question(ROUTE_REVIEW_GOAL)
    if candidate is None:
        raise ValueError("direction uncertainty QUESTION calibration candidate unavailable")
    request = context.compile_question(candidate, Ref(p.self_id, p.session_id, _id(702), _id(703)), 4096)
    if request is None or request.structured_output or request.action_refs:
        raise ValueError("direction uncertainty QUESTION calibration input unavailable")
    return (prompt, tuple(options)), request



def dream_cue_calibration_input():
    """Append one ordinary DREAM context; preserve all prior seventeen probes."""
    from .decision import Candidate, Goal, Skill
    from .dream_experience import DreamExperience

    self_id, session = _id(800), _id(801)
    experience = DreamExperience(
        f"{_id(802)}:{_id(803)}", "EAT", "EAT", "SUCCESS", "OBSERVED_CONSUMPTION",
        "2026-12-01T00:00:00+00:00", "PAST_SESSION_CURRENT_WORLD_BODY_UNKNOWN",
        session, target=(("item", "bread"),),
        facts=(("hunger_before", 12), ("hunger_after", 16)),
        observed_level="minecraft:overworld",
    )
    owner = SimpleNamespace(self_id=self_id, session_id=session, body_epoch=1, body_sequence=5)
    state = SimpleNamespace(generation=2, understanding=_notes(()),
                            soul=Soul("わたしは経験を慎重に振り返る。"))
    goal = Goal("recovery:RECOVER:self", .4, "回復したい", 4)
    candidate = Candidate(Skill("DREAM", "THINK", "Resting", "rest:4", profile="THINK"),
                          goal.goal_id, goal.strength)
    cap = SimpleNamespace(perception=owner, memory=SimpleNamespace(dream_candidates=lambda *_: (experience,)),
                          goals={goal.goal_id: goal}, rest_opening=4, dream=lambda: candidate,
                          current=lambda: {"health": 12, "stationary": 1, "resting": 1})
    request = Context(state, cap).compile_dream(candidate, Ref(self_id, session, _id(804), _id(805)), 4096)
    if request is None or len(request.experience_refs) != 1:
        raise ValueError("ordinary DREAM cue calibration context unavailable")
    return request


def viewer_claim_calibration_input(*, recall=False):
    """A synthetic accepted self-report on the actual minimum TALK path."""
    from .dialogue_memory import DialogueFact
    from .disclosure import SharedContext
    from .talk import Audience, TalkTarget, Topic

    p = Perception(_id(910), _id(911))
    report = DialogueFact("synthetic", "viewer", "名前", "ミナ", 1, "FRESH", True,
                          "訂正後の名前はミナ。", "2026-12-01T00:00:00.000000+00:00")
    memory = SimpleNamespace(dialogue_facts=lambda *_a, **_k: (report,)) if recall else SimpleNamespace()
    cap = Capability(p, memory)
    cap.operations = frozenset({"CHAT"})
    soul = Soul("わたしは試験用のSelf。視聴者の情報と自分の情報を区別する。")
    state = SimpleNamespace(self_id=p.self_id, soul=soul, continuity=Continuity(),
                            understanding=Understanding.initial(()))
    speech = Speech(1, "前に教えたわたしの名前、覚えている？" if recall else "わたしの名前はミナだよ。",
                    "viewer", "synthetic")
    p.receive(Frame(p.self_id, p.session_id, 1, 1700000000000,
                    (State("InterfaceReady", 1),), (speech,)))
    state.continuity.record(p.session_id, "SPEECH_CONTACT_OBSERVED", "Perception",
                            dict(target=speech.speaker, route=speech.route, speech_sequence=1,
                                 frame_sequence=1, response_to=None, text=speech.text,
                                 relationship=True, reaction=None))
    target = TalkTarget(Topic.observed(speech.words), Audience("INDIVIDUAL", ("viewer",)), speech.route)
    binding = SpeechBinding(p.session_id, speech, target)
    context = Context(state, cap, disclosure=SharedContext(p.self_id, soul.version,
                                                           relationship_scope=speech.route))
    request = context.compile_reply(binding, Ref(p.self_id, p.session_id, _id(912), _id(913)),
                                    4096, minimum=True, talk_remaining=1)
    if request is None or not request.dialogue_claim_enabled or recall and request.viewer_facts != (report,):
        raise ValueError("ordinary TALK viewer source calibration unavailable")
    return request


def viewer_dream_calibration_input(*, recover=False):
    """Measure the actual isolated DREAM viewer/source protocol."""
    from .decision import Candidate, Goal, Skill
    from .dialogue_memory import DialogueClaim, DreamDialogue

    self_id, session = _id(920), _id(921)
    report = DialogueClaim("趣味", "ボルダリング", "わたしの趣味はボルダリングだよ。")
    dialogue = DreamDialogue(f"{_id(922)}:{_id(923)}", session, "a"*64, report.quote, None if recover else report)
    owner = SimpleNamespace(self_id=self_id, session_id=session, body_epoch=1, body_sequence=5)
    state = SimpleNamespace(generation=2, understanding=_notes(()),
                            soul=Soul("わたしは視聴者の情報と自分の情報を区別する。"))
    goal = Goal("recovery:RECOVER:self", .4, "回復したい", 4)
    candidate = Candidate(Skill("DREAM", "THINK", "Resting", "rest:4", profile="THINK"),
                          goal.goal_id, goal.strength)
    cap = SimpleNamespace(perception=owner, memory=SimpleNamespace(dream_dialogue_candidates=lambda *_: (dialogue,)),
                          goals={goal.goal_id: goal}, rest_opening=4, dream=lambda: candidate,
                          current=lambda: {"health": 12, "stationary": 1, "resting": 1})
    request = Context(state, cap).compile_dream(candidate, Ref(self_id, session, _id(924), _id(925)), 4096)
    if request is None or request.dialogue_ref != dialogue:
        raise ValueError("ordinary DREAM viewer source calibration unavailable")
    return request
