"""One persisted Self, two World Body interfaces, one ownership boundary."""
import asyncio
import json
from dataclasses import replace

import pytest

from relay_v02 import cli
from relay_v02.calibration import move_intent_calibration_inputs
from relay_v02.disclosure import SharedContext
from relay_v02.llama_backend import BUILD, SWA_FIXED_BUILD
from relay_v02.llama_prompt import decode_soul_prefix
from relay_v02.memory import memory
from relay_v02.runtime import start
from relay_v02.storage import create, restore
from relay_v02.talk_studio import TalkStudioWorld
from test_v02_a2 import until
from test_v02_e0_broadcast import PRIVATE, Proxy, ScopedSurvival, close, ends, first_world, running
from test_v02_e9_automatic_talk import TalkProxy
from test_v02_e9_conversation_repair import talk_request
from test_v02_e9_recall_runtime import label_record, say
from test_v02_e11_talk_prefix import Capture, select_data

SOUL = "わたしはリルム。人の役に立ちたいな。"


@pytest.mark.parametrize("share_experience", [False, True])
def test_observed_gameplay_private_talk_save_and_return_to_minecraft(tmp_path, share_experience):
    raw = "わたしの名前はナギだよ。"
    name = "ナギ"
    next_turn = "前にパンを食べたことある？"
    note = "ゲームでのパンの体験を尋ねた"

    class StudioBackend(TalkProxy):
        async def select(self, prompt, identifiers):
            data = json.loads(prompt)
            assert data["current"] == {"audience": "SHARED", "interface_ready": 1}
            assert data["soul"] == SOUL and not data["recent"]
            assert all(option == "DEFER" or option["skill"]["operation"] == "CHAT"
                       for option in data["options"].values())
            return await super().select(prompt, identifiers)

        async def reply(self, request):
            self.replies.append(request)
            data = json.loads(request.prompt)
            assert data["soul"] == SOUL and PRIVATE not in request.prompt
            assert data["current"] == {"audience": "SHARED", "interface_ready": 1}
            if request.binding.speech.text == raw:
                assert not request.recent_dialogue
                doc = json.loads(say(request, "よろしくね。", claim={
                    "attribute": "名前", "value": name, "quote": raw,
                }))
                doc["recent"] = {"heard": None, "replied": "視聴者に挨拶"}
            else:
                assert data["speech"]["quote"] == next_turn
                assert data["viewer_facts"][0]["value"] == name
                assert "quote" not in data["viewer_facts"][0]
                assert data["recent_dialogue"][0]["reply"]["meanings"] == [
                    {"segment": 1, "text": "視聴者に挨拶"},
                ]
                assert raw not in request.prompt
                assert data["dialogue_evidence"]["quote"] == "よろしくね。"
                assert data["dialogue_evidence"]["authority"] == "WORDS_SAID_ONLY"
                supplied = data.get("shared_experience", ())
                assert bool(supplied) == share_experience
                recalled = data["shared_knowledge"]
                assert recalled and recalled[0]["source"] == "PlayerGuide"
                assert recalled[0]["verification"] == "UNVERIFIED"
                if share_experience:
                    row, = supplied
                    assert row["subject"] == {"item": "bread"} and row["skill"] == "EAT"
                    assert row["temporal_scope"] == "HISTORICAL"
                    assert row["observed_level"] == "minecraft:overworld"
                    assert row["epistemic_status"] == "REMEMBERED"
                    doc = json.loads(say(request, "前にパンを食べたよ。", basis="OBSERVED",
                                         refs=(row["ref"],)))
                else:
                    doc = json.loads(say(request, "食べたかは、今は分からないな。"))
                doc["recent"] = {"heard": note, "replied": "確認できる範囲で返事をした"}
            return json.dumps(doc, ensure_ascii=False)

    async def scenario():
        root = tmp_path / "self"
        sid = create(root, SOUL, [PRIVATE])
        origin = await first_world(root)
        before = restore(root)
        knowledge = label_record(root, sid)
        grant = SharedContext(
            sid, before.soul.version, (origin,) if share_experience else (),
            relationship_scope="private-studio:test",
            knowledge_refs=(knowledge,), experience_context=True,
        )
        body = TalkStudioWorld("test", grant, max_segments=1)
        model = StudioBackend(segments=1)
        stop, task, studio = await running(root, body, model)
        try:
            assert studio.individual.self_id == sid and studio.individual.soul == before.soul
            assert studio.supported_operations == frozenset({"CHAT"})
            assert studio.perception.get("BodyHunger").state.value is None
            with pytest.raises(ValueError, match="locked"):
                await start(root, Proxy(), ScopedSurvival(), asyncio.Event(), lambda _: None)
            viewer = body.admit_viewer("視聴者")
            body.submit_comment(viewer, raw)
            await until(lambda: len(ends(studio)) == 1)
            assert ends(studio)[0]["payload"]["dialogue_claim"] == "ACCEPTED"
            body.submit_comment(viewer, next_turn, response_to=body.sent[0].ref.request_id)
            await until(lambda: len(ends(studio)) == 2)
            assert len(model.selects) == len(model.replies) == len(body.sent) == 2
            assert ends(studio)[1]["payload"]["dialogue_recent"]["heard"] == note
            assert body.sent[1].text == ("前にパンを食べたよ。" if share_experience
                                        else "食べたかは、今は分からないな。")
        finally:
            await close(stop, task)

        after = restore(root)
        assert after.self_id == sid and after.soul == before.soul
        assert after.understanding.export() == before.understanding.export()
        assert after.long_goals.view() == before.long_goals.view()
        with memory(root, sid) as db:
            assert db.inspect(":".join(origin))["kind"] == "EXPERIENCE"
            assert db.inspect(knowledge)["kind"] == "KNOWLEDGE"
        returned, choice = ScopedSurvival(), Proxy()
        stop, task, mc = await running(root, returned, choice)
        try:
            assert len({origin[0], studio.session_id, mc.session_id}) == 3
            assert mc.individual.soul == before.soul
            assert mc.supported_operations == frozenset({"EAT", "REST"})
            assert mc.perception.get("InterfaceReady").state.value is None
            assert (await body.send_chat(model.replies[0].binding, "late", body.sent[0].ref)).status == "REJECTED"
            await until(lambda: bool(ends(mc)))
            assert ends(mc)[0]["payload"]["skill_id"] == "EAT" and returned.bread == 0
            assert choice.selects[0]["recent"][0]["payload"]["operation"] == "EAT"
            assert all(name not in json.dumps(data, ensure_ascii=False)
                       and next_turn not in json.dumps(data, ensure_ascii=False)
                       and note not in json.dumps(data, ensure_ascii=False) for data in choice.selects)
        finally:
            await close(stop, task)

    asyncio.run(scenario())


def test_one_attested_swa_contract_for_physical_and_talk_wires():
    mc, question = move_intent_calibration_inputs()
    mc_context = dict(json.loads(mc[0]), soul=SOUL)
    question_context = dict(json.loads(question.prompt), soul=SOUL)
    talk_context = select_data(SOUL)
    talk = talk_request()
    reply_context = dict(json.loads(talk.prompt), soul=SOUL)
    def json_text(data):
        return json.dumps(data, ensure_ascii=False)

    def wires(cache):
        backend = Capture("http://127.0.0.1:1", "fixture", engine_build=SWA_FIXED_BUILD,
                          cache_prompt=cache)
        return (
            backend.begin_select(json_text(mc_context), mc[1]),
            backend.begin_question(replace(question, prompt=json_text(question_context))),
            backend.begin_select(json_text(talk_context), tuple(talk_context["options"])),
            backend.begin_reply(replace(talk, prompt=json_text(reply_context))),
        )

    prefix, stages = [], []
    for original, off, on in zip((mc_context, question_context, talk_context, reply_context),
                                  wires(False), wires(True), strict=True):
        assert dict(off, cache_prompt=True) == on
        system, user = (msg["content"] for msg in on["messages"])
        soul, offset = decode_soul_prefix(system)
        assert soul == original["soul"]
        assert json.loads(user) == {key: value for key, value in original.items() if key != "soul"}
        assert on["chat_template_kwargs"] == {"enable_thinking": False}
        assert on["reasoning_effort"] == "none"
        prefix.append(system[:offset])
        stages.append(system[offset:])
    assert len(set(prefix)) == 1
    assert len(set(stages)) == 4
    assert all("never disclose unshared memories" in stage for stage in stages[2:])


def test_toml_legacy_cache_key_alias_is_one_way_and_conflicts_fail(tmp_path):
    path = tmp_path / "relay.toml"
    text = (
        'directory="self"\nbackend="llama_cpp"\nworld="mock_survival"\n'
        '[llama_cpp]\nendpoint="http://127.0.0.1:1"\nmodel="fixture"\n'
    )
    for key in ("expected_build", "engine_build"):
        path.write_text(text + f'{key}="{BUILD}"\ncache_prompt=false\n')
        backend = cli.config(path, False)[-3]
        assert backend.engine_build == BUILD and not backend.cache_prompt
    path.write_text(text + f'engine_build="{BUILD}"\nexpected_build="{SWA_FIXED_BUILD}"\n')
    with pytest.raises(ValueError, match="set only"):
        cli.config(path, False)
    path.write_text(text + f'expected_build="{SWA_FIXED_BUILD}"\ncache_prompt=true\n')
    with pytest.raises(ValueError, match="measured profile"):
        cli.config(path, False)
