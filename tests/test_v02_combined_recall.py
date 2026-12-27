"""A real Runtime QUESTION, selected inspection, and one exact observed test."""

import asyncio
from dataclasses import replace
from uuid import uuid4

from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.memory import attributed_scope
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_adjacent import CONFIGURED, script
from test_v02_l2_retrieval import PRIVATE, row
from test_v02_question_inspection import InspectBackend, ViewChild


class VerificationBody(ViewChild):
    def __init__(self, journal, missing=False):
        self.missing = missing
        super().__init__(journal, "move")

    async def send_clear_controls(self, key, *, witness):
        await super().send_clear_controls(key, witness=witness)
        if self.missing:
            self.objects = False


def test_verification_fact_reused_in_later_actual_question_input(tmp_path, monkeypatch):
    import json

    from relay_v02.decision import CURIOSITY_GOAL
    from test_v02_c2_question import MODEL

    class FollowupBackend(InspectBackend):
        followup = False

        def _http(self, path, payload=None):
            if self.followup and path == "/v1/chat/completions" and "grammar" in payload:
                view = json.loads(payload["messages"][1]["content"])
                self.selects.append(view)
                chosen = next(
                    (
                        k
                        for k, v in view["options"].items()
                        if isinstance(v, dict) and v["goal_id"] == CURIOSITY_GOAL
                    ),
                    next(k for k, v in view["options"].items() if v == "DEFER"),
                )
                self.followup = False
                self.result = {
                    "result": {"question": "次の観測と以前の確認は同じだろうか？", "hypotheses": []}
                }
                return {
                    "model": MODEL,
                    "choices": [
                        {
                            "finish_reason": "length",
                            "message": {"role": "assistant", "content": chosen},
                        }
                    ],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 1},
                }
            return super()._http(path, payload)

    root = tmp_path / "self"
    self_id = create(root, "慎重に見る。", [])
    journal = EffectJournal.create(root / "world.sqlite3", self_id)
    child = VerificationBody(journal)
    body = LiveBody(CONFIGURED, journal=journal, operations=frozenset({"MOVE"}))
    script(monkeypatch, child)
    backend = FollowupBackend("move")
    backend.result["result"]["hypotheses"][0]["check"]["expected_kind"] = "trunk"

    async def run():
        stop, worker, s = await started(root, backend, body)
        try:
            await until(lambda: any(e["skill_id"] == "MOVE" for e in events(s, "RUN_ENDED")))
            move = next(e for e in events(s, "RUN_ENDED") if e["skill_id"] == "MOVE")
            verification = move["hypothesis_verification"]
            assert verification["status"] == "SUPPORTED"
            scope = attributed_scope(s.perception, s.execution.capability.motive_scope())
            assert scope is not None
            previous = replace(scope, session_id=str(uuid4()))
            past = row(previous)
            s.memory._store(past, previous)
            s.memory.commit()
            backend.followup = True
            child.water = True
            await s.perception.wait_through(child.emit("move", site=None))
            await until(lambda: len(backend.requests) == 2)
            prompt = json.loads(backend.requests[-1]["messages"][1]["content"])
            fact = prompt["retrieved_verification"]
            assert any(
                e.get("scope_relationship") == "PAST_SESSION_CURRENT_WORLD_BODY_UNKNOWN"
                for e in prompt["retrieved_experience"]
            ), prompt
            assert PRIVATE not in json.dumps(prompt)
            assert "retrieved_verification" not in json.dumps(backend.selects)
            assert fact["record_id"] == verification["knowledge_id"]
            assert fact["expected_kind"] == "trunk" and fact["observed_block"] == "oak_log"
            assert fact["epistemic_status"] == "REMEMBERED"
            await until(
                lambda: sum(e["skill_id"] == "QUESTION" for e in events(s, "RUN_ENDED")) == 2
            )
            end = [e for e in events(s, "RUN_ENDED") if e["skill_id"] == "QUESTION"][-1]
            saved = s.memory.inspect(end["question_id"])["payload"]["source"]
            assert saved["knowledge_refs"] == [fact["record_id"]]
            assert [past["session_id"], past["event_id"]] in saved["experience_refs"]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 4)

    asyncio.run(run())
