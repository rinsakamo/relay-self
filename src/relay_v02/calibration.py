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
