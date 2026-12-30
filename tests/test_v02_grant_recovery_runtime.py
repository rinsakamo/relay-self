"""Native wire -> LiveBody -> Perception -> ordinary SELECT recovery (CPU only)."""
import asyncio
from copy import deepcopy

from test_v02_a2 import until
from test_v02_b1_stop import started
from test_v02_b2_move import rows
from test_v02_c_move_destination_runtime import configured
from test_v02_c_walk_runtime import Trace


def test_prestart_changed_subject_proof_does_not_strand_ordinary_exploration(tmp_path, monkeypatch):
    async def scenario():
        root, journal, child, body = configured(tmp_path, monkeypatch, "arrival", approach=True)
        spawn = child.inbox.get_nowait()
        child.inbox.get_nowait()
        child.inbox.put_nowait(spawn)

        def incoming(key=None, direction="left", *, fresh=True):
            if fresh:
                child.site = child.offer(child.seq + 1)
                child.site = deepcopy(child.site)
                if key is None:
                    child.site["walk"].pop("destination")
                    child.site["walk"]["observed"] = None
                else:
                    child.site["walk"]["destination"]["route_key"] = key
            elif key is not None:
                child.site["walk"]["destination"]["route_key"] = key
            vec = (1, 0) if direction == "left" else (-1, 0)
            child.site["walk"]["frontiers"] = [{"control": direction, "dx": vec[0], "dz": vec[1]}]
            child.emit("move")
            return child.seq

        initial = incoming("a" * 64)
        class GatedTrace(Trace):
            def __init__(self):
                super().__init__()
                self.releases = []

            async def select(self, prompt, identifiers):
                selected = await super().select(prompt, identifiers)
                release = asyncio.Event()
                self.releases.append(release)
                await release.wait()
                return selected

        backend = GatedTrace()  # L1 chooses DEFER; witness recovery must not force a move.
        stop, worker, session = await started(root, backend, body, explore_regions=True)
        try:
            await session.perception.wait_through(initial)
            ctx = session.execution.cognition.context
            assert session.perception.get("StepOpen").state.value == 1
            await until(lambda: len(backend.releases) == 1)
            # Inspect the offered page before DEFER acknowledgement. Once the
            # response commits, the same page is correctly no longer presentable.
            assert any(c.frontier and c.frontier.control == "left" for c in ctx.presentable())
            backend.releases[0].set()
            await until(lambda: session.execution.defers == 1)
            assert not any(c.frontier and c.frontier.control == "left" for c in ctx.presentable())
            count = len(backend.prompts)
            await session.perception.wait_through(incoming("b" * 64, fresh=False))
            assert session.perception.get("StepOpen").state.value is None
            # Same retired source, even a repeated original proof, cannot recover.
            for n in range(80):
                await session.perception.wait_through(incoming(("a" if n % 2 else "b") * 64, fresh=False))
            assert not any(c.frontier for c in ctx.presentable())
            assert len(backend.prompts) == count
            # Independent normal current route carries a genuinely fresh source.
            recovered = incoming(None, "right")
            await session.perception.wait_through(recovered)
            assert session.perception.get("StepOpen").state.value == 1
            await until(lambda: any(any(r != "DEFER" and r["skill"]["target"] == f"frontier:{recovered}:right:16"
                                        for r in batch.values()) for batch in backend.prompts))
            assert any(c.frontier and c.frontier.control == "right" for c in ctx.presentable())
            assert not child.sent and rows(journal.path) == [] and journal.ready()
            assert not body._hold and not body._adjacent.closed
            backend.releases[1].set()
            await until(lambda: session.execution.defers == 2)
            assert not any(c.frontier and c.frontier.control == "right" for c in ctx.presentable())
            # Stable current evidence is not a new decision 80 times.
            after = len(backend.prompts)
            for _ in range(80):
                await session.perception.wait_through(incoming(None, "right", fresh=False))
            assert len(backend.prompts) == after
            assert child.sent == [] and rows(journal.path) == []
        finally:
            for release in backend.releases:
                release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())
