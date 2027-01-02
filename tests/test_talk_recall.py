from dataclasses import replace
from uuid import uuid4

import pytest

from relay_v02.disclosure import SharedContext, grant_digest
from relay_v02.memory import ExperienceScope, memory
from relay_v02.talk_recall import RecallQuery
from test_v02_dream_experience_memory import event


def test_exact_grants_and_order_independent_typed_recall(tmp_path):
    sid, origin, current = map(str, (uuid4(), uuid4(), uuid4()))
    scope = ExperienceScope(sid, origin, 1, "example:world", 1)
    other = replace(scope, level="example:other")
    with memory(tmp_path, sid, seed={}) as db:
        a = event(scope, skill="EAT", reason="OBSERVED_CONSUMPTION", target="bread")
        b = event(scope, skill="CRAFT", reason="OBSERVED_CRAFT", target="oak_planks",
                  evidence={"before":1,"ack":2,"after":3,"craft_quantities":[[1,0],[0,4]]})
        c = event(other, skill="EAT", reason="OBSERVED_CONSUMPTION", target="apple")
        for row, sc in ((a,scope),(b,scope),(c,other)):
            db._store(row, sc)
        refs = tuple((origin,row["event_id"]) for row in (a,b,c))
        grant = SharedContext(sid, "0"*64, refs, experience_context=True)
        q = RecallQuery("EXPERIENCE", subject="apple", world="example:other")
        row, = db.recall_shared(q,grant,session_id=current)
        assert row["subject"] == {"item":"apple"} and row["observed_level"] == "example:other"
        assert row["temporal_scope"] == "HISTORICAL" and "observed_at" in row
        assert db.recall_shared(q,replace(grant,experience_refs=refs[::-1]),session_id=current)==(row,)
        assert not db.recall_shared(q,replace(grant,experience_refs=refs[:2]),session_id=current)
        restricted=replace(grant,experience_context=False)
        assert not db.recall_shared(q,restricted,session_id=current)
        row,=db.recall_shared(replace(q,world=None),restricted,session_id=current)
        assert row["temporal_scope"]=="HISTORICAL" and "observed_at" not in row and "observed_level" not in row
        assert not db.recall_shared(replace(q,world="example:world"),grant,session_id=current)
        same_session, = db.recall_shared(q,grant,session_id=origin)
        assert same_session["scope_relationship"] == "EARLIER_ACTION_CURRENT_STATE_UNVERIFIED"
        assert same_session["subject"] == {"item":"apple"}
        assert not db.recall_shared(q,replace(grant,experience_refs=refs[:2]),session_id=origin)
        assert not db.recall_shared(q,replace(grant,self_id=str(uuid4())),session_id=current)
        assert sid not in str(row) and origin not in str(row)


def test_knowledge_and_state_grants(tmp_path):
    sid = str(uuid4())
    with memory(tmp_path,sid,seed={}) as db:
        kid,=db.import_external_knowledge([dict(source="Oracle",domain="example:1",topic="materials",
                 subjects=["wood"],text="A remembered claim.",condition="Check before use.")])
        query=RecallQuery("KNOWLEDGE",topic="materials",subject="wood",world="example:1")
        grant=SharedContext(sid,"0"*64,knowledge_refs=(kid,))
        row,=db.recall_shared(query,grant,session_id=str(uuid4()))
        assert row["verification"]=="UNVERIFIED" and row["temporal_scope"]=="UNKNOWN"
        assert kid not in str(row)
        assert not db.recall_shared(query,replace(grant,knowledge_refs=()),session_id=str(uuid4()))
    assert RecallQuery.parse(query.as_dict())==query
    digest=grant_digest({"a":"秘密"})
    assert digest != grant_digest({"a":"別"})
    assert SharedContext(sid,"0"*64,will_refs=(("lg:1",digest),))
    with pytest.raises(ValueError):
        SharedContext(sid,"0"*64,will_refs=("lg:1",))
    for value in ({"kind":"EXPERIENCE"},{"kind":"KNOWLEDGE","topic":"space word"},{"kind":"BOGUS"}):
        with pytest.raises(ValueError):
            RecallQuery.parse(value)


def test_lifecycle_requires_exact_perception_event(tmp_path):
    sid, origin, current = map(str, (uuid4(), uuid4(), uuid4()))
    scope = ExperienceScope(sid, origin, 1, "example:world", 1)
    with memory(tmp_path, sid, seed={}) as db:
        died = event(scope)
        died.update(event_type="BODY_DIED", source="Perception",
                    payload=dict(target="self", body_epoch=1, frame_sequence=0))
        bad = dict(died, event_id=str(uuid4()), payload={**died["payload"], "private":"not eligible"})
        for row in (died,bad):
            db._store(row,scope)
        grant = SharedContext(sid,"0"*64,tuple((origin,row["event_id"]) for row in (died,bad)))
        result, = db.recall_shared(RecallQuery("EXPERIENCE", skill="BODY_DIED"),grant,session_id=current)
        assert result["reason"]=="BODY_DIED" and result["temporal_scope"]=="HISTORICAL"
        assert "observed_level" not in result and "frame_sequence" not in result
        assert not db.recall_shared(RecallQuery("EXPERIENCE",skill="BODY_DIED",world="example:world"),
                                    grant,session_id=current)
