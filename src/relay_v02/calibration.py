"""CB02–04: deterministic synthetic cases through the ordinary Context serializer.

No directory, Self, live memory, World, previous prompt or backend is taken as input.
These are size samples, not a benchmark of action quality or a simulated model.
"""

from hashlib import sha256
from types import SimpleNamespace
from uuid import UUID

from .chat import Speech, SpeechBinding
from .decision import Capability, Context, Schema
from .memory import INNATE
from .perception import Frame, Perception, State
from .plugins import Ref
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
    schema = Schema(cap.replace)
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
    frame = Frame(p.self_id, p.session_id, 17, 1700000000000, facts, speech)
    p.receive(frame)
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


def calibration_inputs():
    cases = (
        _case(0, "仲間のことも気にしながら、元気に過ごしたい。", None),
        _case(1, "Help your teammates. Be honest when you are unsure.", "一緒に帰れる？"),
        _case(
            2,
            "仲間との約束を大切にする。Remember the difference between a report and a sighting.",
            "Can you still see the bridge, or should we wait by the farm until morning?",
        ),
    )
    return tuple(s for s, _ in cases), tuple(t for _, group in cases for t in group)


def question_calibration_inputs():
    """Measure ordinary QUESTION's real Context and strict response contract.

    One short missing-resource query and two progressively denser observed
    route reviews. All observations, references and stock are synthetic; no
    live Memory, Self, file, World or previous request supplies a premise.
    """
    from .decision import ROUTE_REVIEW_GOAL
    from .observations import ObservedBlock, ObservedObjects
    from .prerequisites import ProductionRule
    from .route_construction import RouteObstruction, TerrainChoice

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
        frame = Frame(
            p.self_id, p.session_id, 17, 1700000000000, facts,
            observed_objects=ObservedObjects(*scope, (), (), adjacent_walls=blocks) if walls else
            ObservedObjects(*scope, (ObservedBlock(1, 64, 0, "grass_block"),), ()),
            route_obstruction=route, terrain_choices=choices, terrain_dig_refs=tuple(c.target for c in choices),
            gather_offers=tuple((c.operation, c.target) for c in choices),
            gather_kinds=tuple((c.target, c.block) for c in choices),
            production_rules=rules,
        )
        p.receive(frame)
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
    return tuple(requests)
