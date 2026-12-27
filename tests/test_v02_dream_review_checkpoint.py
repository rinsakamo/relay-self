"""Real Memory + SavePoint race: review after captured snapshot is not durable yet."""

import asyncio
from uuid import uuid4

from relay_v02.memory import ExperienceScope, memory
from relay_v02.persistence import Persistence
from relay_v02.state import UnderstandingDelta
from relay_v02.storage import create, restore
from test_v02_dream_experience_memory import event


def test_review_after_snapshot_cannot_consume_without_saved_understanding(tmp_path, monkeypatch):
    async def run():
        identity = create(tmp_path / "self", "記憶の出典を持つ。", [])
        root = tmp_path / "self"
        state = restore(root)
        origin, reviewer = str(uuid4()), str(uuid4())
        scope = ExperienceScope(identity, origin, 1, "minecraft:overworld", 1)
        with memory(root, identity) as db:
            previous = event(scope, outcome="FAILED", reason="DESTINATION_BLOCKED")
            db._store(previous, scope)
            candidates = db.dream_candidates(reviewer, state.generation)
            assert len(candidates) == 1
            captured, release = asyncio.Event(), asyncio.Event()
            real_wait = db.wait_checkpoint_prefix

            async def hold(prefix):
                captured.set()
                await release.wait()
                return await real_wait(prefix)

            monkeypatch.setattr(db, "wait_checkpoint_prefix", hold)
            persistence = Persistence(state, db, interval=60, daily=False)
            checkpoint = asyncio.create_task(persistence.checkpoint())
            await captured.wait()
            assert state.generation == 1 and state.checkpoint_generation == 2
            provenance = dict(session_id=reviewer, run_id=str(uuid4()), request_id=str(uuid4()),
                              opening_sequence=4, input_sequence=5,
                              experience_ids=[candidates[0].record_id])
            state.understanding.apply_dream(
                state.understanding.revision, frozenset(), (),
                (UnderstandingDelta("ADD", "以前の移動失敗を覚えている。現在は未確認。", "REMEMBERED", ("WORLD",)),),
                provenance,
            )
            assert db.review_dream_experiences(candidates, reviewer, state.dream_review_generation)
            marker = db._db.execute("SELECT dream_generation FROM experience_index WHERE id=?",
                                    (candidates[0].record_id,)).fetchone()[0]
            assert marker == 3
            release.set()
            await checkpoint
            assert state.checkpoint_generation is None
            assert state.generation == 2
            # Simulate restart at the successfully published old cut. The
            # review mark is durable Memory, but this Understanding is not.
            assert not restore(root).understanding.entries
        restored = restore(root)
        new_session = str(uuid4())
        with memory(root, identity) as db:
            eligible = db.dream_candidates(new_session, restored.generation)
            assert len(eligible) == 1 and eligible[0].record_id == candidates[0].record_id
            persisted_ref = dict(session_id=new_session, run_id=str(uuid4()), request_id=str(uuid4()),
                                  opening_sequence=4, input_sequence=5,
                                  experience_ids=[eligible[0].record_id])
            restored.understanding.apply_dream(
                restored.understanding.revision, frozenset(), (),
                (UnderstandingDelta("ADD", "以前の移動失敗は現在の通行不能を証明しない。", "REMEMBERED", ("WORLD",)),),
                persisted_ref,
            )
            assert db.review_dream_experiences(eligible, new_session, restored.dream_review_generation)
            await Persistence(restored, db, interval=60, daily=False).checkpoint()
        restored = restore(root)
        assert restored.generation == 3 and len(restored.understanding.entries) == 1
        with memory(root,identity) as db:
            assert db.dream_candidates(str(uuid4()), restored.generation) == ()
    asyncio.run(run())
