"""External teaching is attributed, not experience or current physical evidence."""
import json
from dataclasses import replace

import pytest

from relay_v02.action_learning import ActionExperiment, ActionPrediction, ActionProbe, ActionWitness
from relay_v02.memory import ExperienceScope, memory
from relay_v02.plugins import Ref
from relay_v02.storage import create, exclusive, import_external_knowledge, restore
from relay_v02.think import Hypothesis, QuestionInput, QuestionResult

DOMAIN = "minecraft:1.21.8"
SCOPE = ExperienceScope("self", "session", 1, "minecraft:overworld", 1)


def claim(subject="bread", **changes):
    return dict(source="Oracle", domain=DOMAIN, topic="food", subjects=[subject],
                text=f"A guide describes {subject}.", condition="Recipe and stock must be checked.") | changes


def retrieve(mem, *subjects, domain=DOMAIN, scope=SCOPE, topic="food"):
    return mem.retrieve_external_knowledge(domain, scope, topic, subjects)


def test_external_import_scope_domain_provenance_and_reopen(tmp_path):
    local = claim("bread", scope=json.loads(SCOPE.key), text="A local report.")
    global_row = claim()
    with memory(tmp_path, "self", seed={}) as mem:
        mem.knowledge_domain = DOMAIN
        ids = mem.import_external_knowledge([local, global_row, claim("stone", topic="material"),
                                              claim(domain="other:1"), claim(level="minecraft:the_nether")])
        assert mem.import_external_knowledge([global_row]) == (ids[1],)
        assert {r["record_id"] for r in retrieve(mem, "bread")} == set(ids[:2])
        assert [r["record_id"] for r in retrieve(mem, "bread", scope=replace(SCOPE, session_id="new"))] == [ids[1]]
        assert not retrieve(mem, "bread", scope=replace(SCOPE, self_id="other"))
        assert not retrieve(mem, "bread", domain="other:1")
        assert not retrieve(mem, "unknown") and len(retrieve(mem)) == 2
        assert not mem.retrieve(SCOPE, "food") and mem.classify("bread") == "Unknown"
        assert mem._db.execute("SELECT count(*) FROM experience_index").fetchone() == (0,)
        assert mem.inspect(ids[1])["payload"]["epistemic_status"] == "REMEMBERED"
        mem.commit()
    with memory(tmp_path, "self") as mem:
        assert not retrieve(mem, "bread")  # no explicit adapter domain
        mem.knowledge_domain = DOMAIN
        assert {r["record_id"] for r in retrieve(mem, "bread")} == set(ids[:2])


@pytest.mark.parametrize("row", [claim(source="Execution"), claim(subjects=[]), claim(subjects=[{}]),
                                  claim(scope=["foreign", "sess", 1, "level", 1]), claim(domain=""),
                                  claim(text="\nunsafe shape"), claim(verification_status="OBSERVED"),
                                  claim(prediction={"expected_delta": 1})])
def test_external_invalid_batch_is_atomic(tmp_path, row):
    with memory(tmp_path, "self", seed={}) as mem:
        with pytest.raises(ValueError):
            mem.import_external_knowledge([claim(), row])
        assert mem._db.execute("SELECT count(*) FROM records").fetchone() == (0,)


def test_external_bounded_index_lookup(tmp_path):
    with memory(tmp_path, "self", seed={}) as mem:
        mem.knowledge_domain = DOMAIN
        for start in range(0, 1024, 128):
            mem.import_external_knowledge([claim(f"item_{n}") for n in range(start, start + 128)])
        rows = retrieve(mem, "item_1000", "item_1001", "item_1002")
        assert len(rows) == 2
        assert all(row["subjects"][0].startswith("item_100") for row in rows)
        plan = mem._db.execute("EXPLAIN QUERY PLAN SELECT id,at FROM external_knowledge_index "
                              "WHERE domain=? AND scope=? AND level=? AND subject=? ORDER BY at DESC,id DESC LIMIT 2",
                              (DOMAIN, "", "", "item_1000")).fetchall()
        assert "SEARCH" in plan[0][-1] and "external_knowledge_subject" in plan[0][-1]


def test_external_import_entrypoint_is_exclusive_and_does_not_modify_identity(tmp_path):
    root = tmp_path / "individual"
    owner = create(root, "remember", ())
    before = (root / "soul.txt").read_bytes()
    with exclusive(root), pytest.raises(ValueError, match="locked"):
        import_external_knowledge(root, [claim()])
    ident, = import_external_knowledge(root, [claim()])
    assert restore(root).self_id == owner and (root / "soul.txt").read_bytes() == before
    with memory(root, owner) as mem:
        assert mem.inspect(ident)["kind"] == "KNOWLEDGE"


def test_only_presented_typed_prediction_links_independent_measurement(tmp_path):
    with memory(tmp_path, "self", seed={}) as mem:
        mem.knowledge_domain = DOMAIN
        prediction = dict(operation="CRAFT", subject="oak_planks", predicate="ACTION_INVENTORY_DELTA", before=1,
                          expected_delta=2, recipe_id="craft:oak_planks")
        positive, negative, unseen = mem.import_external_knowledge([
            claim("oak_planks", prediction=prediction), claim("oak_planks", text="Another report", prediction=dict(prediction, expected_delta=1)),
            claim("oak_planks", text="Not shown", prediction=prediction),
        ])
        probe = ActionProbe("CRAFT", "oak_planks", "oak_planks", 1, ("self", "session", 1, ("minecraft:overworld", 1)))
        pred = ActionPrediction(0, probe, 2)
        offered = [mem._external_record(i) for i in (positive, negative)]
        from relay_v02.external_knowledge import view
        prompt = json.dumps({"external_knowledge": [view(i, row) for i, row in zip((positive, negative), offered)]})
        source = QuestionInput(Ref("self", "session", "qrun", "question"), "goal", 1, 4, prompt,
                               action_refs=(("act:1", probe),), external_knowledge_refs=(positive, negative))
        result = QuestionResult(source, "Check.", (Hypothesis("Possible.", "Observe count."),), action_prediction=pred)
        question = mem.register_question(result)
        ref = Ref("self", "session", "run", "request")
        outcome = mem.verify_action_experiment(ActionExperiment(question, 4, pred), ref,
                                               ActionWitness(probe.scope, 5, 6, 7, 1, 3), reason="OBSERVED_CRAFT")
        assert outcome["status"] == "SUPPORTED"
        for ident, expected in ((positive, "SUPPORTED"), (negative, "REFUTED")):
            payload = mem.inspect(ident)["payload"]
            assert payload["epistemic_status"] == "REMEMBERED" and payload["verification_status"] == "UNVERIFIED"
            assert payload["latest_check"] == dict(status=expected, observed_delta=2,
                                                    measurement_id=outcome["knowledge_id"])
        assert "latest_check" not in mem.inspect(unseen)["payload"]
        assert mem.inspect(outcome["knowledge_id"])["payload"]["epistemic_status"] == "OBSERVED"


@pytest.mark.parametrize("target,expected", [("stick#oak_planks", True), ("stick#mix4", False)])
def test_same_product_different_recipe_never_refutes_external_claim(tmp_path, target, expected):
    from relay_v02.external_knowledge import view
    with memory(tmp_path, "self", seed={}) as mem:
        mem.knowledge_domain = DOMAIN
        ident, = mem.import_external_knowledge([claim("stick", prediction=dict(
            operation="CRAFT", subject="stick", predicate="ACTION_INVENTORY_DELTA", before=1,
            expected_delta=4, recipe_id="craft:stick#oak_planks"))])
        probe = ActionProbe("CRAFT", target, "stick", 1, ("self", "session", 1, ("minecraft:overworld", 1)))
        prediction = ActionPrediction(0, probe, 4)
        source = QuestionInput(Ref("self", "session", "qrun", "question"), "goal", 1, 4,
                               json.dumps({"external_knowledge": [view(ident, mem._external_record(ident))]}),
                               action_refs=(("act:1", probe),), external_knowledge_refs=(ident,))
        qid = mem.register_question(QuestionResult(source, "Check.", (Hypothesis("Possible.", "Observe count."),),
                                                  action_prediction=prediction))
        after = 5 if expected else 2
        result = mem.verify_action_experiment(ActionExperiment(qid, 4, prediction), Ref("self", "session", "r", "req"),
                                              ActionWitness(probe.scope, 5, 6, 7, 1, after), reason="OBSERVED_CRAFT")
        assert result["status"] == ("SUPPORTED" if expected else "REFUTED")
        payload = mem.inspect(ident)["payload"]
        assert ("latest_check" in payload) is expected


def test_ambiguous_transfer_prediction_is_rejected_but_text_remains_allowed(tmp_path):
    with memory(tmp_path, "self", seed={}) as mem:
        row = claim("coal", prediction=dict(operation="DEPOSIT", subject="coal", predicate="ACTION_INVENTORY_DELTA",
                    before=3, expected_delta=-1, recipe_id="not-a-recipe"))
        with pytest.raises(ValueError, match="typed prediction"):
            mem.import_external_knowledge([row])
        del row["prediction"]
        assert mem.import_external_knowledge([row])
