"""Shared integration baseline: exact legacy single-channel API and old Save.

The body/backend here are deterministic CPU fixtures, not empirical gameplay
or an actual model. A separate synthetic save can be sealed under the exact
pre-parallel-development main and restored by the integrated candidate.
"""
import asyncio
import json
import os
from hashlib import sha256
from pathlib import Path

import pytest

from relay_v02 import cli
from relay_v02.memory import memory
from relay_v02.storage import create, restore
from test_v02_a2 import until
from test_v02_e0_broadcast import PRIVATE, close, ends, first_world, running
from test_v02_e9_automatic_talk import TalkProxy
from test_v02_e9_recall_runtime import say

SOUL = "わたしはリルム。素直で、少しずつ覚えたいな。"
WORLD = "parallel-legacy"
NAMES = {"A": "ナナ", "B": "ソラ"}


def _file_sha(path):
    return sha256(path.read_bytes()).hexdigest()


def _config(area, state, origin):
    path = area / "studio.toml"
    if not path.exists():
        path.write_text(
            'directory="self"\nworld="studio_private"\nbackend="mock"\nbackup_daily=false\n'
            f'[studio_private]\nworld_id="{WORLD}"\nself_id="{state.self_id}"\n'
            f'soul_version="{state.soul.version}"\n'
            'relationships=true\nautomatic_talk=true\ntalk_max_segments=1\n'
            f'experience_refs={json.dumps([list(origin)])}\n',
            encoding="utf-8",
        )
    cfg = cli.config(path, False)
    return cfg[4].body(root=area / "self")


def _old_fields(before, after):
    """Preserve every original value, permitting additive compatible fields."""
    if isinstance(before, dict):
        assert isinstance(after, dict)
        for key, value in before.items():
            assert key in after
            _old_fields(value, after[key])
    elif isinstance(before, list):
        assert isinstance(after, list) and len(before) == len(after)
        for left, right in zip(before, after, strict=True):
            _old_fields(left, right)
    else:
        assert before == after


class LegacyModel(TalkProxy):
    def __init__(self, *, resume=False):
        super().__init__(segments=1)
        self.resume = resume
        self.running = 0
        self.maximum = 0
        self.requests = []

    async def select(self, prompt, identifiers):
        self.running += 1
        self.maximum = max(self.maximum, self.running)
        try:
            # Shared legacy L1 must not leak private understanding/Will.
            assert PRIVATE not in prompt
            assert "shared_experience" not in json.loads(prompt)
            return await super().select(prompt, identifiers)
        finally:
            self.running -= 1

    async def reply(self, request):
        self.running += 1
        self.maximum = max(self.maximum, self.running)
        try:
            self.requests.append(request)
            assert PRIVATE not in request.prompt
            raw = request.binding.speech.text
            assert request.shared_context and not request.presented_ids
            assert not request.recall_available
            assert request.binding.speech.route == f"private-studio:{WORLD}"
            if raw.startswith("わたしの名前は"):
                value = raw.removeprefix("わたしの名前は").removesuffix("だよ。")
                assert request.dialogue_claim_enabled
                return say(request, "教えてくれてありがとう。", claim={
                    "attribute":"名前","value":value,"quote":raw})
            if raw == "前にbreadを食べた？":
                row, = request.shared_observations
                assert row.subject == (("item", "bread"),)
                assert row.temporal_scope == "HISTORICAL"
                return say(request, "前にパンを食べたよ。", basis="OBSERVED", refs=(row.ref,))
            assert self.resume and raw == "前に教えたわたしの名前を覚えてる？"
            facts = [fact for fact in request.viewer_facts if fact.attribute == "名前"]
            fact, = facts
            assert fact.value in NAMES.values() and fact.view()["epistemic_status"] == "HEARD"
            assert fact.speaker == request.binding.speech.speaker
            assert all(value not in request.prompt for value in NAMES.values() if value != fact.value)
            return say(request, fact.value + "だったね。")
        finally:
            self.running -= 1


async def _comments(body, session, pairs):
    for index, (handle, raw) in enumerate(pairs, 1):
        body.submit_comment(handle, raw)
        await until(lambda: len(ends(session)) == index and len(body.sent) == index)


def _seal(area):
    return {p.relative_to(area).as_posix(): _file_sha(p)
            for p in sorted(area.rglob("*")) if p.is_file() and p.name != "fixture.json"}


async def capture_legacy(area):
    """Write a fresh stopped synthetic save using the currently loaded source."""
    area.mkdir()
    root = area / "self"
    sid = create(root, SOUL, [PRIVATE])
    origin = await first_world(root)
    physical = restore(root)
    body = _config(area, physical, origin)
    model = LegacyModel()
    stop, task, session = await running(root, body, model)
    try:
        assert session.individual.self_id == sid
        assert session.supported_operations == frozenset({"CHAT"})
        handles = {name:body.admit_viewer("同名") for name in ("A","B")}
        actors = {name:body.registry.lookup(handle).actor for name, handle in handles.items()}
        assert actors["A"] != actors["B"]
        await _comments(body, session, (
            (handles["A"], "わたしの名前はナツだよ。"),
            (handles["B"], "わたしの名前はソラだよ。"),
            (handles["A"], "わたしの名前はナナだよ。"),
            (handles["B"], "前にbreadを食べた？"),
        ))
        assert model.maximum == 1
        assert [row.text for row in body.sent][-1] == "前にパンを食べたよ。"
        assert not any("ナツ" in request.prompt or "ナナ" in request.prompt
                       for request in model.requests if request.binding.speech.speaker == actors["B"])
        assert session.individual.understanding.export() == physical.understanding.export()
        assert session.individual.long_goals.view() == physical.long_goals.view()
    finally:
        await close(stop,task)
    saved = restore(root)
    assert saved.self_id == sid and saved.soul == physical.soul
    with memory(root, sid) as db:
        assert db.inspect(":".join(origin))["kind"] == "EXPERIENCE"
    doc = dict(self_id=sid, soul=saved.soul.version, origin=list(origin), handles=handles,
               actors=actors, understanding=saved.understanding.export(),
               will=list(saved.long_goals.view()), generation=saved.generation,
               files=_seal(area))
    (area/"fixture.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    return doc


async def resume_legacy(area):
    """Restore the sealed baseline snapshot, not a fresh approximation."""
    meta = json.loads((area/"fixture.json").read_text())
    assert _seal(area) == meta["files"], "old synthetic Save was modified before replay"
    root = area/"self"
    prior = restore(root)
    sid = meta["self_id"]
    assert prior.self_id == sid and prior.soul.version == meta["soul"]
    _old_fields(meta["understanding"], prior.understanding.export())
    _old_fields(meta["will"], list(prior.long_goals.view()))
    assert prior.generation == meta["generation"]
    body = _config(area, prior, tuple(meta["origin"]))
    model = LegacyModel(resume=True)
    stop, task, session = await running(root, body, model)
    try:
        assert session.individual.self_id == sid
        assert session.supported_operations == frozenset({"CHAT"})
        assert session.perception.get("BodyHealth").state.value is None
        handles = meta["handles"]
        for name in ("A","B"):
            assert body.registry.lookup(handles[name]).actor == meta["actors"][name]
        await _comments(body, session, (
            (handles["A"], "前に教えたわたしの名前を覚えてる？"),
            (handles["B"], "前に教えたわたしの名前を覚えてる？"),
            (handles["A"], "前にbreadを食べた？"),
        ))
        assert [row.text for row in body.sent] == ["ナナだったね。","ソラだったね。","前にパンを食べたよ。"]
        assert model.maximum == 1
        _old_fields(meta["understanding"], session.individual.understanding.export())
        _old_fields(meta["will"], list(session.individual.long_goals.view()))
        # Prior Body's physical data cannot enter the current Studio body view.
        assert session.perception.get("BodyHunger").state.value is None
        assert len([e for e in session.individual.continuity.history
                    if e["event_type"]=="SPEECH_SENT" and e["session_id"]==session.session_id])==3
    finally:
        await close(stop,task)
    persisted = restore(root)
    assert persisted.self_id == sid and persisted.generation > meta["generation"]
    _old_fields(meta["understanding"], persisted.understanding.export())
    _old_fields(meta["will"], list(persisted.long_goals.view()))
    with memory(root, sid) as db:
        assert db.inspect(":".join(meta["origin"]))["kind"] == "EXPERIENCE"


def test_legacy_single_channel_roundtrip(tmp_path):
    async def scenario():
        area=tmp_path/"fixture"
        await capture_legacy(area)
        await resume_legacy(area)
    asyncio.run(scenario())


@pytest.mark.skipif(not os.environ.get("RELAY_PARALLEL_OLD_SAVE"),
                    reason="requires explicitly sealed pre-integration synthetic Save")
def test_exact_preintegration_save_with_current_product():
    asyncio.run(resume_legacy(Path(os.environ["RELAY_PARALLEL_OLD_SAVE"])))
