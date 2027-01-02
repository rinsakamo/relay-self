"""A single Self's intentions use current physical or delivery witnesses."""
import asyncio
import json

from relay_v02.goal_conditions import TalkDeliveryCondition
from relay_v02.long_goal import LongGoalBook, LongGoalCondition, LongGoalProposal
from relay_v02.plugins import MockInference
from relay_v02.schema import LONG_GOAL_REVIEW
from relay_v02.storage import restore
from relay_v02.will import WILL_GOAL
from test_v02_a2 import until
from test_v02_e0_broadcast import close, ends, running
from test_v02_e9_automatic_talk import TalkProxy, make_world
from test_v02_will_schema import wire


def propose(purpose, conditions=(), identifier=None):
    return LongGoalProposal(purpose, conditions, replace_id=identifier,
                            reason="体験を伝えたい", importance="HIGH",
                            will_mode="PLAN" if conditions else "PURPOSE")


def test_studio_runtime_real_candidate_actual_delivery_intention_and_restore(tmp_path):
    class Model(TalkProxy):
        def __init__(self):
            super().__init__(segments=2)
            self.questions = []
            self.plan_sent = False
        async def select(self, prompt, identifiers):
            data = json.loads(prompt)
            self.selects.append(data)
            options = {k:r for k,r in data["options"].items() if r != "DEFER"}
            for wanted in (WILL_GOAL, LONG_GOAL_REVIEW):
                for k,row in options.items():
                    if row["goal_id"] == wanted:
                        return k
            for k,row in options.items():
                if row["skill"]["operation"] == "CHAT":
                    return k
            return next(k for k,v in data["options"].items() if v=="DEFER")
        def begin_question(self, request, *, admit, max_tokens=None):
            async def think():
                if not admit():
                    return ""
                self.questions.append(request)
                if request.goal_id == WILL_GOAL:
                    return wire("冒険を伝えたい")
                assert request.goal_id == LONG_GOAL_REVIEW
                if request.long_goal_options and not self.plan_sent:
                    self.plan_sent = True
                    alias = next(a for a,c in request.long_goal_options if c.kind=="talk_sent")
                    return wire("冒険を伝えたい","PLAN",importance="HIGH",
                                steps=({"ref":alias},{"ref":alias}),
                                replacement=request.will_plan_ids[0])
                return json.dumps(dict(result={"question":"今は続けよう","hypotheses":[],
                                               "intent":{"kind":"REFLECT"}}))
            return MockInference(asyncio.create_task(think()))
    async def scenario():
        root = tmp_path/"self"
        _, body = make_world(root, max_segments=2)
        model = Model()
        stop, task, session = await running(root,body,model)
        try:
            cap = session.execution.capability
            viewer = body.admit_viewer("視聴者")
            for i in range(4):
                body.submit_comment(viewer,"いっしょに冒険しよう？")
                await until(lambda: len(body.sent) >= (i+1)*2)
            await until(lambda: bool(cap.long_goals.view()))
            initial, = cap.long_goals.view()
            assert initial["state"] == "PURPOSE_ONLY"
            assert len(model.questions) == 1
            # New, actually qualified topic opens one ordinary review; it is
            # not proof of its later delivery.
            body.submit_comment(viewer, "土について話そう？")
            await until(lambda: model.plan_sent)
            await until(lambda: len(body.sent)==10)
            current, = cap.long_goals.view()
            assert current["index"] == 1  # two segments, one episode
            assert current["total"] == 2
            assert len(cap.long_goals.progress_history(initial["plan_id"]))==1
            proof = cap.long_goals.progress_history(initial["plan_id"])[0]
            assert any(e["event_id"] == proof["witness"] and e["event_type"]=="SPEECH_SENT"
                       for e in session.individual.continuity.history)
            other = body.admit_viewer("視聴者")
            body.submit_comment(other, "土について話そう？")
            await until(lambda: len(body.sent)==12)
            assert cap.long_goals.view()[0]["index"]==1
            body.submit_comment(viewer, "土について話そう？")
            await until(lambda: len(body.sent)==14)
            await until(lambda: cap.long_goals.view()[0]["index"]==2)
            assert cap.long_goals.view()[0]["state"] == "REVIEW_REQUIRED"
            assert len(cap.long_goals.progress_history(initial["plan_id"]))==2
            assert not any(e["payload"].get("operation") not in ("CHAT","THINK")
                           for e in ends(session))
        finally:
            await close(stop,task)
        reopened=restore(root)
        assert reopened.long_goals.view()[0]["purpose"]=="冒険を伝えたい"
        assert reopened.long_goals.view()[0]["state"]=="REVIEW_REQUIRED"
        assert reopened.long_goals.view()[0]["index"]==2
        assert len(reopened.long_goals.progress_history(initial["plan_id"]))==2
        physical=("new-session",0,"minecraft:overworld",1)
        assert not reopened.long_goals.pending_conditions(physical)
        assert reopened.long_goals.accept(propose("冒険を伝えたい",
                (LongGoalCondition("inventory","oak_log",1),),initial["plan_id"]),physical)
        assert reopened.long_goals.view()[0]["index"]==0
        assert len(reopened.long_goals.progress_history(initial["plan_id"]))==2
    asyncio.run(scenario())


def test_no_duplicate_delivery_rebound_or_foreign_scope(tmp_path):
    from dataclasses import replace

    import pytest

    from relay_v02.chat import Speech, SpeechBinding
    from relay_v02.talk import Audience, TalkTarget, Topic
    scope=("session","CHANNEL","private-studio:test","generation")
    speech=Speech(4,"冒険？","actor","private-studio:test")
    binding=SpeechBinding("session",speech,TalkTarget(Topic.observed(speech.words),
                Audience("INDIVIDUAL",("actor",)),speech.route))
    condition=TalkDeliveryCondition.from_binding(binding)
    book=LongGoalBook()
    key=book.accept(propose("話したい",(condition,condition)),scope)
    assert key
    assert book.observe_channel(scope,(condition,))
    assert book.view()[0]["index"]==0
    assert not book.observe_delivery(("session","CHANNEL",scope[2],"different"),condition,"episode","event",5)
    assert book.observe_delivery(scope,condition,"episode","event",5)
    assert not book.observe_delivery(scope,condition,"episode","second",5)
    assert book.view()[0]["index"]==1
    new=propose("新しい目的",(condition,),key)
    assert book.accept(new,scope)==key
    assert not book.observe_delivery(scope,condition,"episode","third",6)
    assert book.observe_delivery(scope,condition,"episode2","event2",7)
    saved=json.loads(json.dumps(book.export()))
    restored=LongGoalBook.restore(saved)
    assert restored.progress_history(key)==book.progress_history(key)
    assert restored.view()[0]["state"]=="REVIEW_REQUIRED"
    assert not restored.observe_delivery(scope,condition,"episode3","event3",8)
    broken=json.loads(json.dumps(saved))
    broken["plans"][0]["progress"][0]["scope"][3]=""
    with pytest.raises(ValueError):
        LongGoalBook.restore(broken)
    with pytest.raises(ValueError):
        replace(condition,members=("fake",))


def test_legacy_format_one_readback_does_not_invent_progress():
    legacy={"format":1,"next":2,"max_plans":3,"plans":[{"id":"lg:1",
        "proposal":{"purpose":"目的","conditions":[{"kind":"inventory","subject":"oak_log",
                  "minimum":1,"cell":None}],"maintain":[],"replace_id":None},
        "scope":["session",0,"overworld",1],"index":1,"state":"COMPLETED"}]}
    restored=LongGoalBook.restore(legacy)
    assert restored.view()[0]["state"]=="COMPLETED"
    assert restored.progress_history("lg:1")==()


def test_save_cut_isolated_from_later_progress():
    from relay_v02.perception import Frame, State
    scope=("session",0,"overworld",1)
    book=LongGoalBook()
    identifier=book.accept(propose("道具を作りたい",(LongGoalCondition("inventory","oak_log",1),
                                                        LongGoalCondition("inventory","oak_planks",4))),scope)
    first=Frame("self","session",1,1,(State("Inventory",1,"oak_log"),State("Inventory",0,"oak_planks")))
    assert book.observe(first,scope)
    cut=book.export()
    after=Frame("self","session",2,2,(State("Inventory",4,"oak_planks"),))
    assert book.observe(after,scope)
    assert len(book.progress_history(identifier))==2
    assert cut["plans"][0]["index"]==1 and len(cut["plans"][0]["progress"])==1
    restored=LongGoalBook.restore(cut)
    cut["plans"][0]["progress"].clear()
    assert len(restored.progress_history(identifier))==1
    assert restored.view()[0]["state"]=="REVIEW_REQUIRED"


def test_new_words_are_not_repeated_new_methods():
    from relay_v02.chat import Speech, SpeechBinding
    from relay_v02.talk import Audience, TalkTarget, Topic
    from relay_v02.will import WillSchema
    schema=WillSchema()
    scope=("session","CHANNEL","private-studio:test","generation")
    schema.bind(scope)

    def offered(actor, text, sequence):
        speech=Speech(sequence,text,actor,scope[2])
        target=TalkTarget(Topic.observed(speech.words),Audience("INDIVIDUAL",(actor,)),scope[2])
        return TalkDeliveryCondition.from_binding(SpeechBinding(scope[0],speech,target))

    schema.observe_channel_possibilities((offered("same","こんにちは",1),))
    revision=schema.revision
    for i in range(2,502):
        schema.observe_channel_possibilities((offered("same",f"別の話題 {i}",i),))
    assert schema.revision==revision
    schema.observe_channel_possibilities((offered("different","こんにちは",502),))
    assert schema.revision==revision+1
