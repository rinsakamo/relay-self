import json
from dataclasses import replace

from relay_v02.llama_think import reply_payload
from relay_v02.talk_recall import RecallQuery
from relay_v02.think import parse_reply
from test_v02_e9_conversation_repair import reply_wire, talk_request
from test_v02_shared_reply_grounding import bound_reply, wire


def test_compact_wait_and_speech_are_disjoint_and_old_talk_wire_rejected():
    req = talk_request()
    schema = reply_payload(req, model="mock", max_tokens=256)
    assert schema["cache_prompt"] is False
    choices = schema["response_format"]["schema"]["anyOf"]
    wait, = (row for row in choices if row["properties"]["next"].get("const") == "WAIT")
    assert wait["required"] == ["next"] and wait["additionalProperties"] is False
    assert parse_reply(req, '{"next":"WAIT"}').talk_next == "WAIT"
    for illegal in (
        '{"talk_next":"WAIT","result":null,"understanding_delta":null}',
        '{"next":"WAIT","claim":null}', '{"next":"WAIT","speech":"hi"}',
        '{"next":"WAIT","understanding_delta":null}', '{"next":"WAIT","next":"END"}',
        '{"next":"WAIT","query":null}',
        '{"next":"END","result":{"reply":"hi"},"understanding_delta":null}',
    ):
        assert parse_reply(req, illegal) is None
    assert parse_reply(req, reply_wire("HEARD", speech="Let's talk about the next day.")).text
    assert parse_reply(req, reply_wire("HEARD", speech='{"next":"END"}')) is None
    assert parse_reply(req, reply_wire("HEARD", speech='{"query":{}}')) is None
    assert parse_reply(req, reply_wire("HEARD", speech='{"claim":null}')) is None
    # Legacy non-TALK retains the existing exact envelope and factual core.
    legacy = bound_reply()
    assert parse_reply(legacy, wire(basis="HEARD", speech="ナツだね。"))
    assert parse_reply(legacy, reply_wire("HEARD", speech="ナツだね。")) is None


def test_compact_recall_branch_matches_exact_capability_and_rejects_write():
    req = talk_request()
    data = json.loads(req.prompt)
    data.update(recall=dict(available=True, kinds=["EXPERIENCE"], level_filter=False,
                            kind=None, status="NOT_REQUESTED"))
    req = replace(req, prompt=json.dumps(data), recall_available=True,
                  recall_kinds=("EXPERIENCE",), recall_status="NOT_REQUESTED")
    content = reply_payload(req, model="mock", max_tokens=256)
    choices = content["response_format"]["schema"]["anyOf"]
    recall, = (row for row in choices if row["properties"]["next"].get("const") == "RECALL")
    assert set(recall["required"]) == {"next", "query"}
    assert all(row["properties"]["kind"]["const"] == "EXPERIENCE"
               for row in recall["properties"]["query"]["anyOf"])
    assert "choose RECALL before speech" in content["messages"][0]["content"]
    doc = dict(next="RECALL", query=RecallQuery("EXPERIENCE", subject="bread").as_dict())
    assert parse_reply(req, json.dumps(doc)).recall_query.subject == "bread"
    for bad in (dict(doc, claim=None), dict(doc, speech="hello"), dict(doc, understanding_delta=None),
                dict(doc, query=RecallQuery("WILL").as_dict()),
                dict(doc, query=dict(doc["query"], world="minecraft:overworld")),
                dict(doc, query={"kind":"EXPERIENCE"}),
                dict(doc, query=RecallQuery("EXPERIENCE", skill="EAT").as_dict(), result=None)):
        assert parse_reply(req, json.dumps(bad)) is None
