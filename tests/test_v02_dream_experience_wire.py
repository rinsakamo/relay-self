"""DREAM accepts exact reviewed experience aliases and no invented subjects."""
import json
from dataclasses import replace
from uuid import uuid4

import pytest

from relay_v02.dream_experience import DreamExperience
from relay_v02.llama_think import dream_payload
from relay_v02.plugins import Ref
from relay_v02.think import DreamInput, parse_dream

REF = Ref(*(str(uuid4()) for _ in range(4)))
NOTE = str(uuid4())
OTHER = str(uuid4())


def experience():
    return DreamExperience(
        f"{uuid4()}:{uuid4()}", "MOVE", "MOVE", "FAILED", "DESTINATION_BLOCKED",
        "2026-12-26T00:00:00+00:00", "PAST_SESSION_CURRENT_WORLD_BODY_UNKNOWN", REF.session_id,
    )


E1, E2 = experience(), experience()


def source(refs=(("exp:1", E1), ("exp:2", E2)), ids=frozenset()):
    return DreamInput(REF, 1, 2, 0, ids, "{}", experience_refs=refs)


def answer(ids=(), aliases=("exp:1", "exp:2"), changes=(), **extra):
    result = dict(evaluated_ids=list(ids), changes=list(changes), **extra)
    if aliases is not None:
        result["evaluated_experience_refs"] = aliases
    return json.dumps(dict(result=result))


def add(epistemic="REMEMBERED"):
    return dict(op="ADD", text="A previous move was blocked, its current condition is unknown.",
                lenses=["WORLD"], epistemic_status=epistemic)


def test_raw_only_all_refs_and_empty_subjects_allow_add_or_no_change():
    bound = source()
    for changes in ((), (add(),)):
        result = parse_dream(bound, answer(aliases=("exp:2", "exp:1"), changes=changes))
        assert result.evaluated_ids == () and result.evaluated_experience_refs == ("exp:2", "exp:1")
        assert [x.op for x in result.changes] == (["ADD"] if changes else [])
    request = dream_payload(bound, model="fixture", max_tokens=256)
    root = request["response_format"]["schema"]["properties"]["result"]
    assert set(root["required"]) == {"evaluated_ids", "evaluated_experience_refs", "changes"}
    props = root["properties"]
    assert props["evaluated_ids"]["minItems"] == props["evaluated_ids"]["maxItems"] == 0
    assert props["evaluated_ids"]["items"] == {"type": "string"}
    assert props["evaluated_experience_refs"] == {"type": "array", "items": {"enum": ["exp:1", "exp:2"]},
                                                   "minItems": 2, "maxItems": 2}
    assert [op["properties"]["op"]["const"] for op in props["changes"]["items"]["anyOf"]] == ["ADD"]
    assert "present authority" in request["messages"][0]["content"] and request["max_tokens"] == 256


@pytest.mark.parametrize("aliases", [None, [], ["exp:1"], ["exp:1", "exp:1"], ["exp:1", "exp:3"],
                                     ["exp:1", "exp:2", "exp:3"], ["exp:1", True], ["exp:1", {}], "exp:1"])
def test_unknown_duplicate_missing_wrong_type_or_extra_refs_rejected(aliases):
    assert parse_dream(source(), answer(aliases=aliases)) is None


def test_mixed_subjects_and_refs_have_independent_exact_namespaces():
    bound = source((("exp:2", E1),), frozenset({NOTE}))
    assert parse_dream(bound, answer((NOTE,), ("exp:2",), [dict(op="DELETE", id=NOTE)])).changes[0].op == "DELETE"
    assert parse_dream(bound, answer((NOTE,), ("exp:2",), [dict(op="MODIFY", id=NOTE, text="Maybe", epistemic_status="INFERRED")]))
    assert parse_dream(bound, answer((NOTE,), ("exp:2",), [dict(op="DELETE", id=OTHER)])) is None
    assert parse_dream(bound, answer((NOTE,), ("exp:2",), [dict(op="DELETE", id="exp:2")])) is None
    assert parse_dream(bound, answer((), ("exp:2",))) is None
    assert parse_dream(bound, answer((NOTE, NOTE), ("exp:2",))) is None
    assert parse_dream(bound, answer((NOTE,), ("exp:1",))) is None
    assert parse_dream(source(), answer(changes=[dict(op="DELETE", id=NOTE)])) is None
    assert parse_dream(source(), answer(changes=[add("OBSERVED")])) is None
    assert parse_dream(source(), answer(changes=[add()]*5)) is None
    assert parse_dream(source(), answer(unexpected=True)) is None


def test_legacy_no_experience_wire_keeps_existing_shape():
    old = source((), frozenset({NOTE}))
    result = parse_dream(old, answer((NOTE,), None, (add(),)))
    assert result.evaluated_experience_refs == () and result.evaluated_ids == (NOTE,)
    assert parse_dream(old, answer((NOTE,), [])) is None
    assert parse_dream(source((), frozenset()), answer((), None)) is None
    payload = dream_payload(old, model="fixture", max_tokens=256)
    root = payload["response_format"]["schema"]["properties"]["result"]
    assert set(root["required"]) == {"evaluated_ids", "changes"}
    assert "evaluated_experience_refs" not in root["properties"]


@pytest.mark.parametrize("refs", [[], (("exp:0", E1),), (("exp:1", E1), ("exp:1", E2)),
                                  (("exp:1", E1), ("exp:2", E1)), (("exp:1", {}),),
                                  (("exp:1", E1),)*3, (("exp:1", replace(E1, review_session=str(uuid4()))),)])
def test_bound_experience_refs_validate_type_alias_uniqueness_and_session(refs):
    with pytest.raises(ValueError, match="experience references"):
        source(refs)
