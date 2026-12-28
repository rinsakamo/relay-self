"""The exact rendered QUESTION long-goal references and current-effect gate."""
import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from relay_v02.execution import Execution, Run
from relay_v02.imagine import IdleLandmark
from relay_v02.llama_think import question_payload
from relay_v02.long_goal import LongGoalCondition
from relay_v02.plugins import Ref
from relay_v02.think import ImagineInput, QuestionInput, parse_imagine, parse_question

REF = Ref("self", "session", "run", "request")
SCOPE = ("session", 1, "minecraft:overworld", 2)
LOG = LongGoalCondition("inventory","oak_log",1)
TABLE = LongGoalCondition("fixture","crafting_table")
SOW = LongGoalCondition("sown","wheat",cell=(0,64,1))


def bound(*, options=(("lg:1",LOG),("lg:2",TABLE),("lg:3",SOW)), ids=("lg:3",), scope=SCOPE, **kwargs):
    prompt = json.dumps({"long_goal_options":{alias:c.view() for alias,c in options},
                         "long_goal_plan_ids":list(ids)})
    return QuestionInput(REF,"hunger",1,2,prompt,long_goal_options=options,
                         long_goal_plan_ids=ids,long_goal_scope=scope,**kwargs)


def answer(steps=None, *, maintain=(), purpose="道具を作りたい", replacement=None, **extra):
    proposal = dict(purpose=purpose,steps=[{"ref":"lg:1","count":5},{"ref":"lg:2"}]
                    if steps is None else steps,maintain=list(maintain))
    if replacement is not None:
        proposal["replace_id"] = replacement
    return json.dumps({"result":dict(question="何を準備したい？",hypotheses=[],long_goal=proposal,**extra)})


def test_exact_reference_count_and_cancellation():
    source = bound()
    parsed = parse_question(source,answer(maintain=("crafting_table",)))
    assert parsed.long_goal.conditions == (replace(LOG,minimum=5),TABLE)
    assert parsed.long_goal.maintain == ("crafting_table",)
    default = parse_question(source,answer([{"ref":"lg:1"}]))
    assert default.long_goal.conditions == (LOG,)
    cancel = parse_question(source,answer([],replacement="lg:3"))
    assert cancel.long_goal.conditions == () and cancel.long_goal.replace_id == "lg:3"
    repeated = parse_question(source,answer([{"ref":"lg:3"},{"ref":"lg:3"}]))
    assert repeated.long_goal.conditions == (SOW,SOW)
    schema = question_payload(source,model="fixture",max_tokens=256)
    result = schema["response_format"]["schema"]["properties"]["result"]
    assert schema["max_tokens"]==256 and "long_goal" not in result["required"]
    intent_choices = result["properties"]["intent"]["anyOf"]
    assert [c["properties"]["kind"]["const"] for c in intent_choices] == ["LONG_GOAL", "REFLECT"]
    choices=intent_choices[0]["properties"]["proposal"]["anyOf"]
    refs=choices[0]["properties"]["steps"]["items"]["anyOf"]
    assert refs[0]["properties"]["ref"]["enum"]==["lg:1","lg:2","lg:3"]
    assert refs[1]["properties"]["ref"]["enum"]==["lg:1"]
    assert choices[1]["properties"]["replace_id"]["enum"]==["lg:3"]


@pytest.mark.parametrize("steps",[
    [{"ref":"lg:9"}],[{"ref":"lg:1","count":True}],[{"ref":"lg:1","count":0}],
    [{"ref":"lg:1","count":36*64+1}],[{"ref":"lg:2","count":1}],[],
    [{"ref":"lg:1"},{"ref":"lg:1"}],[{"ref":"lg:1","cell":[0,1,2]}],
    [{"ref":"lg:1"}]*13,[{"ref":"lg:1","count":"2"}],
])
def test_unpresented_or_invalid_condition_rejected(steps):
    assert parse_question(bound(),answer(steps)) is None


def test_exact_rendered_input_scope_and_replacement_required():
    with pytest.raises(ValueError,match="presented"):
        replace(bound(),prompt="{}")
    with pytest.raises(ValueError,match="presented"):
        replace(bound(),long_goal_options=(("lg:1",TABLE),))
    with pytest.raises(ValueError,match="scope"):
        replace(bound(),long_goal_scope=("other",1,"minecraft:overworld",2))
    with pytest.raises(ValueError,match="scope"):
        replace(bound(),long_goal_scope=None)
    assert parse_question(bound(),answer(replacement="lg:999")) is None
    assert parse_question(bound(),answer(purpose="x"*129)) is None
    assert parse_question(bound(),answer(maintain=["a"]*4)) is None
    assert parse_question(bound(),answer(maintain=["x"*65])) is None
    from relay_v02.prerequisites import ProductionRule, RequirementOption
    rule=RequirementOption(ProductionRule("bread","CRAFT","bread",(("wheat",3),)),"wheat",3,0)
    source=replace(bound(),next_goal_refs=(("req:1",rule),))
    assert parse_question(source,answer(next_goal_ref="req:1")) is None
    raw=json.loads(answer())
    raw["result"]["hypotheses"]=[dict(claim="something",prediction="something",check=dict(kind="ACT_OBSERVE",action_ref="act:1",expected_delta=1))]
    assert parse_question(bound(),json.dumps(raw)) is None


def test_old_question_and_imagine_do_not_allow_long_goal_reference():
    legacy=QuestionInput(REF,"hunger",1,2,"{}")
    assert parse_question(legacy,answer()) is None
    props=question_payload(legacy,model="fixture",max_tokens=256)["response_format"]["schema"]["properties"]["result"]["properties"]
    assert "long_goal" not in props
    old=parse_question(legacy,json.dumps(dict(result=dict(question="why?",hypotheses=[]))))
    assert old is not None and old.long_goal is None
    imagine=ImagineInput(REF,"imagine",1,2,"{}",IdleLandmark(("session",1)),0,(),())
    assert parse_imagine(imagine,answer()) is None


@pytest.mark.parametrize("mode",["current","changed","historical","hard"])
def test_execution_only_applies_current_exact_scope(mode):
    async def case():
        source=bound()
        reply=parse_question(source,answer())
        calls=[]
        saved=[]
        candidate=SimpleNamespace(goal_id="hunger",question_opening=1,question_depth=source.depth,missing_target=None)
        goal=SimpleNamespace()
        binding=SimpleNamespace(goal=goal,hard_revoked=mode=="hard",historical_reason="NEED_CHANGED" if mode=="historical" else None)
        run=Run(REF,{},question=binding)
        async def question(candidate_arg,ref,*,on_admit,**kwargs):
            assert candidate_arg is candidate and ref==REF
            on_admit()
            return reply
        cap=SimpleNamespace(
            bound_question_goal=lambda *args:None if mode in ("historical","hard") else goal,
            question_invalidation=lambda binding: "NEED_CHANGED",
            perception=SimpleNamespace(body_sequence=2),
            memory=SimpleNamespace(register_question=lambda r,**kw:saved.append((r,kw)) or "test-record"),
            long_goal_scope=lambda:SCOPE if mode!="changed" else ("session",1,"minecraft:overworld",3),
            offer_long_goal=lambda r:calls.append(r.long_goal) or True,
        )
        executor=SimpleNamespace(cognition=SimpleNamespace(stop=asyncio.Event(),question=question),
                                 capability=cap,_apply_question_understanding=lambda *args:None)
        result=await Execution._question(executor,run,candidate)
        if mode=="hard":
            assert result.reason=="STALE_QUESTION" and not saved and not calls
        elif mode=="historical":
            assert result.reason=="QUESTION_HISTORICAL" and not calls
            assert saved[0][0].long_goal==reply.long_goal and saved[0][1]=={"historical_reason":"NEED_CHANGED"}
        else:
            assert result.reason=="QUESTION_REGISTERED"
            assert saved[0][0].long_goal==reply.long_goal
            assert bool(calls)==(mode=="current")
            assert run.detail["long_goal_status"]==("OFFERED" if mode=="current" else "STALE_OR_INAPPLICABLE")
    asyncio.run(case())


def test_selected_condition_provenance_is_captured_before_terminal_observation():
    row={"plan_id":"lg:1","index":0,"state":"ACTIVE","current":{"kind":"inventory","subject":"oak_log","minimum":5}}
    cap=SimpleNamespace(perception=SimpleNamespace(sequence=8),
                        current=lambda **kwargs:{},
                        long_goal_provenance=lambda goal_id:(row,))
    executor=SimpleNamespace(capability=cap,_experience_scope=lambda:None)
    skill=SimpleNamespace(skill_id="DIG",operation="DIG",version=1,target="observed-cell")
    detail=Execution._detail(executor,REF,skill,"long_goal:CONDITION:123","A")
    row.update(index=1,state="WAITING_OBSERVATION")
    assert detail["long_goal_selection"][0]["index"]==0
    assert detail["long_goal_selection"][0]["state"]=="ACTIVE"
    assert "long_goal_selection" not in Execution._detail(executor,REF,skill,"other","A")


def test_long_goal_inventory_quantity_can_exceed_a_stack():
    parsed = parse_question(bound(), answer([{"ref": "lg:1", "count": 65}]))
    assert parsed is not None and parsed.long_goal.conditions[0].minimum == 65
    schema = question_payload(bound(), model="fixture", max_tokens=256)["response_format"]["schema"]
    assert '"maximum": 2304' in json.dumps(schema)
