"""Cross-lane integration through one actual in-process Runtime.

All Bodies, model decisions and observed events here are controlled CPU
fixtures, not evidence that the real LLM or Minecraft behaves this way.
"""
import asyncio
import json

from relay_v02.disclosure import SharedContext, grant_digest
from relay_v02.plugins import MockInference, MockWorldBody
from relay_v02.schema import LONG_GOAL_REVIEW
from relay_v02.storage import create, restore
from relay_v02.studio_runner import OutdoorStudioWorld
from relay_v02.talk import Topic
from relay_v02.talk_studio import TalkStudioWorld
from relay_v02.understanding_recall import internal_note
from relay_v02.will import WILL_GOAL
from test_v02_a2 import until
from test_v02_e0_broadcast import PRIVATE, close, running
from test_v02_e9_automatic_talk import TalkProxy
from test_v02_outdoor_studio import ROUTE, SOUL, Model, combined
from test_v02_will_schema import wire

NOTE = "パンの備えについての理解。"


class CommunicationModel(TalkProxy):
    def __init__(self):
        super().__init__(segments=2)
        self.questions = []
        self.plan_sent = False
        self.active = 0
        self.maximum = 0

    async def select(self, prompt, identifiers):
        self.active += 1
        self.maximum = max(self.maximum, self.active)
        try:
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
            return next(k for k,v in data["options"].items() if v == "DEFER")
        finally:
            self.active -= 1

    async def reply(self, request):
        self.active += 1
        self.maximum = max(self.maximum, self.active)
        try:
            assert PRIVATE not in request.prompt
            assert request.binding.channel.kind == "EXTERNAL"
            assert request.binding.channel.visibility == "PRIVATE"
            if request.binding.speech.text.startswith("UNDERSTANDING"):
                data = json.loads(request.prompt)
                assert data["understanding"][0]["text"] == NOTE
                assert data["understanding"][0]["epistemic_status"] == "REMEMBERED"
                assert not request.presented_ids
            return await super().reply(request)
        finally:
            self.active -= 1

    def begin_question(self, request, *, admit, max_tokens=None):
        async def think():
            if not admit():
                return ""
            self.active += 1
            self.maximum = max(self.maximum, self.active)
            try:
                self.questions.append(request)
                if request.goal_id == WILL_GOAL:
                    return wire("体験を伝えたい")
                assert request.goal_id == LONG_GOAL_REVIEW
                if request.long_goal_options and not self.plan_sent:
                    alias = next(a for a,c in request.long_goal_options if c.kind == "talk_sent")
                    self.plan_sent = True
                    return wire("体験を伝えたい", "PLAN", importance="HIGH",
                        steps=({"ref":alias},{"ref":alias}), replacement=request.will_plan_ids[0])
                return json.dumps(dict(result={"question":"今は続けよう","hypotheses":[],
                                               "intent":{"kind":"REFLECT"}}))
            finally:
                self.active -= 1
        return MockInference(asyncio.create_task(think()))


def test_explicit_channel_delivery_will_relevance_and_retirement(tmp_path):
    async def scenario():
        root = tmp_path/"self"
        sid = create(root, SOUL, [PRIVATE, NOTE])
        state = restore(root)
        approved = next(r for r in state.understanding.entries if r["text"] == NOTE)
        grant = SharedContext(sid, state.soul.version, relationship_scope=ROUTE,
                understanding_refs=((approved["id"],grant_digest(internal_note(approved))),))
        # A body with no physical skill authority exercises independently
        # accepted channel frames in the ordinary CHAT-only Will path.
        studio = TalkStudioWorld("outdoor", grant, max_segments=2)
        body = OutdoorStudioWorld(MockWorldBody(), studio)
        model = CommunicationModel()
        stop, task, session = await running(root, body, model)
        try:
            cap = session.execution.capability
            p = session.perception
            assert session.supported_operations == frozenset({"CHAT"})
            assert cap.long_goal_scope() == (session.session_id,"CHANNEL",ROUTE,p.interface_generation)
            viewer = studio.admit_viewer("同名")
            for i in range(4):
                studio.submit_comment(viewer, "UNDERSTANDING パンの備えについて")
                await until(lambda: len(studio.sent) >= (i+1)*2)
            await until(lambda: bool(cap.long_goals.view()))
            first, = cap.long_goals.view()
            assert first["state"] == "PURPOSE_ONLY"
            assert len(model.questions) == 1
            assert first["purpose"] == "体験を伝えたい"
            # New audience is a positive new method (not merely new words).
            other = studio.admit_viewer("同名")
            studio.submit_comment(other, "UNDERSTANDING パンの備えについて")
            await until(lambda: model.plan_sent and len(studio.sent) == 10)
            plan, = cap.long_goals.view()
            assert plan["index"] == 1 and plan["total"] == 2
            proof, = cap.long_goals.progress_history(plan["plan_id"])
            sent = [e for e in session.individual.continuity.history if e["event_id"] == proof["witness"]]
            delivered, = sent
            assert delivered["event_type"] == "SPEECH_SENT"
            assert delivered["payload"]["segment_index"] == 1
            assert delivered["payload"]["channel_generation"] == p.interface_generation
            assert delivered["payload"]["channel_kind"] == "EXTERNAL"
            assert proof["scope"] == [session.session_id,"CHANNEL",ROUTE,p.interface_generation]
            assert not any(e["event_type"] == "SPEECH_RESPONSE_OBSERVED"
                for e in session.individual.continuity.history)
            old = model.replies[-1].binding
            seq, epoch = p.body_sequence,p.body_epoch
            # Retire the old Channel without a second body/writer. New
            # generation does not inherit a delivery condition or resume.
            assert studio.stop_studio(session.session_id)
            await until(lambda: not p.interface_ready)
            assert not p.channel_current(old)
            replacement = TalkStudioWorld("outdoor",grant,max_segments=2,registry=studio.registry)
            await body.reconnect_communication(replacement)
            await until(lambda: p.interface_ready)
            replacement.submit_comment(other, "UNDERSTANDING パンの備えについて")
            await until(lambda: len(replacement.sent)==2)
            new = model.replies[-1].binding
            assert new.channel.generation != old.channel.generation
            assert p.channel_current(new) and not p.channel_current(old)
            assert p.body_sequence == seq and p.body_epoch == epoch
            assert cap.long_goals.progress_history(plan["plan_id"]) == (proof,)
            assert cap.long_goals.view()[0]["index"] == 1
            assert cap.long_goals.view()[0]["state"] == "REVIEW_REQUIRED"
            assert model.maximum == 1
        finally:
            await close(stop,task)
        assert body.restart_safe
        saved=restore(root)
        assert saved.self_id == sid and saved.soul == state.soul
        assert saved.long_goals.progress_history(first["plan_id"]) == (proof,)
        assert saved.understanding.export() == state.understanding.export()
    asyncio.run(scenario())


def test_retired_channel_cannot_reopen_interrupted_topic(tmp_path):
    async def scenario():
        root, game, studio, body = combined(tmp_path, move=False)
        gate = asyncio.Event()
        model = Model(hold=gate)
        stop, task, session = await running(root,body,model)
        try:
            viewer = studio.admit_viewer("同名")
            studio.submit_comment(viewer,"何をしているの？")
            await asyncio.wait_for(model.thinking.wait(),3)
            first=model.replies[0].binding
            assert first.channel is not None
            game.threat=1
            await session.perception.wait_through(game.publish())
            await asyncio.wait_for(game.started["BRACE"].wait(),3)
            await asyncio.wait_for(model.cancelled.wait(),3)
            assert not studio.sent
            assert studio.stop_studio(session.session_id)
            await until(lambda: not session.perception.interface_ready)
            new=TalkStudioWorld("outdoor",studio.disclosure,max_segments=1,registry=studio.registry)
            await body.reconnect_communication(new)
            await until(lambda: session.perception.interface_ready)
            assert not session.perception.channel_current(first)
            game.release["BRACE"].set()
            await until(lambda: session.reflex.running is None)
            await session.perception.wait_through(game.publish())
            await asyncio.sleep(.02)
            assert not new.sent and len(model.replies)==1
            new.submit_comment(viewer,"新しい話題？")
            await until(lambda: len(new.sent)==1)
            latest=model.replies[-1].binding
            assert latest.channel.generation!=first.channel.generation
            assert latest.talk.topic==Topic.observed(latest.speech.words)
            assert latest.speech.text=="新しい話題？"
            assert model.max_running==1
        finally:
            gate.set()
            game.release["BRACE"].set()
            await close(stop,task)
        assert body.restart_safe
    asyncio.run(scenario())
