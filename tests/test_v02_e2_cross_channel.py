"""Cross Channel through the existing Runtime and one native public chat pipe."""
import asyncio
import json
from dataclasses import replace
from uuid import uuid4

import pytest

from relay_v02.channels import ActorLink, ActorRef, ChannelRef, relationship_keys
from relay_v02.chat import Speech, SpeechBinding
from relay_v02.dialogue_memory import DialogueClaim
from relay_v02.disclosure import SharedContext, grant_digest
from relay_v02.memory import memory
from relay_v02.perception import Frame, Perception, State
from relay_v02.storage import create, restore
from relay_v02.studio_runner import OutdoorStudioWorld
from relay_v02.talk import Audience, TalkTarget, Topic
from relay_v02.talk_studio import TalkStudioWorld
from test_v02_a2 import until
from test_v02_b4_native_chat import setup
from test_v02_e0_broadcast import PRIVATE, close, running
from test_v02_outdoor_studio import ROUTE, SOUL, Game, Model


def typed(session, route, generation, sequence, actor=None, *, kind="EXTERNAL", aliases=(),
          message="質問？", speaker="same", order=1):
    speech = Speech(sequence, message, speaker, route, actor=actor)
    channel = ChannelRef(route, generation, kind, "PRIVATE" if kind == "EXTERNAL" else "PUBLIC")
    talk = TalkTarget(Topic.observed(speech.words), Audience("INDIVIDUAL", (speaker,)), route, channel)
    return SpeechBinding(session, speech, talk, channel=channel, accepted_order=order,
                         relationship_actor=actor.key if actor else None, relationship_aliases=aliases)


def test_channel_generation_identity_and_provider_reconnect_dedup():
    sid, sess = str(uuid4()), str(uuid4())
    gen, new = uuid4().hex, uuid4().hex
    p = Perception(sid, sess, interface_route=ROUTE)
    native = Frame(sid, sess, 20, 1000, (State("BodyHealth", 20),))
    assert p.receive(native)
    observed = []
    p.subscribe_interface(observed.append)
    def event(seq, generation, *, ready=None, speech=()):
        return Frame(sid, sess, seq, 1000, (State("InterfaceReady", ready),) if ready is not None else (),
                     speech=speech, interface_route=ROUTE, interface_generation=generation)
    assert p.receive(event(1, gen, ready=1))
    old = typed(sess, ROUTE, gen, 2)
    world = typed(sess, "world:chat", f"{sess}:0", 2, kind="WORLD")
    assert old.talk.key(2) != world.talk.key(2) and old.source_key != world.source_key
    assert p.channel_current(old) and p.channel_current(world)
    assert p.receive(event(2, gen, speech=(Speech(2, "same text", "same", ROUTE, event_id="provider-1"),)))
    assert not p.receive(event(1, new, ready=1))
    assert p.receive(event(3, gen, ready=0))
    assert not p.channel_current(old) and p.channel_current(world)
    assert not p.receive(event(4, gen, ready=1))
    assert p.receive(event(1, new, ready=1))
    assert p.receive(event(2, new, speech=(Speech(2, "same text", "same", ROUTE, event_id="provider-1"),)))
    assert observed[-1].speech == ()  # Real duplicate across generations.
    assert p.receive(event(3, new, speech=(Speech(3, "same text", "same", ROUTE, event_id="provider-2"),)))
    assert observed[-1].speech[0].event_id == "provider-2"
    current = typed(sess, ROUTE, new, 2)
    assert p.channel_current(current) and not p.channel_current(old)
    assert p.body_frame is native and p.body_sequence == 20
    with pytest.raises(ValueError):
        replace(world, talk=replace(world.talk, channel=old.channel))


def test_native_world_and_external_talk_use_different_owners_and_grants(tmp_path, monkeypatch):
    async def case():
        root = tmp_path / "self"
        private_fact = "特別な記憶は秘密のリンゴ"
        sid = create(root, SOUL, [PRIVATE, private_fact])
        saved = restore(root)
        version = saved.soul.version
        row = next(r for r in saved.understanding.entries if r["text"] == private_fact)
        digest = grant_digest({key:row[key] for key in ("id","text","lenses","epistemic_status")})
        grant = SharedContext(sid, version, relationship_scope=ROUTE, live_activity=True,
                              understanding_refs=((row["id"],digest),))
        native, child = setup(monkeypatch)
        studio = TalkStudioWorld("outdoor", grant, max_segments=1)
        body = OutdoorStudioWorld(native, studio)
        class TwoRouteModel(Model):
            async def reply(self, request):
                raw = json.loads(await super().reply(request))
                if not request.chat_expressions:
                    raw["say"].pop("expression", None)
                return json.dumps(raw, ensure_ascii=False)
        model = TwoRouteModel()
        stop, task, session = await running(root, body, model)
        try:
            admitted = studio.admit_viewer("同名")
            heard = child.hear("秘密のリンゴ？")
            ticket = studio.submit_comment(admitted, "秘密のリンゴの話？")
            await until(lambda: len(child.sent) == len(studio.sent) == 1)
            await until(lambda: len([e for e in session.individual.continuity.history
                                     if e["event_type"] == "SPEECH_SENT"]) == 2)
            typed_requests = {r.binding.channel.kind:r for r in model.replies}
            assert set(typed_requests) == {"WORLD", "EXTERNAL"}
            world, external = typed_requests["WORLD"], typed_requests["EXTERNAL"]
            assert world.binding.speech.sequence == heard.seq == external.binding.speech.sequence
            assert world.binding.channel.visibility == "PUBLIC"
            assert external.binding.channel.visibility == "PRIVATE"
            assert external.binding.speech.route == ROUTE and world.binding.speech.route != ROUTE
            assert not world.chat_expressions and external.chat_expressions
            assert "live_activity" not in json.loads(world.prompt)["current"]
            assert json.loads(external.prompt)["current"]["live_activity"]["body_available"]
            assert PRIVATE not in world.prompt and PRIVATE not in external.prompt
            assert private_fact not in world.prompt and private_fact in external.prompt
            assert world.binding.speech.text != external.binding.speech.text
            assert model.max_running == 1
            assert child.sent[0][1] == heard.seq
            assert studio.studio_status()["comments"][0]["sequence"] == ticket
            events = [e["payload"] for e in session.individual.continuity.history if e["event_type"]=="SPEECH_SENT"]
            assert {e["channel_kind"] for e in events} == {"WORLD", "EXTERNAL"}
            assert len({(e["route"],e["channel_generation"],e["speech_sequence"]) for e in events}) == 2
        finally:
            await close(stop, task)
        assert restore(root).self_id == sid
    asyncio.run(case())


def test_explicit_external_reconnect_keeps_native_owner_and_retires_only_old_route(tmp_path):
    async def case():
        root = tmp_path / "self"
        sid = create(root, SOUL, [PRIVATE])
        disclosure = SharedContext(sid, restore(root).soul.version, relationship_scope=ROUTE)
        studio = TalkStudioWorld("outdoor", disclosure, max_segments=1)
        physical = Game()
        body = OutdoorStudioWorld(physical, studio)
        model = Model()
        stop, task, session = await running(root, body, model)
        try:
            await asyncio.wait_for(physical.started["MOVE"].wait(), 3)
            viewer = studio.admit_viewer("同じ人")
            studio.submit_comment(viewer, "一度目")
            await until(lambda: len(studio.sent) == 1)
            old = model.replies[-1].binding
            seq, epoch = session.perception.body_sequence, session.perception.body_epoch
            assert studio.stop_studio(session.session_id)
            await until(lambda: not session.perception.interface_ready)
            assert not session.perception.channel_current(old)
            assert session.perception.body_available and physical.held == {"posture"}
            replacement = TalkStudioWorld("outdoor", disclosure, max_segments=1, registry=studio.registry)
            await body.reconnect_communication(replacement)
            await until(lambda: session.perception.interface_ready)
            replacement.submit_comment(viewer, "二度目")
            await until(lambda: len(replacement.sent) == 1)
            new = model.replies[-1].binding
            assert old.channel.generation != new.channel.generation
            assert old.speech.speaker == new.speech.speaker
            assert old.speech.sequence == new.speech.sequence
            assert not session.perception.channel_current(old)
            assert session.perception.channel_current(new)
            assert session.perception.body_sequence == seq and session.perception.body_epoch == epoch
            assert model.max_running == 1 and physical.held == {"posture"}
        finally:
            physical.release["MOVE"].set()
            await close(stop, task)
    asyncio.run(case())


def test_verified_relationship_link_is_not_cross_route_dialogue_disclosure(tmp_path):
    root = tmp_path / "self"
    sid = create(root, SOUL, [])
    state = restore(root)
    sess = str(uuid4())
    state.continuity.session_started(sess)
    a = ActorRef("world:verified", "acct-1")
    b = ActorRef("studio:verified", "acct-2")
    decoy = ActorRef("studio:verified", "decoy")
    link = ActorLink((a, b))
    world, ext = "world:chat", ROUTE
    world_grant = SharedContext(sid, state.soul.version, relationship_scope=world)
    ext_grant = SharedContext(sid, state.soul.version, relationship_scope=ext)
    with memory(root, sid) as db:
        state.continuity.subscribe(db.accept)
        def contact(channel, *, actor, speaker="same-name", seq=2, text="私の名前はナギ。"):
            binding = typed(sess, channel, "gen1", seq, actor, kind="WORLD" if channel==world else "EXTERNAL",
                            aliases=relationship_keys(actor, (link,)), message=text, speaker=speaker)
            payload = dict(target=speaker, route=channel, speech_sequence=seq, frame_sequence=seq,
                           text=text, relationship=True, reaction=None, response_to=None,
                           relationship_actor=actor.key, **binding.channel.evidence())
            state.continuity.record(sess, "SPEECH_CONTACT_OBSERVED", "Perception", payload)
            return binding, state.continuity.history[-1]
        first, event = contact(world, actor=a)
        assert db.register_dialogue_claim(first, DialogueClaim("名前","ナギ","私の名前はナギ。"), event,
                                          disclosure=world_grant)
        other, event = contact(ext, actor=b, text="私の名前はソラ。")
        assert db.register_dialogue_claim(other, DialogueClaim("名前","ソラ","私の名前はソラ。"), event,
                                          disclosure=ext_grant)  # Equal local sequence; separate actual events.
        current, _ = contact(ext, actor=b, seq=3, text="名前覚えている？")
        relation = db.relationship(current, disclosure=ext_grant, recent=state.continuity.history)
        assert relation.contacts == 2 and relation.positive == 0
        assert [fact.value for fact in db.dialogue_facts(current, disclosure=ext_grant)] == ["ソラ"]
        assert db.relationship(current, disclosure=world_grant, recent=state.continuity.history) is None
        fake, _ = contact(ext, actor=decoy, speaker="different-account", seq=4)
        assert db.relationship(fake, disclosure=ext_grant, recent=state.continuity.history) is None
    assert state.continuity.restore(state.continuity.export()).sequence == state.continuity.sequence
