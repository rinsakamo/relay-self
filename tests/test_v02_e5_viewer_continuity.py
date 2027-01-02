"""Owner-issued identity continuity across actual private Runtime restarts."""
import asyncio
import json
import os
from uuid import uuid4

import pytest

from relay_v02.chat import SpeechBinding
from relay_v02.plugins import Ref
from relay_v02.storage import create, restore
from relay_v02.studio_body import StudioViewerRegistry
from relay_v02.studio_runner import StudioStartup
from relay_v02.studio_viewer_store import StudioViewerStore
from test_v02_a2 import until
from test_v02_e0_broadcast import Proxy, close, running


def uid():
    return str(uuid4())


def test_runtime_relationship_across_fresh_studio_body(tmp_path):
    async def case():
        root = tmp_path / "self"
        sid = create(root, "話すのが好き", [])
        world = StudioStartup("closed", sid, restore(root).soul.version, relationships=True)
        body = world.body(root=root)
        backend = Proxy()
        stop, task, session = await running(root, body, backend)
        try:
            first = body.admit_viewer("同名")
            other = body.admit_viewer("同名")
            assert first != other
            body.submit_comment(first, "前の話？")
            await until(lambda: len(body.sent) == 1)
            old_ref = body.sent[0].ref
            actor = backend.replies[0].binding.speech.speaker
            assert "relationship" not in json.loads(backend.replies[0].prompt)
            body.submit_comment(first, "助かった", response_to=old_ref.request_id, reaction="POSITIVE")
            await until(lambda: len(body.sent) == 2)
            assert "relationship" in json.loads(backend.replies[1].prompt)
            revoked = body.admit_viewer("消す")
            assert body.revoke_viewer(revoked)
            assert not any(p.name.startswith(".relay-studio-viewers-") for p in root.iterdir())
        finally:
            await close(stop, task)

        fresh = world.body(root=root)
        fresh_backend = Proxy()
        stop, task, session = await running(root, fresh, fresh_backend)
        try:
            rows = fresh.studio_status()["viewers"]
            assert {v["handle"] for v in rows} == {first, other}
            assert all(v["display_name"] == "同名" for v in rows)
            assert actor not in str(rows)
            with pytest.raises(ValueError):
                fresh.submit_comment(first, "old command", session_id=old_ref.session_id)
            with pytest.raises(ValueError):
                fresh.submit_comment(first, "old correlation", response_to=old_ref.request_id)
            with pytest.raises(ValueError):
                fresh.submit_comment(revoked, "revoked")
            fresh.submit_comment(first, "戻ったよ")
            fresh.submit_comment(other, "初めまして")
            await until(lambda: len(fresh.sent) == 2)
            first_reply, other_reply = fresh_backend.replies
            assert first_reply.binding.speech.speaker == actor
            assert other_reply.binding.speech.speaker != actor
            data = json.loads(first_reply.prompt)
            assert data["relationship"]["observed_contacts"] == 2
            assert data["relationship"]["positive_reactions"] == 1
            assert "relationship" not in json.loads(other_reply.prompt)
        finally:
            await close(stop, task)
    asyncio.run(case())


def test_scope_and_revoke_durable_and_no_unknown_handle(tmp_path):
    root = tmp_path / "self"
    root.mkdir()
    sid = uid()
    store = StudioViewerStore(root, sid, "a")
    registry = StudioViewerRegistry(sid, "a", store=store)
    handle = registry.admit("same")
    actor = registry.lookup(handle).actor
    assert actor != handle
    assert StudioViewerRegistry(sid, "a", store=store).lookup(handle).actor == actor
    with pytest.raises(ValueError):
        StudioViewerRegistry(sid, "b", store=store)
    for other_sid, world in ((sid, "b"), (uid(), "a")):
        other = StudioViewerRegistry(other_sid, world, store=StudioViewerStore(root, other_sid, world))
        with pytest.raises(ValueError):
            other.lookup(handle)
    assert registry.revoke(handle)
    fresh = StudioViewerRegistry(sid, "a", store=store)
    with pytest.raises(ValueError):
        fresh.lookup(handle)
    assert fresh.admit("same") != handle
    assert store.directory.stat().st_mode & 0o777 == 0o700
    assert (store.directory / "viewers.json").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("corruption", ["wrong_scope", "duplicate", "oversize", "symlink", "mode", "hardlink", "actor_alias"])
def test_corrupted_owner_registry_fails_closed(tmp_path, corruption):
    root = tmp_path / "self"
    root.mkdir()
    sid = uid()
    store = StudioViewerStore(root, sid, "a")
    original = StudioViewerRegistry(sid, "a", store=store)
    handle = original.admit("name")
    path = store.directory / "viewers.json"
    doc = json.loads(path.read_text())
    if corruption == "wrong_scope":
        doc["world_id"] = "other"
        path.write_text(json.dumps(doc))
    elif corruption == "duplicate":
        path.write_text('{"format_version":1,"format_version":1}')
    elif corruption == "oversize":
        path.write_bytes(b"x"*32769)
    elif corruption == "symlink":
        copy = tmp_path / "copy"
        copy.write_bytes(path.read_bytes())
        path.unlink()
        path.symlink_to(copy)
    elif corruption == "mode":
        path.chmod(0o644)
    elif corruption == "hardlink":
        os.link(path, tmp_path / "copy")
    else:
        doc["viewers"][handle]["actor"] = handle
        path.write_text(json.dumps(doc))
    with pytest.raises((ValueError, OSError)):
        StudioViewerRegistry(sid, "a", store=store)


def test_failed_commit_invalidates_stale_viewer_no_output(tmp_path, monkeypatch):
    async def case():
        root = tmp_path / "self"
        sid = create(root, "fixture", [])
        world = StudioStartup("private", sid, restore(root).soul.version)
        body = world.body(root=root)
        session = uid()
        await body.connect(sid, session)
        await body.observe()
        handle = body.admit_viewer("viewer")
        body.submit_comment(handle, "old")
        binding = SpeechBinding(session, (await body.observe()).speech[0])
        # Stale version rejected before write; any ambiguous write is treated
        # identically. No in-memory identity remains authorized.
        def unavailable(*args):
            raise OSError("write error")
        monkeypatch.setattr(body.registry._store, "replace", unavailable)
        with pytest.raises(ValueError):
            body.revoke_viewer(handle)
        assert not body.studio_status()["viewers"]
        assert (await body.send_chat(binding, "not allowed", Ref(sid, session, uid(), uid()))).status == "REJECTED"
        with pytest.raises(ValueError):
            body.admit_viewer("other")
        assert not body.sent
        await body.close()
    asyncio.run(case())


def test_stale_private_store_cannot_overwrite_committed_revocation(tmp_path):
    root = tmp_path / "self"
    root.mkdir()
    sid = uid()
    store = StudioViewerStore(root, sid, "a")
    first = StudioViewerRegistry(sid, "a", store=store)
    handle = first.admit("viewer")
    stale = StudioViewerRegistry(sid, "a", store=store)
    assert first.revoke(handle)
    with pytest.raises(ValueError):
        stale.admit("another")
    with pytest.raises(ValueError):
        stale.lookup(handle)
    assert not StudioViewerRegistry(sid, "a", store=store)._viewers


def test_private_store_capacity_and_distinct_names_do_not_merge(tmp_path):
    from relay_v02.studio_viewer_store import MAX_VIEWERS

    root = tmp_path / "self"
    root.mkdir()
    sid = uid()
    store = StudioViewerStore(root, sid, "a")
    registry = StudioViewerRegistry(sid, "a", store=store)
    handles = [registry.admit("同名") for _ in range(MAX_VIEWERS)]
    assert len(set(handles)) == MAX_VIEWERS
    assert len({registry.lookup(h).actor for h in handles}) == MAX_VIEWERS
    with pytest.raises(ValueError):
        registry.admit("overflow")
    restored = StudioViewerRegistry(sid, "a", store=store)
    assert restored._viewers == registry._viewers
    assert restored.revoke(handles[0])
    assert restored.admit("同名") not in handles
