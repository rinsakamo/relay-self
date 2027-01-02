"""One Self, independent physical/presentation channels and one LLM."""
import asyncio
import json
from dataclasses import replace
from functools import partial
from http.cookies import SimpleCookie
from time import time_ns
from uuid import uuid4

import pytest

from relay_v02 import cli
from relay_v02.chat import Speech
from relay_v02.console_login import HTTP_COOKIE, set_password
from relay_v02.console_settings import session_store
from relay_v02.disclosure import SharedContext
from relay_v02.perception import Frame, Perception, State
from relay_v02.plugins import MockBackend
from relay_v02.storage import create, restore
from relay_v02.studio_runner import OutdoorStudioWorld, studio_session
from relay_v02.talk_studio import TalkStudioWorld
from test_v02_a2 import until
from test_v02_a3 import Barriers
from test_v02_e0_broadcast import PRIVATE, close, ends, running
from test_v02_e2_studio_session import api, inprocess_control  # noqa: F401
from test_v02_e9_recall_runtime import say

SOUL = "わたしはリルム。素直に話したいな。"
ROUTE = "private-studio:outdoor"


class Game(Barriers):
    # Independent serialized physical writer; the presentation port may not
    # grant a second physical owner or modify native sequence.
    serialized_operations = ("MOVE", "EAT", "REST", "BRACE")

    def __init__(self, *, move=True, **kwargs):
        super().__init__((("MOVE",) if move else ("BRACE",)), threat=0,
                         return_margin=3 if move else None, health=20,
                         hunger=20, **kwargs)

    def emit_death(self):
        self.health = 0
        self.sequence += 1
        self.frames.put_nowait(Frame(*self.identity, self.sequence, time_ns()//1_000_000,
                                    (State("BodyHealth", 0),), body_change="DIED"))
        return self.sequence

    def emit_restored(self):
        self.health = 20
        self.sequence += 1
        self.frames.put_nowait(Frame(*self.identity, self.sequence, time_ns()//1_000_000,
                                    self.states(), body_change="RESTORED"))
        return self.sequence


class Model(MockBackend):
    def __init__(self, *, hold=None):
        self.prompts = []
        self.replies = []
        self.running = 0
        self.max_running = 0
        self.hold = hold
        self.thinking = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.mode = "normal"

    async def select(self, prompt, identifiers):
        self.running += 1
        self.max_running = max(self.max_running, self.running)
        try:
            data = json.loads(prompt)
            self.prompts.append(data)
            for op in ("CHAT", "MOVE"):
                for label, row in data["options"].items():
                    if isinstance(row, dict) and row["skill"]["operation"] == op:
                        return label
            return next(k for k, row in data["options"].items() if row == "DEFER")
        finally:
            self.running -= 1

    async def reply(self, request):
        self.running += 1
        self.max_running = max(self.max_running, self.running)
        try:
            self.replies.append(request)
            raw = request.binding.speech.text
            self.thinking.set()
            if raw == "何をしているの？" and self.hold is not None:
                try:
                    await self.hold.wait()
                except asyncio.CancelledError:
                    self.cancelled.set()
                    raise
            claim = None
            if raw == "わたしの名前はナギ。":
                claim = {"attribute":"名前", "value":"ナギ", "quote":raw}
            return say(request, "そうだね。", claim=claim)
        finally:
            self.running -= 1


def combined(tmp_path, *, move=True, grant=True):
    root = tmp_path/"self"
    sid = create(root, SOUL, [PRIVATE])
    disclosure = SharedContext(sid, restore(root).soul.version, relationship_scope=ROUTE,
                               live_activity=grant)
    studio = TalkStudioWorld("outdoor", disclosure, max_segments=1)
    game = Game(move=move)
    return root, game, studio, OutdoorStudioWorld(game, studio)


@pytest.mark.parametrize("grant", [False, True])
def test_move_and_talk_same_session_without_renumbering_or_private_projection(tmp_path, grant):
    async def run():
        root, game, studio, body = combined(tmp_path, grant=grant)
        model = Model()
        stop, task, session = await running(root, body, model)
        try:
            await asyncio.wait_for(game.started["MOVE"].wait(), 3)
            p = session.perception
            assert p.interface_ready and p.interface_generation == studio.speech_events()["epoch"]
            assert session.individual.self_id == game.identity[0] == studio.identity[0]
            assert session.session_id == game.identity[1] == studio.identity[1]
            assert "CHAT" in session.supported_operations and "MOVE" in session.supported_operations
            seq, frame = p.body_sequence, p.body_frame
            first, other = studio.admit_viewer("同名"), studio.admit_viewer("同名")
            studio.submit_comment(first, "わたしの名前はナギ。")
            await until(lambda: len(studio.sent) == 1)
            assert p.body_sequence == seq and p.body_frame is frame
            assert game.held == {"posture"} and not game.release["MOVE"].is_set()
            # The speech event never completes the physical action.
            assert not any(row["payload"]["operation"]=="MOVE" for row in ends(session))
            studio.submit_comment(other, "何をしているの？")
            await until(lambda: len(studio.sent) == 2)
            assert len(model.replies) == 2
            req1, req2 = model.replies
            assert req1.binding.speech.speaker != req2.binding.speech.speaker
            assert not req2.viewer_facts and not req2.recent_dialogue
            for req in model.replies:
                data = json.loads(req.prompt)
                assert PRIVATE not in req.prompt and "ナギ" not in req2.prompt
                assert "health" not in data["current"] and "at_shelter" not in data["current"]
                if grant:
                    live = data["current"]["live_activity"]
                    assert live["body_available"] is True
                    assert live["observed"]["BodyHealth"] == 20
                    assert live["operation_pending"] == ["MOVE"]
                else:
                    assert "live_activity" not in data["current"]
            # L1 sees the current physical activity and can choose TALK.
            assert any(v["current"].get("health") == 20
                       and any(row["operation"] == "MOVE" for row in v["active"])
                       and any(isinstance(row,dict) and row["skill"]["operation"] == "CHAT" for row in v["options"].values())
                       for v in model.prompts), model.prompts
            game.release["MOVE"].set()
            await until(lambda: any(row["payload"]["operation"]=="MOVE" for row in ends(session)))
            move = next(row["payload"] for row in ends(session) if row["payload"]["operation"]=="MOVE")
            assert move["outcome"] == "SUCCESS" and game.at_shelter == 1
            assert game.sequence == p.body_sequence
            assert model.max_running == 1
            assert all(not any(row["payload"]["operation"]=="CHAT" for row in v["recent"])
                       for v in model.prompts)
        finally:
            game.release["MOVE"].set()
            await close(stop, task)
        assert body.restart_safe
        assert restore(root).self_id == session.individual.self_id
    asyncio.run(run())


def test_death_retires_physical_but_keeps_viewer_route_and_new_talk(tmp_path):
    async def run():
        root, game, studio, body = combined(tmp_path)
        model = Model()
        stop, task, session = await running(root, body, model)
        try:
            await asyncio.wait_for(game.started["MOVE"].wait(), 3)
            a = studio.admit_viewer("視聴者")
            studio.submit_comment(a, "わたしの名前はナギ。")
            await until(lambda: len(studio.sent)==1)
            p = session.perception
            generation = p.interface_generation
            dead = game.emit_death()
            await p.wait_through(dead)
            await until(lambda: not p.body_available and session.execution.capability.operations == frozenset({"CHAT"}))
            assert p.interface_ready and p.interface_generation == generation
            studio.submit_comment(a, "まだ話せる？")
            await until(lambda: len(studio.sent)==2)
            req = model.replies[-1]
            assert [v.value for v in req.viewer_facts] == ["ナギ"]
            assert json.loads(req.prompt)["current"]["live_activity"] == {"body_available":False}
            assert game.at_shelter == 0
            assert all(v["payload"]["outcome"] != "SUCCESS" for v in ends(session)
                       if v["payload"]["operation"]=="MOVE")
            restored = game.emit_restored()
            await p.wait_through(restored)
            await until(lambda: session.execution.capability.operations==session.supported_operations)
            studio.submit_comment(a, "おかえり？")
            await until(lambda: len(studio.sent)==3)
            assert model.replies[-1].viewer_facts[0].value=="ナギ"
            assert p.body_available and p.interface_generation==generation
            assert p.body_epoch==1 and model.max_running==1
        finally:
            game.release["MOVE"].set()
            await close(stop,task)
        assert body.restart_safe
    asyncio.run(run())


def test_urgent_reflex_interrupts_pending_talk_without_second_llm(tmp_path):
    async def run():
        root, game, studio, body = combined(tmp_path, move=False)
        gate = asyncio.Event()
        model = Model(hold=gate)
        stop, task, session = await running(root, body, model)
        try:
            viewer = studio.admit_viewer("視聴者")
            studio.submit_comment(viewer, "何をしているの？")
            await asyncio.wait_for(model.thinking.wait(), 3)
            assert model.running==1 and session.execution.cognition.slot.locked()
            game.threat = 1
            seq = game.publish()
            await session.perception.wait_through(seq)
            await asyncio.wait_for(game.started["BRACE"].wait(), 3)
            await asyncio.wait_for(model.cancelled.wait(), 3)
            assert not studio.sent and model.max_running==1
            studio.submit_comment(viewer, "危険がなくなった？")
            await asyncio.sleep(.02)  # Diagnostic: actual threat still holds, not a recovery timer.
            assert not studio.sent and len(model.replies)==1
            game.release["BRACE"].set()
            await until(lambda: len(studio.sent)==1)
            assert model.replies[-1].binding.speech.text=="危険がなくなった？"
            assert model.max_running==1
            assert session.reflex.running is None
            assert any(r["payload"].get("skill_id")=="BRACE" for r in ends(session))
        finally:
            gate.set()
            game.release["BRACE"].set()
            await close(stop,task)
    asyncio.run(run())


def test_interface_scope_and_sequences_do_not_authorize_native():
    sid, sess, gen = (uuid4().hex for _ in range(3))
    p = Perception(sid, sess, interface_route=ROUTE)
    native = Frame(sid, sess, 100, 1000, (State("BodyHealth", 20),))
    assert p.receive(native)
    accepted = []
    p.subscribe_interface(accepted.append)
    def channel(seq, *, fields=(), speech=()):
        return Frame(sid, sess, seq, 1001, fields, speech=speech,
                     interface_route=ROUTE, interface_generation=gen)
    ready = channel(1, fields=(State("InterfaceReady", 1),))
    assert p.receive(ready)
    speech = channel(10000, speech=(Speech(10000,"質問?", "someone", ROUTE),))
    assert p.receive(speech) and not p.receive(speech)
    assert not p.receive(replace(speech, sequence=10001, interface_generation=uuid4().hex))
    with pytest.raises(ValueError):
        p.receive(channel(10002, fields=(State("BodyHealth", 1),)))
    with pytest.raises(ValueError):
        p.receive(channel(10002, fields=(State("InterfaceReady", True),)))
    assert p.body_frame is native and p.body_sequence == p.sequence == 100
    assert p.get("BodyHealth").state.value == 20
    assert p.interface_sequence==10000 and len(accepted)==2
    assert p.receive(replace(native, sequence=101))
    assert p.body_sequence==101


def test_activity_config_explicitly_selects_overlay_and_grant(tmp_path):
    root = tmp_path/"self"
    sid = create(root,SOUL,[])
    version = restore(root).soul.version
    doc = f'''directory="self"
world="studio_private"
backend="mock"
activity_world="mock_survival"
[studio_private]
world_id="outdoor"
self_id="{sid}"
soul_version="{version}"
automatic_talk=true
live_activity=true
'''
    path=tmp_path/"relay.toml"
    path.write_text(doc)
    world = cli.config(path,False)[4]
    assert isinstance(world.body(root=root),OutdoorStudioWorld)
    assert world.grant().live_activity
    path.write_text(doc.replace('automatic_talk=true','automatic_talk=false'))
    with pytest.raises(ValueError,match="activity"):
        cli.config(path,False)
    path.write_text(doc.replace('activity_world="mock_survival"',''))
    with pytest.raises(ValueError,match="activity"):
        cli.config(path,False)


def test_game_completes_independently_while_llm_is_occupied(tmp_path):
    async def run():
        root, game, studio, body = combined(tmp_path)
        gate = asyncio.Event()
        model = Model(hold=gate)
        stop, task, session = await running(root, body, model)
        try:
            await asyncio.wait_for(game.started["MOVE"].wait(), 3)
            viewer = studio.admit_viewer("視聴者")
            studio.submit_comment(viewer, "何をしているの？")
            await asyncio.wait_for(model.thinking.wait(), 3)
            assert model.running == 1 and session.execution.cognition.slot.locked()
            assert not studio.sent
            game.release["MOVE"].set()
            await until(lambda: any(row["payload"]["operation"] == "MOVE" for row in ends(session)))
            assert game.at_shelter == 1 and model.running == 1 and not studio.sent
            # Irrespective of LLM busy or speech, the entire game terminal is
            # independently confirmed; the snapshot in L2 is the time of thought.
            result = next(row["payload"] for row in ends(session) if row["payload"]["operation"]=="MOVE")
            assert result["outcome"] == "SUCCESS"
            gate.set()
            await until(lambda: len(studio.sent)==1)
            assert model.max_running == 1
        finally:
            gate.set()
            game.release["MOVE"].set()
            await close(stop,task)
        assert body.restart_safe
    asyncio.run(run())


def test_stop_two_inflight_resources_without_late_speech_or_false_success(tmp_path):
    async def run():
        root, game, studio, body = combined(tmp_path)
        gate = asyncio.Event()
        model = Model(hold=gate)
        stop, task, session = await running(root, body, model)
        await asyncio.wait_for(game.started["MOVE"].wait(),3)
        studio.submit_comment(studio.admit_viewer("視聴者"), "何をしているの？")
        await asyncio.wait_for(model.thinking.wait(),3)
        assert model.running == 1 and game.held == {"posture"}
        await close(stop,task)
        assert body.restart_safe and not studio.sent and not game.held
        assert game.at_shelter == 0 and not model.running and model.cancelled.is_set()
        assert all(r["payload"]["outcome"] != "SUCCESS" for r in ends(session))
        assert restore(root).continuity.history == session.individual.continuity.history
    asyncio.run(run())


def test_typed_live_activity_cannot_be_spliced_into_reply(tmp_path):
    async def run():
        root, game, studio, body = combined(tmp_path, grant=False)
        model = Model()
        stop, task, session = await running(root, body, model)
        try:
            studio.submit_comment(studio.admit_viewer("a"),"質問")
            await until(lambda: len(studio.sent)==1)
            original = model.replies[0]
            data = json.loads(original.prompt)
            data["current"]["live_activity"] = {"body_available":True, "observed":{"BodyHealth":20}}
            with pytest.raises(ValueError, match="invalid presented shared reply"):
                replace(original, prompt=json.dumps(data))
            from relay_v02.shared_reply import SharedLiveActivity
            for observed in ((("PositionX",10),), (("BodyHealth",21),)):
                with pytest.raises(ValueError):
                    SharedLiveActivity(True, observed)
        finally:
            game.release["MOVE"].set()
            await close(stop,task)
    asyncio.run(run())


def test_one_l1_has_body_and_talk_choices_not_two_schedulers(tmp_path):
    async def run():
        root, game, studio, body = combined(tmp_path)
        select_gate = asyncio.Event()
        opened = asyncio.Event()
        class HeldFirst(Model):
            async def select(self, prompt, identifiers):
                if not self.prompts:
                    opened.set()
                    await select_gate.wait()
                return await super().select(prompt, identifiers)
        model = HeldFirst()
        stop, task, session = await running(root, body, model)
        try:
            await asyncio.wait_for(opened.wait(),3)
            studio.submit_comment(studio.admit_viewer("a"),"何か話そう")
            await until(lambda: session.perception.interface_sequence >= 2)
            prepared = session.execution.cognition.context.compile(16384)
            assert prepared is not None
            data = json.loads(prepared[0])
            offered = {row["skill"]["operation"] for row in data["options"].values()
                       if isinstance(row,dict)}
            assert {"MOVE","CHAT"} <= offered
            select_gate.set()
            await until(lambda: len(studio.sent)==1)
        finally:
            select_gate.set()
            game.release["MOVE"].set()
            await close(stop,task)
    asyncio.run(run())


@pytest.mark.usefixtures("inprocess_control")
def test_outdoor_studio_authenticated_cli_uses_same_runtime(tmp_path, monkeypatch):
    root = tmp_path/"self"
    sid = create(root,SOUL,[PRIVATE])
    cfg = tmp_path/"studio.toml"
    cfg.write_text(
        'directory="self"\nworld="studio_private"\nactivity_world="mock_survival"\n'
        'backend="mock"\nbackup_daily=false\n[studio_private]\nworld_id="outdoor"\n'
        f'self_id="{sid}"\nsoul_version="{restore(root).soul.version}"\n'
        'automatic_talk=true\nlive_activity=true\nrelationships=true\n'
    )
    password = "test-fixture-outdoor-password"
    set_password(session_store(root,cfg,local_http=True),password)
    backend, sessions = Model(), []
    base = "/api/studio/"
    async def served(app, port, stop):
        assert port == 8765
        session = sessions[0]
        assert session.perception.interface_ready and session.perception.body_available
        assert {"CHAT","EAT"} <= session.supported_operations
        assert (await api(app,base+"status"))[0] == 401
        code,headers,_ = await api(app,"/api/auth/login",form={"password":password})
        assert code==200
        cookies = SimpleCookie()
        cookies.load(headers[b"set-cookie"].decode())
        cookie = f"{HTTP_COOKIE}={cookies[HTTP_COOKIE].value}"
        code,_,status = await api(app,base+"status",cookie=cookie)
        assert code==200 and status["session_id"] == session.session_id
        async def post(part,**data):
            code,_,result=await api(app,base+part,cookie=cookie,
                                     form=dict(session_id=session.session_id,**data))
            assert code==200, result
            return result
        viewer=(await post("viewer/admit",display_name="視聴者"))["handle"]
        await post("comment",handle=viewer,text="こんにちは")
        async with asyncio.timeout(4):
            while True:
                code,_,status=await api(app,base+"status",cookie=cookie)
                assert code==200 and PRIVATE not in json.dumps(status)
                if status["outputs"]:
                    break
                await asyncio.sleep(.005)
        assert status["outputs"][0]["text"] == "そうだね。"
        assert backend.replies[0].live_activity is not None
        assert (await post("stop"))["status"]=="STOPPING" and stop.is_set()
    monkeypatch.setattr(cli,"MockBackend",lambda: backend)
    monkeypatch.setattr(cli,"active",sessions.append)
    monkeypatch.setattr(cli,"studio_session",partial(studio_session,serve=served,signals=False))
    monkeypatch.setattr("sys.argv",["relay","studio","--config",str(cfg),
                                     "--arm-private-aituber","--local-console-http"])
    assert cli.main()==0
    assert len(sessions)==1 and not backend.connected
    assert restore(root).self_id==sid


def test_actual_owner_bindings_not_implicit_name_dispatch(tmp_path):
    from relay_v02.plugins import BodyBindings, activity_owner, communication_owner

    root, game, studio, body = combined(tmp_path)
    # Ordinary one-Body worlds never need a channel selector.
    assert activity_owner(game) is game and communication_owner(game) is game
    assert activity_owner(studio) is studio and communication_owner(studio) is studio
    assert activity_owner(body) is game and communication_owner(body) is studio
    assert body.body_bindings == BodyBindings(game, studio)
    assert body.physical is game and body.studio is studio
    assert body.route == studio.route and body.disclosure is studio.disclosure
    with pytest.raises(AttributeError):
        body.body_bindings = BodyBindings(studio, game)
    # A Minecraft adapter may also implement CHAT in future. Its presence
    # never enables it implicitly through the explicitly composed private
    # Studio. Conversely a Studio cannot become a physical writer because
    # one optional operation name happens to exist on it.
    game.send_chat = lambda *_: pytest.fail("activity chat used for Studio")
    studio.operate_retreat = lambda *_: pytest.fail("Studio became physical writer")
    assert communication_owner(body).send_chat.__self__ is studio
    assert getattr(activity_owner(body), "operate_retreat", None) is getattr(game,"operate_retreat",None)
    assert not hasattr(body, "operate_retreat")
    assert not hasattr(body, "submit_comment")
    assert not hasattr(body, "not_registered")
    # A malformed new binding is not silently interpreted as the old Body.
    class Invalid:
        body_bindings = object()
    with pytest.raises(ValueError, match="invalid World Body bindings"):
        activity_owner(Invalid())
    with pytest.raises(ValueError, match="invalid World Body bindings"):
        communication_owner(Invalid())
