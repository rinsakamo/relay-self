"""E9 actual CPU Runtime, Studio Body, exact source/segment contracts."""
import asyncio
import json
from dataclasses import replace
from http.cookies import SimpleCookie
from uuid import uuid4

import pytest

from relay_v02.chat import SpeakingOpportunity, SpeechBinding
from relay_v02.console_login import HTTP_COOKIE, set_password
from relay_v02.console_settings import session_store
from relay_v02.disclosure import SharedContext
from relay_v02.llama_think import reply_payload
from relay_v02.plugins import ChatReceipt, Ref
from relay_v02.storage import create, restore
from relay_v02.studio_runner import StudioStartup, studio_session
from relay_v02.talk import Audience, TalkTarget, Topic, surface_words
from relay_v02.talk_studio import TalkStudioWorld
from relay_v02.think import parse_reply
from test_v02_a2 import until
from test_v02_e0_broadcast import PRIVATE, SOUL, Proxy, close, ends, running
from test_v02_e2_studio_session import api, inprocess_control  # noqa: F401


def uid():
    return str(uuid4())


class TalkProxy(Proxy):
    def __init__(self, *, segments=2, kind=None, defer=False, hook=None, wait=False, force_continue=False):
        super().__init__(defer=defer)
        self.segments = segments
        self.kind = kind
        self.hook = hook
        self.wait = wait
        self.force_continue = force_continue

    async def select(self, prompt, identifiers):
        data = json.loads(prompt)
        self.selects.append(data)
        for k, v in data["options"].items():
            if not self.defer and v != "DEFER" and (
                    self.kind is None or v["talk"]["audience"]["kind"] == self.kind):
                return k
        return next(k for k, v in data["options"].items() if v == "DEFER")

    async def reply(self, request):
        self.replies.append(request)
        if self.hook:
            await self.hook(request)
        first = not request.talk_prior
        if self.wait:
            return json.dumps(dict(next="WAIT"))
        speech = "一つ目のお話です。" if first else "次のお話をします。"
        if len(request.talk_prior) > 1:
            speech = "最後のお話です。"
        more = self.force_continue or len(request.talk_prior) + 1 < self.segments
        doc = dict(next="CONTINUE" if more else "END", say=dict(kind="OPEN",refs=[], speech=speech, expression="happy"))
        if request.dialogue_claim_enabled:
            doc["claim"] = None
        return json.dumps(doc)


def make_world(root, *, factory=TalkStudioWorld, **kwargs):
    sid = create(root, SOUL, [PRIVATE])
    state = restore(root)
    grant = SharedContext(sid, state.soul.version, relationship_scope="private-studio:test")
    return sid, factory("test", grant, **kwargs)


def binding_for(body, source, audience=None):
    if isinstance(source, SpeakingOpportunity):
        target = TalkTarget(Topic("OPEN"), audience, source.route)
    else:
        target = TalkTarget(Topic.observed(source.words),
                            Audience("INDIVIDUAL", (source.speaker,), (source.display_name,)),
                            source.route)
    return SpeechBinding(body.identity[1], source, target)


async def body_ready(**kwargs):
    sid, session = uid(), uid()
    body = TalkStudioWorld("test", SharedContext(sid, "0" * 64), **kwargs)
    await body.connect(sid, session)
    await body.observe()
    return body


def test_surface_positions_and_ambiguity_preserved():
    text = "家じゃなく畑、あれ？ cat 3"
    spans = surface_words(text)
    assert all(text[a:b] == token for a, b, token in spans)
    assert "".join(x[2] for x in spans) == text.replace(" ", "")
    assert "じゃなく" in Topic.observed(spans).terms
    assert Topic.observed(surface_words("？？")) == Topic("UNKNOWN")
    assert Topic.observed(surface_words("あれ")).kind == "SURFACE"


def test_actual_runtime_multiple_viewers_and_contiguous_segments(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        _, body = make_world(root)
        backend = TalkProxy()
        stop, task, session = await running(root, body, backend)
        try:
            a, b = body.admit_viewer("同名"), body.admit_viewer("同名")
            body.submit_comment(a, "家について教えて？")
            body.submit_comment(b, "家について教えて？")
            await until(lambda: len(body.sent) == 4 and len(ends(session)) == 2)
            assert any(len([v for v in row["options"].values() if v != "DEFER"]) == 2
                       for row in backend.selects)
            all_members = [r.binding.talk.audience.actors for r in backend.replies]
            assert len(set(all_members)) == 2
            assert all(r.binding.talk.topic.terms == backend.replies[0].binding.talk.topic.terms
                       for r in backend.replies)
            assert len({o.ref.request_id for o in body.sent}) == 4
            assert len({o.ref.run_id for o in body.sent}) == 2
            assert backend.replies[1].talk_prior == ("一つ目のお話です。",)
            assert backend.replies[1].binding == backend.replies[0].binding
            assert len([x for x in backend.selects if any(v != "DEFER" for v in x["options"].values())]) == 2
            assert all(PRIVATE not in r.prompt for r in backend.replies)
            assert all(event["payload"]["outcome"] == "SUCCESS" for event in ends(session))
            for handle in (a, b):
                active, _, audio = body.phone_audio(session.session_id, handle)
                assert active and audio is not None and audio.text == "次のお話をします。"
            assert len(body.speech_events()["events"]) == 4
            body.submit_comment(a, "さっきの話を覚えてる？")
            await until(lambda: len(body.sent) == 6 and len(ends(session)) == 3)
            last = backend.replies[-2]
            assert last.shared_relationship is not None
            assert any("一つ目のお話です。 次のお話をします。" == d.self_text for d in last.recent_dialogue)
            sent = [e for e in session.individual.continuity.history if e["event_type"] == "SPEECH_SENT"]
            assert len(sent) == 6
            assert {(e["payload"]["talk_episode"],e["payload"]["segment_index"]) for e in sent} == {
                (o.ref.run_id, i) for i, o in zip((1,2,1,2,1,2),body.sent,strict=True)}
        finally:
            await close(stop, task)
        assert restore(root).self_id == session.individual.self_id
    asyncio.run(scenario())


@pytest.mark.parametrize("kind,count", [("SELF",0),("ALL",2),("INDIVIDUAL",1),("GROUP",3)])
def test_actual_runtime_autonomous_targets(tmp_path, kind, count):
    async def scenario():
        root = tmp_path / "self"
        _, body = make_world(root)
        backend = TalkProxy(segments=1, kind=kind)
        stop, task, session = await running(root, body, backend)
        try:
            viewers = tuple(body.admit_viewer(f"視聴者{i}") for i in range(count))
            body.open_floor(audience_handles=viewers[:2] if kind=="GROUP" else ())
            await until(lambda: len(body.sent) == 1 and len(ends(session)) == 1)
            request, = backend.replies
            assert request.binding.talk.audience.kind == kind
            assert request.binding.speech.speaker is None
            assert request.binding.talk.route == body.route
            assert body.sent[0].response_to is None
            assert request.viewer_facts == () and not request.dialogue_claim_enabled
            assert not body.studio_status()["floor_open"]
            for handle in viewers:
                _, _, event = body.phone_audio(session.session_id, handle)
                assert bool(event) == (kind == "INDIVIDUAL")
        finally:
            await close(stop, task)
    asyncio.run(scenario())


def test_defer_fitted_floor_only_and_new_evidence(tmp_path):
    async def scenario():
        _, body = make_world(tmp_path / "self")
        backend = TalkProxy(defer=True)
        stop, task, session = await running(tmp_path / "self", body, backend)
        try:
            a = body.admit_viewer("A")
            body.open_floor()
            await until(lambda: not body.studio_status()["floor_open"])
            n = len(backend.selects)
            assert n >= 1
            assert {v["talk"]["audience"]["kind"] for row in backend.selects for v in row["options"].values() if v != "DEFER"} == {"SELF", "ALL", "INDIVIDUAL"}
            await asyncio.sleep(.05)
            assert len(backend.selects) == n and not backend.replies and not body.sent
            backend.defer = False
            body.submit_comment(a, "新しい質問？")
            await until(lambda: len(body.sent) == 2 and len(ends(session)) == 1)
        finally:
            await close(stop,task)
    asyncio.run(scenario())


@pytest.mark.parametrize("action",["duplicate","wrong_ordinal","wrong_parent","legacy","revoked","closed","reconnect"])
def test_exact_episode_body_authority(action):
    async def scenario():
        body = await body_ready()
        a=body.admit_viewer("A")
        body.submit_comment(a,"家")
        binding=binding_for(body,(await body.observe()).speech[0])
        parent=Ref(*body.identity,uid(),uid())
        assert body.begin_talk(binding,parent)
        assert not body.begin_talk(binding,parent)
        first=Ref(*body.identity,parent.run_id,uid())
        assert (await body.send_talk_segment(binding,"最初",first,parent=parent,ordinal=1)).status=="SENT"
        next_ref=Ref(*body.identity,parent.run_id,uid())
        if action=="duplicate":
            receipt=await body.send_talk_segment(binding,"重複",first,parent=parent,ordinal=2)
        elif action=="wrong_ordinal":
            receipt=await body.send_talk_segment(binding,"重複",next_ref,parent=parent,ordinal=3)
        elif action=="wrong_parent":
            receipt=await body.send_talk_segment(binding,"違うRun",next_ref,parent=replace(parent,run_id=uid()),ordinal=2)
        elif action=="legacy":
            receipt=await body.send_chat(binding,"古い送信",next_ref)
        elif action=="revoked":
            body.revoke_viewer(a)
            receipt=await body.send_talk_segment(binding,"失効",next_ref,parent=parent,ordinal=2)
        else:
            if action=="closed":
                body.stop_studio(parent.session_id)
            else:
                await body.close()
                await body.connect(parent.self_id,uid())
            receipt=await body.send_talk_segment(binding,"旧Session",next_ref,parent=parent,ordinal=2)
        assert receipt.status=="REJECTED"
        assert len(body.sent) <= 1
        await body.close()
    asyncio.run(scenario())


def test_group_revocation_and_independent_offer():
    async def scenario():
        body=await body_ready()
        a,b=body.admit_viewer("同名"),body.admit_viewer("同名")
        body.open_floor(audience_handles=(a,b))
        opening=(await body.observe()).speaking_opportunity
        group=next(x for x in opening.audiences if x.kind=="GROUP")
        binding=binding_for(body,opening,group)
        parent=Ref(*body.identity,uid(),uid())
        assert body.begin_talk(binding,parent)
        body.revoke_viewer(a)
        assert not body.talk_current(binding,parent)
        ref=Ref(*body.identity,parent.run_id,uid())
        assert (await body.send_talk_segment(binding,"送信不可",ref,parent=parent,ordinal=1)).status=="REJECTED"
        assert body.end_talk(binding,parent)
        body.submit_comment(b,"同名でも別人")
        remaining=binding_for(body,(await body.observe()).speech[0])
        assert body.talk_available(remaining)
        await body.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["wait","revision","urgent","low","unknown","bound"])
def test_runtime_end_and_interrupt(tmp_path,mode):
    async def scenario():
        class EventBody(TalkStudioWorld):
            async def send_talk_segment(self, binding, text, ref, **kwargs):
                receipt=await super().send_talk_segment(binding,text,ref,**kwargs)
                if receipt.status=="SENT" and kwargs["ordinal"]==1:
                    if mode=="unknown":
                        return ChatReceipt(ref,binding,"UNKNOWN")
                    if mode in ("urgent","low") and not binding.speech.text.endswith("追加？") and binding.speech.text!="低刺激":
                        other=next(h for h in self.registry._viewers if h!=a)
                        self.submit_comment(other,"重大な追加？" if mode=="urgent" else "低刺激")
                return receipt
        _, body=make_world(tmp_path/"self",factory=EventBody,max_segments=2)
        async def hook(request):
            if mode=="revision":
                body.revoke_viewer(a)
        backend=TalkProxy(hook=hook,wait=mode=="wait",force_continue=mode=="bound")
        stop,task,session=await running(tmp_path/"self",body,backend)
        try:
            a=body.admit_viewer("A")
            body.admit_viewer("B")
            body.submit_comment(a,"普通のコメント" if mode=="urgent" else "質問？")
            await until(lambda: bool(ends(session)))
            terminal=ends(session)[0]["payload"]
            expected={"wait":"TALK_WAIT","revision":"TALK_INTERRUPTED","urgent":"TALK_INTERRUPTED",
                      "low":"TALK_ENDED","unknown":"CHAT_UNCONFIRMED","bound":"NO_TALK_REPLY"}
            assert terminal["reason"]==expected[mode]
            root=terminal["run_id"]
            own=[o for o in body.sent if o.ref.run_id==root]
            assert len(own)=={"wait":0,"revision":0,"urgent":1,"low":2,"unknown":1,"bound":1}[mode]
            records=[e for e in session.individual.continuity.history if e["event_type"]=="SPEECH_SENT" and e["payload"].get("talk_episode")==root]
            assert len(records)==(0 if mode=="unknown" else len(own))
            assert not body._episode or body._episode.ref.run_id!=root
        finally:
            await close(stop,task)
    asyncio.run(scenario())


def test_model_echo_and_wait_schema(tmp_path):
    async def scenario():
        _,body=make_world(tmp_path/"self")
        backend=TalkProxy(segments=1)
        stop,task,session=await running(tmp_path/"self",body,backend)
        try:
            a=body.admit_viewer("A")
            body.submit_comment(a,"話そう")
            await until(lambda: len(body.sent)==1)
            req=backend.replies[0]
            schema=reply_payload(req,model="mock",max_tokens=128)["response_format"]["schema"]
            assert "anyOf" in schema and any(row["properties"]["next"].get("const")=="WAIT" for row in schema["anyOf"])
            parsed=json.loads(await backend.reply(req))
            view=req.binding.talk.view()
            for token in (view["visibility"]["route"],view["audience"]["members"][0]["alias"],"talk_next"):
                parsed["say"]["speech"]="発話 "+token
                assert parse_reply(req,json.dumps(parsed)) is None
            assert parse_reply(req,json.dumps(dict(next="WAIT"))).talk_next=="WAIT"
        finally:
            await close(stop,task)
    asyncio.run(scenario())


def test_studio_actual_asgi_group_open_and_identity_private(tmp_path,inprocess_control):  # noqa: F811
    async def scenario():
        root=tmp_path/"self"
        sid=create(root,SOUL,[PRIVATE])
        cfg=tmp_path/"studio.toml"
        cfg.write_text("fixture")
        set_password(session_store(root,cfg,local_http=True),"studio-fixture-password")
        startup=StudioStartup("test",sid,restore(root).soul.version,relationships=True,automatic_talk=True)
        backend=TalkProxy(segments=1,kind="GROUP")
        async def served(app,port,stop):
            code,headers,_=await api(app,"/api/auth/login",form={"password":"studio-fixture-password"})
            assert code==200
            cookies=SimpleCookie()
            cookies.load(headers[b"set-cookie"].decode())
            cookie=f"{HTTP_COOKIE}={cookies[HTTP_COOKIE].value}"
            path="/api/studio/"
            async def get():
                code,_,data=await api(app,path+"status",cookie=cookie)
                assert code==200 and data["automatic_talk"] is True
                return data
            async def post(command,**fields):
                code,_,data=await api(app,path+command,cookie=cookie,form=fields)
                assert code==200,data
                return data
            state=await get()
            session=state["session_id"]
            a=(await post("viewer/admit",session_id=session,display_name="同名"))["handle"]
            b=(await post("viewer/admit",session_id=session,display_name="同名"))["handle"]
            assert (await api(app,path+"floor/open",cookie=cookie,form={"session_id":session,"audience_handles":a+","+a}))[0]==409
            await post("floor/open",session_id=session,audience_handles=a+","+b)
            async with asyncio.timeout(4):
                while not (state:=await get())["outputs"]:
                    await asyncio.sleep(.005)
            assert state["outputs"][0]["response_to"] is None
            assert PRIVATE not in json.dumps(state,ensure_ascii=False)
            assert backend.replies[0].binding.talk.audience.kind=="GROUP"
            assert len(backend.replies[0].binding.talk.audience.actors)==2
            assert not any(actor in json.dumps(state) for actor in backend.replies[0].binding.talk.audience.actors)
            await post("stop",session_id=session)
        await studio_session(root,cfg,8765,startup,backend,serve=served,signals=False)
        assert not backend.connected and restore(root).self_id==sid
    asyncio.run(scenario())


def test_partial_batch_revocation_and_expiry():
    async def scenario():
        body = await body_ready(offer_seconds=.05)
        a, b = body.admit_viewer("A"), body.admit_viewer("B")
        body.submit_comment(a, "Aの入力")
        body.submit_comment(b, "Bの入力")
        await asyncio.sleep(0)  # Both actual inputs have become one frame.
        body.revoke_viewer(a)
        frame = await body.observe()
        assert len(frame.speech) == 1 and frame.speech[0].text == "Bの入力"
        binding = binding_for(body, frame.speech[0])
        assert body.talk_available(binding)
        await asyncio.sleep(.07)
        assert not body.talk_available(binding)
        assert body.studio_status()["comments"][-1]["status"] == "EXPIRED"
        await body.close()
    asyncio.run(scenario())


def test_parent_ids_are_one_use_across_sources():
    async def scenario():
        body = await body_ready()
        a = body.admit_viewer("A")
        body.submit_comment(a, "最初")
        first = binding_for(body, (await body.observe()).speech[0])
        parent = Ref(*body.identity, uid(), uid())
        assert body.begin_talk(first,parent)
        assert body.end_talk(first,parent)
        body.submit_comment(a, "次")
        second = binding_for(body,(await body.observe()).speech[0])
        assert not body.begin_talk(second,parent)
        assert not body.begin_talk(second,replace(parent,run_id=uid()))
        assert not body.begin_talk(second,replace(parent,request_id=uid()))
        assert body.begin_talk(second,Ref(*body.identity,uid(),uid()))
        await body.close()
    asyncio.run(scenario())


def test_recent_talk_overflow_does_not_delete_accepted_history():
    from relay_v02.chat import Speech, recent_dialogue
    from relay_v02.state import Continuity

    c=Continuity()
    session, episode=uid(),uid()
    c.session_started(session)
    c.record(session,"SPEECH_CONTACT_OBSERVED","Perception",dict(target="actor",route="route",
             speech_sequence=1,frame_sequence=1,response_to=None,text="こんにちは"))
    for ordinal in range(1,9):
        c.record(session,"SPEECH_SENT","Execution",dict(target="actor",route="route",
                 speech_sequence=1,text=str(ordinal)*96,request_id=uid(),talk_episode=episode,
                 segment_index=ordinal,audience_kind="INDIVIDUAL",audience_members=["actor"]))
    c=Continuity.restore(c.export())
    result,=recent_dialogue(SpeechBinding(session,Speech(9,"続き","actor","route")),c.history)
    assert result.self_truncated and len(result.self_text)==512
    assert result.self_text.startswith("1"*96)


def test_name_correction_actor_isolation_and_no_secret_retrieve(tmp_path):
    async def scenario():
        _,body=make_world(tmp_path/"self")
        class Names(TalkProxy):
            async def reply(self, request):
                self.replies.append(request)
                speech=request.binding.speech.text
                data=json.loads(request.prompt)
                assert PRIVATE not in request.prompt
                claim=None
                if speech.startswith("名前は"):
                    value=speech[3:-2]
                    claim={"attribute":"名前","value":value,"quote":speech}
                elif speech=="私の名前は？":
                    assert data["viewer_facts"][0]["value"]=="リノ"
                    assert data["viewer_facts"][0]["epistemic_status"]=="HEARD"
                    assert "ケン" not in request.prompt
                elif speech=="僕の名前は？":
                    assert data["viewer_facts"][0]["value"]=="ケン"
                    assert "リノ" not in request.prompt
                return json.dumps(dict(next="END",say=dict(kind="OPEN",refs=[],speech="教えてくれてありがとう。",expression=None),
                  **({"claim":claim} if request.dialogue_claim_enabled else {})))
        backend=Names(segments=1)
        stop,task,session=await running(tmp_path/"self",body,backend)
        try:
            a,b=body.admit_viewer("同名"),body.admit_viewer("同名")
            for i,(viewer,text) in enumerate([(a,"名前はリナです"),(b,"名前はケンです"),
                                             (a,"名前はリノです"),(a,"私の名前は？"),(b,"僕の名前は？")],1):
                body.submit_comment(viewer,text)
                await until(lambda: len(ends(session))==i and len(body.sent)==i)
            assert len(backend.replies)==5
            assert backend.replies[3].shared_relationship.familiarity >= 1
        finally:
            await close(stop,task)
    asyncio.run(scenario())


def test_e9_phone_ordered_asgi_exact_cursor_and_revocation(tmp_path,monkeypatch):
    from relay_v02.studio_audio import PhoneAudioBridge
    from test_v02_e6_phone_boundary import call
    from test_v02_e8_phone_audio import API, PCM, STATUS, TEST_AUDIO, phone_app

    async def scenario():
        body=await body_ready()
        a,b=body.admit_viewer("同名"),body.admit_viewer("同名")
        audio=PhoneAudioBridge(18782,API)
        seen=[]
        async def synth(self,event):
            seen.append((event.actor,event.sequence))
            return TEST_AUDIO
        monkeypatch.setattr(PhoneAudioBridge,"synthesize",synth)
        app,_,cookie=phone_app(tmp_path,body,audio)
        base=dict(session_id=body.identity[1],handle=a)
        async def status(**fields):
            return await call(app,STATUS,cookie=cookie,form={**base,**fields})
        async def pcm(**fields):
            return await call(app,PCM,cookie=cookie,form={**base,**fields})
        code,_,initial=await status()
        assert code==200 and initial["ordered"] is True and initial["sequence"] is None
        epoch=initial["epoch"]
        try:
            body.submit_comment(a,"挨拶")
            binding=binding_for(body,(await body.observe()).speech[0])
            parent=Ref(*body.identity,uid(),uid())
            assert body.begin_talk(binding,parent)
            for index in (1,2):
                assert (await body.send_talk_segment(binding,f"発話{index}",Ref(*body.identity,parent.run_id,uid()),
                    parent=parent,ordinal=index)).status=="SENT"
            assert body.end_talk(binding,parent)
            assert (await status(epoch=epoch,after=0))[2]["sequence"]==1
            assert (await pcm(epoch=epoch,after=0,sequence=2))[0]==409  # no out-of-order jump
            assert (await pcm(epoch=epoch,after=0,sequence=1))[2]==TEST_AUDIO
            assert (await status(epoch=epoch,after=1))[2]["sequence"]==2
            assert (await pcm(epoch=epoch,after=1,sequence=2))[2]==TEST_AUDIO
            assert (await status(epoch=epoch,after=2))[2]["sequence"] is None
            assert (await pcm(epoch=epoch,after=2,sequence=2))[0]==400
            assert (await pcm(handle=b,epoch=epoch,after=0,sequence=1))[0]==409
            wrong=(await status(epoch="0"*32,after=0))[2]
            assert wrong["active"] is False
            assert [seq for _,seq in seen]==[1,2] and len({actor for actor,_ in seen})==1
            body.revoke_viewer(a)
            assert (await status(epoch=epoch,after=1))[2]["active"] is False
            assert (await pcm(epoch=epoch,after=1,sequence=2))[0]==409
        finally:
            await body.close()
    asyncio.run(scenario())


def test_e9_on_watermark_never_replays_supported_pre_arm_after_unsupported():
    async def scenario():
        body=await body_ready()
        a=body.admit_viewer("A")
        body.submit_comment(a,"話そう")
        binding=binding_for(body,(await body.observe()).speech[0])
        parent=Ref(*body.identity,uid(),uid())
        assert body.begin_talk(binding,parent)
        for index,text in enumerate(("短い話", "あ"*401),1):
            assert (await body.send_talk_segment(binding,text,Ref(*body.identity,parent.run_id,uid()),
                parent=parent,ordinal=index)).status=="SENT"
        assert body.phone_audio(body.identity[1],a)[2] is None
        active,epoch,watermark=body.phone_audio_watermark(body.identity[1],a)
        assert active and watermark==2 and body.phone_audio_after(body.identity[1],a,epoch,watermark)[2] is None
        assert body.end_talk(binding,parent)
        await body.close()
    asyncio.run(scenario())


def test_defer_bounded_page_does_not_erase_unpresented_inputs(tmp_path):
    async def scenario():
        _,body=make_world(tmp_path/"self")
        backend=TalkProxy(defer=True)
        stop,task,session=await running(tmp_path/"self",body,backend)
        try:
            a=body.admit_viewer("A")
            for i in range(6):
                body.submit_comment(a,f"話題{i}？")
            await until(lambda: all(c["status"]=="DECLINED" for c in body.studio_status()["comments"]))
            menus=[row["options"] for row in backend.selects]
            assert len(menus)>=2
            observations=[v["speech"]["text"] for menu in menus for v in menu.values() if v!="DEFER"]
            assert sorted(observations)==[f"話題{i}？" for i in range(6)]
            assert all(len(menu)<=5 for menu in menus)
            assert not body.sent and not backend.replies
            backend.defer=False
            body.submit_comment(a,"新しい観測？")
            await until(lambda: len(body.sent)==2 and len(ends(session))==1)
        finally:
            await close(stop,task)
    asyncio.run(scenario())
