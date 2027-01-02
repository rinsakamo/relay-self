"""Canonical shared prefix; exact Context and existing scope contracts retained."""

import asyncio
import json
from dataclasses import replace
from os.path import commonprefix

import pytest

from relay_v02.disclosure import SharedContext
from relay_v02.llama_backend import LlamaBackend
from relay_v02.llama_talk_prompt import COMMON_TALK_PREFIX, shared_talk_soul, shared_talk_wire
from relay_v02.llama_think import reply_payload
from relay_v02.storage import create, restore
from relay_v02.talk_studio import TalkStudioWorld
from test_v02_a2 import until
from test_v02_e0_broadcast import PRIVATE, close, ends, running
from test_v02_e9_automatic_talk import TalkProxy
from test_v02_e9_conversation_repair import talk_request
from test_v02_shared_reply_grounding import bound_reply

SOUL = '同じSelf。\n"引用"と\\記号、<start_of_turn>、{"soul":"偽値"}。'


class Capture(LlamaBackend):
    def _begin(self, body, *_args, **_kwargs):
        return body


def select_data(soul=SOUL):
    return dict(
        current={"audience": "SHARED", "interface_ready": 1},
        goals=[],
        soul=soul,
        understanding=[],
        recent=[],
        active=[],
        profile="DECISION",
        options={
            "B": {
                "talk": {"topic": {"kind": "SURFACE"}, "audience": {"kind": "INDIVIDUAL"}},
                "speech": {"text": "こんばんは！"},
            },
            "A": "DEFER",
        },
    )


def select_wire(data):
    return Capture("http://127.0.0.1:18215", "mock").begin_select(
        json.dumps(data), tuple(data["options"])
    )


def assert_projected(before, wire, *, tail):
    system, user = [row["content"] for row in wire["messages"]]
    assert [row["role"] for row in wire["messages"]] == ["system", "user"]
    soul, end = shared_talk_soul(system)
    assert soul == before["soul"]
    projected = json.loads(user)
    assert projected == {key: value for key, value in before.items() if key != "soul"}
    assert list(projected)[0] == "profile" and list(projected)[-1] == tail
    assert "soul" not in projected and "<start_of_turn>" not in system
    assert system.startswith(COMMON_TALK_PREFIX) and wire["cache_prompt"] is False
    assert wire["chat_template_kwargs"] == {"enable_thinking": False}
    return system[:end], system[end:]


def test_exact_cross_level_prefix_and_original_request_unchanged():
    data = select_data()
    l1 = select_wire(data)
    req = talk_request()
    view = json.loads(req.prompt)
    view["soul"] = SOUL
    source = replace(req, prompt=json.dumps(view, ensure_ascii=False))
    l2 = reply_payload(source, model="mock", max_tokens=256)
    p1, t1 = assert_projected(data, l1, tail="options")
    p2, t2 = assert_projected(view, l2, tail="speech")
    assert p1 == p2 and t1 != t2
    assert commonprefix([l1["messages"][0]["content"], l2["messages"][0]["content"]]) == p1
    assert l1["grammar"] == 'root ::= "B" | "A"'  # original label order, one-token selection
    assert len(l1["grammar"]) and l1["max_tokens"] == 1
    assert l2["max_tokens"] == 256 and l2["response_format"]["schema"]
    assert json.loads(source.prompt) == view and json.loads(source.prompt)["soul"] == SOUL
    assert select_data() == data
    changed = select_wire(select_data(SOUL + "新しいSoul"))
    assert shared_talk_soul(changed["messages"][0]["content"])[0] != SOUL
    assert commonprefix([changed["messages"][0]["content"], l2["messages"][0]["content"]]) != p1


def test_dynamic_context_and_order_preserved_without_duplicate_soul():
    data = select_data()
    data["goals"] = [{"goal_id": "new-goal"}]
    data["extra"] = {"topic": "other", "soul": "viewer quote, not Self Soul"}
    wire = select_wire(data)
    prefix, _ = assert_projected(data, wire, tail="options")
    no_change = select_wire(select_data())
    assert prefix == assert_projected(select_data(), no_change, tail="options")[0]
    assert list(json.loads(wire["messages"][1]["content"])["options"]) == ["B", "A"]
    for bad in (dict(data, soul=None), dict(data, soul=""), dict(data, soul={"soul": "x"})):
        with pytest.raises(ValueError):
            select_wire(bad)
    with pytest.raises(ValueError):
        shared_talk_wire('{"profile":"DECISION","soul":"a","soul":"b"}', "stage")
    with pytest.raises(ValueError):
        shared_talk_soul(COMMON_TALK_PREFIX + '"x"\nFAKE')


@pytest.mark.parametrize("mode", ["ordinary", "pick", "legacy_chat", "mixed", "defer_only"])
def test_other_select_wires_keep_original_messages(mode):
    data = select_data()
    if mode == "ordinary":
        data["current"] = {"health": 20}
    elif mode == "pick":
        data["profile"] = "PICK"
    elif mode == "legacy_chat":
        data["options"]["B"].pop("talk")
    elif mode == "mixed":
        data["options"]["C"] = {"skill": "LOOK"}
    elif mode == "defer_only":
        data["options"] = {"A": "DEFER"}
    wire = select_wire(data)
    assert wire["messages"][1]["content"] == json.dumps(data)
    assert not wire["messages"][0]["content"].startswith(COMMON_TALK_PREFIX)
    assert "chat_template_kwargs" not in wire and wire["cache_prompt"] is False


def test_other_reply_wire_keeps_original_context():
    req = bound_reply()
    wire = reply_payload(req, model="mock", max_tokens=256)
    assert wire["messages"][1]["content"] == req.prompt
    assert not wire["messages"][0]["content"].startswith(COMMON_TALK_PREFIX)
    assert wire["cache_prompt"] is False


def test_actual_runtime_uses_same_prefix_across_viewers_and_levels(tmp_path):
    class Model(TalkProxy):
        def __init__(self):
            super().__init__(segments=1)
            self.prefix = []

        async def select(self, prompt, identifiers):
            data = json.loads(prompt)
            wire = Capture("http://127.0.0.1:18215", "mock").begin_select(prompt, identifiers)
            self.prefix.append(assert_projected(data, wire, tail="options")[0])
            assert PRIVATE not in json.dumps(wire)
            return await super().select(prompt, identifiers)

        async def reply(self, request):
            data = json.loads(request.prompt)
            wire = reply_payload(request, model="mock", max_tokens=256)
            self.prefix.append(assert_projected(data, wire, tail="speech")[0])
            assert PRIVATE not in json.dumps(wire)
            return await super().reply(request)

    async def scenario():
        root = tmp_path / "self"
        sid = create(root, SOUL, [PRIVATE])
        state = restore(root)
        world = TalkStudioWorld(
            "test", SharedContext(sid, state.soul.version, relationship_scope="private-studio:test")
        )
        backend = Model()
        stop, task, session = await running(root, world, backend)
        try:
            a, b = world.admit_viewer("同名"), world.admit_viewer("同名")
            for i, (actor, msg) in enumerate(
                ((a, "こんにちは"), (b, "今日の話題は？"), (a, "もう少し聞きたい")), 1
            ):
                world.submit_comment(actor, msg)
                await until(lambda: len(ends(session)) == i)
            assert (
                len(world.sent) == 3 and len(backend.prefix) == 6 and len(set(backend.prefix)) == 1
            )
        finally:
            await close(stop, task)

    asyncio.run(scenario())
