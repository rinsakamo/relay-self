"""C1 acceptance: ordinary runtime, source-scoped memory and fresh Topic floors."""
import asyncio
import json
from uuid import uuid4

from relay_v02.chat import SpeakingOpportunity
from relay_v02.disclosure import SharedContext, grant_digest
from relay_v02.memory import memory
from relay_v02.plugins import MockBackend, SurvivalWorld
from relay_v02.shared_reply import SharedLiveActivity
from relay_v02.social import SocialSchema
from relay_v02.state import UnderstandingDelta
from relay_v02.storage import create, restore
from relay_v02.studio_body import StudioViewerRegistry
from relay_v02.studio_viewer_store import StudioViewerStore
from relay_v02.talk import Topic
from relay_v02.talk_studio import TalkStudioWorld
from relay_v02.understanding_recall import internal_note, related_entries
from test_v02_a2 import until
from test_v02_e0_broadcast import close, ends, running
from test_v02_e9_automatic_talk import TalkProxy
from test_v02_e9_recall_runtime import say
from test_v02_outdoor_studio import Model, combined


def add_note(state, text, lens="WORLD"):
    owner = state.understanding
    r = {k: str(uuid4()) for k in ("session_id", "run_id", "request_id")}
    r["speech_event"] = 1
    owner.apply_think(owner.revision, frozenset(), (
        UnderstandingDelta("ADD", text, "INFERRED", (lens,)),), r)
    return owner.entries[-1]


def test_related_l1_uses_real_fitted_target_not_all_stored_notes(tmp_path):
    class Seen(MockBackend):
        def __init__(self):
            self.views = []

        async def select(self, prompt, identifiers):
            self.views.append(json.loads(prompt))
            return next(k for k, v in self.views[-1]["options"].items() if v == "DEFER")

    async def test():
        root = tmp_path / "self"
        create(root, "Same Self", ["General value"])
        state = restore(root)
        note = add_note(state, "bread は以前空腹を和らげた。")
        add_note(state, "zombie の学習。")
        with memory(root, state.self_id) as db:
            state.save(db, state.snapshot())
        backend = Seen()
        stop, task, session = await running(root, SurvivalWorld(hunger=12, health=20, bread=1), backend)
        try:
            await until(lambda: bool(backend.views))
            state = session.individual
            view = backend.views[0]
            assert any(c != "DEFER" and c["skill"]["target"] == "bread" for c in view["options"].values())
            assert view["understanding"] == [
                f'WORLD INFERRED (understanding): {note["text"]}', "General value"]
            assert "zombie" not in json.dumps(view)
            # The stored understanding is not mutated or converted into an
            # observation; omission of an unrelated note does not delete it.
            assert len(state.understanding.entries) == 3
        finally:
            await close(stop, task)
    asyncio.run(test())


def test_rank_exact_provenance_and_typed_tags_before_general():
    entries = [
        {"id": "g", "text": "broad", "source": "INITIAL", "goal_tags": ["GENERAL"]},
        {"id": "n", "text": "unrelated", "goal_tags": []},
        {"id": "t", "text": "conditional", "goal_tags": ["CRAFT"]},
        {"id": "p", "text": "earlier proof", "goal_tags": [], "refs": [{"knowledge_id": "proof"}]},
    ]
    rows = related_entries(entries, tags=("CRAFT",), evidence_ids=("proof",))
    assert [r["id"] for r in rows] == ["p", "t", "g"]
    assert [r["id"] for r in related_entries(entries)] == ["g"]


def test_shared_l1_and_selected_talk_recall_use_only_granted_understanding(tmp_path):
    async def test():
        root = tmp_path / "self"
        sid = create(root, "ReLM", ["SECRET_UNGRANTED", "パンの備えについての理解。"])
        state = restore(root)
        approved = state.understanding.entries[1]
        grant = SharedContext(sid, state.soul.version, relationship_scope="private-studio:test",
            understanding_refs=((approved["id"], grant_digest(internal_note(approved))),))
        world = TalkStudioWorld("test", grant, max_segments=1)
        proxy = TalkProxy(segments=1)
        stop, task, session = await running(root, world, proxy)
        try:
            viewer = world.admit_viewer("same name")
            world.submit_comment(viewer, "UNDERSTANDING パンの備えについて")
            await until(lambda: len(world.sent) == 1)
            assert proxy.selects[0]["understanding"] == [approved["text"]]
            request = proxy.replies[0]
            data = json.loads(request.prompt)
            assert data["understanding"][0]["text"] == approved["text"]
            assert data["understanding"][0]["epistemic_status"] == "REMEMBERED"
            assert "SECRET_UNGRANTED" not in request.prompt
            assert not request.presented_ids  # public TALK grants no mutation right
            assert data["speech"]["role"] == "CURRENT_VIEWER"
            assert data["speech"]["quote"] == "UNDERSTANDING パンの備えについて"
        finally:
            await close(stop, task)
    asyncio.run(test())


def test_durable_corrected_name_ranked_before_newer_unrelated_reports(tmp_path):
    async def test():
        root = tmp_path / "self"
        sid = create(root, "ReLM", [])
        grant = SharedContext(sid, restore(root).soul.version, relationship_scope="private-studio:test")
        store = StudioViewerStore(root, sid, "test")
        class Claims(TalkProxy):
            async def reply(self, req):
                self.replies.append(req)
                raw = req.binding.speech.text
                if "＝" in raw:
                    attribute, value = raw.split("＝")
                    claim = dict(attribute=attribute, value=value, quote=raw)
                else:
                    claim = None
                return say(req, "そうなんだね。", claim=claim)
        def world():
            return TalkStudioWorld("test", grant, max_segments=1,
                registry=StudioViewerRegistry(sid, "test", store=store))
        w = world()
        proxy = Claims(segments=1)
        stop, task, session = await running(root, w, proxy)
        try:
            a, b = w.admit_viewer("同じ"), w.admit_viewer("同じ")
            for i, (actor, raw) in enumerate([
                (a, "名前＝リナ"), (b, "名前＝ケン"), (a, "名前＝リノ"),
                (a, "趣味＝編み物"), (a, "色＝赤"), (a, "食べ物＝パン"),
                (a, "町＝山"), (a, "動物＝犬"), (a, "音楽＝歌")
            ], 1):
                w.submit_comment(actor, raw)
                await until(lambda: len(w.sent) == i and len(ends(session)) == i)
        finally:
            await close(stop, task)
        # New actual session, stable server-issued identities (not names).
        w = world()
        proxy = Claims(segments=1)
        stop, task, session = await running(root, w, proxy)
        try:
            w.submit_comment(a, "私の名前は？")
            await until(lambda: len(w.sent) == 1 and len(ends(session)) == 1)
            req = proxy.replies[0]
            data = json.loads(req.prompt)
            assert "recent_dialogue" not in data
            assert data["viewer_facts"][0]["attribute"] == "名前"
            assert data["viewer_facts"][0]["value"] == "リノ"
            assert data["viewer_facts"][0]["corrected"]
            assert "quote" not in data["viewer_facts"][0]
            assert all(v not in req.prompt for v in ("リナ", "ケン"))
            w.submit_comment(b, "私の名前は？")
            await until(lambda: len(w.sent) == 2)
            assert json.loads(proxy.replies[-1].prompt)["viewer_facts"][0]["value"] == "ケン"
            assert "リノ" not in proxy.replies[-1].prompt
        finally:
            await close(stop, task)
    asyncio.run(test())


def test_fresh_public_observation_opens_new_talk_not_repeat_or_private(tmp_path):
    async def test(grant):
        root, game, studio, body = combined(tmp_path / str(grant), move=False, grant=grant)
        backend = Model()
        stop, task, session = await running(root, body, backend)
        try:
            studio.admit_viewer("viewer")
            await session.perception.wait_through(game.publish())  # initial public baseline
            game.hunger = 16  # Actual observed state, no fabricated event.
            await session.perception.wait_through(game.publish())
            if grant:
                await until(lambda: len(studio.sent) == 1 and len(backend.replies) == 1)
                req = backend.replies[0]
                assert isinstance(req.binding.speech, SpeakingOpportunity)
                assert req.binding.talk.topic.terms == ("BodyHunger",)
                assert req.binding.talk.audience.kind in ("SELF", "ALL", "INDIVIDUAL")
                assert json.loads(req.prompt)["current"]["live_activity"]["observed"]["BodyHunger"] == 16
            await session.perception.wait_through(game.publish())  # no new value
            await asyncio.sleep(.02)
            assert len(studio.sent) == int(grant)
        finally:
            await close(stop, task)
    asyncio.run(test(True))
    asyncio.run(test(False))


def test_threat_interruption_reopens_one_current_topic_only(tmp_path):
    async def test(revoke):
        root, game, studio, body = combined(tmp_path / str(revoke), move=False)
        hold = asyncio.Event()
        backend = Model(hold=hold)
        stop, task, session = await running(root, body, backend)
        try:
            viewer = studio.admit_viewer("viewer")
            studio.submit_comment(viewer, "何をしているの？")
            await asyncio.wait_for(backend.thinking.wait(), 3)
            first = backend.replies[0].binding
            game.threat = 1
            await session.perception.wait_through(game.publish())
            await asyncio.wait_for(game.started["BRACE"].wait(), 3)
            await asyncio.wait_for(backend.cancelled.wait(), 3)
            assert not studio.sent
            if revoke:
                assert studio.revoke_viewer(viewer)
            game.release["BRACE"].set()
            await until(lambda: session.reflex.running is None)
            if not revoke:
                await until(lambda: len(studio.sent) == 1 and len(backend.replies) == 2)
                second = backend.replies[-1].binding
                assert isinstance(second.speech, SpeakingOpportunity)
                assert second.speech.sequence != first.speech.sequence
                assert second.talk.topic == first.talk.topic
                assert second.talk.audience.actors == first.talk.audience.actors
                assert second.speech.speaker is None  # not a replayed viewer input
                assert backend.max_running == 1
            await session.perception.wait_through(game.publish())
            await asyncio.sleep(.02)
            assert len(studio.sent) == int(not revoke)
        finally:
            hold.set()
            game.release["BRACE"].set()
            await close(stop, task)
    asyncio.run(test(False))
    asyncio.run(test(True))


def test_autonomous_motive_does_not_treat_unknown_as_change_or_retry():
    social = SocialSchema(lambda _: None)
    seen = []
    def offer(topic, *, resume=None):
        seen.append((topic, resume))
    def notice(n, state, safe=True, epoch=1):
        social.observe_topic(session_id="session", epoch=epoch, sequence=n, safe=safe,
            live=state, open_topic=offer)
    old = SharedLiveActivity(True, (("BodyHunger", 12),))
    new = SharedLiveActivity(True, (("BodyHunger", 16),))
    unknown = SharedLiveActivity(True, ())
    notice(1, old)
    notice(2, new)
    notice(3, new)
    notice(4, unknown)
    notice(5, old)
    assert [t.terms for t, _ in seen] == [("BodyHunger",)]


def test_talk_recall_once_only_current_state_fact_revalidated_on_continuation(tmp_path, monkeypatch):
    from relay_v02.context import Context
    reads = []
    original = Context.retrieve_related_talk_async

    async def count(self, binding):
        reads.append(binding)
        return await original(self, binding)
    monkeypatch.setattr(Context, "retrieve_related_talk_async", count)

    async def test():
        root = tmp_path / "self"
        sid = create(root, "ReLM", ["パンの備えについての理解。"])
        state = restore(root)
        entry = state.understanding.entries[0]
        grant = SharedContext(sid, state.soul.version, relationship_scope="private-studio:test",
            understanding_refs=((entry["id"], grant_digest(internal_note(entry))),))
        body = TalkStudioWorld("test", grant, max_segments=2)
        proxy = TalkProxy(segments=2, defer=True)
        stop, task, session = await running(root, body, proxy)
        try:
            actor = body.admit_viewer("viewer")
            body.submit_comment(actor, "UNDERSTANDING パンの備えについて")
            await until(lambda: bool(proxy.selects))
            assert not reads
            proxy.defer = False
            async def changed(request):
                if request.talk_prior:
                    return
                # Fixture simulates an accepted internal change between
                # segments. The original exact text grant does not authorize
                # the edited state and the old snapshot is no longer current.
                owner = session.individual.understanding
                owner.apply_think(owner.revision, frozenset({entry["id"]}), (
                    UnderstandingDelta("MODIFY", "private revised understanding", "INFERRED",
                                       entry_id=entry["id"]),),
                    {**{k: str(uuid4()) for k in ("session_id", "run_id", "request_id")}, "speech_event": 1})
            proxy.hook = changed
            body.submit_comment(actor, "UNDERSTANDING パンの備えについて")
            await until(lambda: len(body.sent) == 2 and len(proxy.replies) == 2)
            assert len(reads) == 1
            first, second = (json.loads(req.prompt) for req in proxy.replies)
            assert first["understanding"][0]["text"] == entry["text"]
            assert second["understanding"] == []
            assert second["recall"]["status"] == "OMITTED"
            assert "private revised understanding" not in proxy.replies[-1].prompt
        finally:
            await close(stop, task)
    asyncio.run(test())


def test_index_rebuild_reuses_only_unchanged_text(monkeypatch):
    import relay_v02.understanding_recall as recall
    original = recall.surface_terms
    calls = []
    def counted(values, **kwargs):
        calls.append(tuple(values))
        return original(values, **kwargs)
    monkeypatch.setattr(recall, "surface_terms", counted)
    rows = [{"id": str(i), "text": f"bread_{i} topic", "goal_tags": []} for i in range(1000)]
    prior = recall.UnderstandingIndex(rows)
    assert len(calls) == 1000
    calls.clear()
    revised = rows[:]
    revised[5] = {**rows[5], "text": "apple ripens"}
    revised[6] = {**rows[6], "goal_tags": ["HARVEST"]}  # selector update, same text
    idx = recall.UnderstandingIndex(revised, previous=prior)
    assert calls == [("apple ripens",)]
    assert [e["id"] for e in idx.select(subjects=("apple",))] == ["5"]
    assert idx.select(subjects=("apple",), allowed_ids=("1",)) == ()
    assert [e["id"] for e in idx.select(tags=("HARVEST",))] == ["6"]


def test_observed_terminal_motivation_is_not_a_new_public_result():
    social = SocialSchema(lambda _: None)
    seen = []
    def offered(topic, *, resume=None):
        seen.append((topic, resume))
    social.observe_topic(session_id="session", epoch=1, sequence=1, safe=True,
        live=SharedLiveActivity(True, (("BodyHealth", 20),), ("LOOK",)), open_topic=offered)
    social.observe_outcome(session_id="session", epoch=1, operation="CRAFT", safe=True, open_topic=offered)
    social.observe_outcome(session_id="session", epoch=1, operation="LOOK", safe=False, open_topic=offered)
    social.observe_outcome(session_id="other", epoch=1, operation="LOOK", safe=True, open_topic=offered)
    assert seen == []
    social.observe_outcome(session_id="session", epoch=1, operation="LOOK", safe=True, open_topic=offered)
    assert seen == [(Topic("SURFACE", ("LOOK",)), None)]
