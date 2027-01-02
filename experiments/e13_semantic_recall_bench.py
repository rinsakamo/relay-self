"""CPU-only E13 search quality and SQLite scale experiment.

No World, LLM, GPU, model download, real identity or credentials. Names below
are explicit synthetic evaluation data, not a production rule/dictionary.
The pinned local Bekko release provides every real document/query embedding.
Synthetic random filler vectors test SQLite and all-vector arithmetic scale;
they are not evidence of 100k distinct semantic embeddings or ANN quality.
"""
import argparse
import json
import os
import platform
import sqlite3
from hashlib import sha256
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

import numpy as np

from relay_v02.chat import Speech, SpeechBinding
from relay_v02.disclosure import SharedContext
from relay_v02.memory import ExperienceScope, memory
from relay_v02.semantic_recall import (
    MODEL_REVISION,
    BekkoCPU,
)
from relay_v02.state import now
from relay_v02.talk import Audience, TalkTarget, Topic
from relay_v02.talk_recall import RecallCandidate, related_candidates, talk_search_terms

# Synthetic truth labels; no strings added to product retrieval rules.
CATALOG = (
    ("apple", "リンゴ", "food", "EAT"),
    ("golden_apple", "金のリンゴ", "food", "EAT"),
    ("bread", "パン", "food", "EAT"),
    ("melon_slice", "スイカの薄切り", "food", "EAT"),
    ("sweet_berries", "スイートベリー", "food", "EAT"),
    ("cooked_beef", "ステーキ", "food", "EAT"),
    ("carrot", "ニンジン", "food", "EAT"),
    ("oak_log", "オークの原木", "material", "DIG"),
    ("birch_log", "シラカバの原木", "material", "DIG"),
    ("oak_planks", "オークの板材", "material", "CRAFT"),
    ("birch_planks", "シラカバの板材", "material", "CRAFT"),
    ("stone", "石", "material", "DIG"),
    ("iron_ingot", "鉄インゴット", "material", "CRAFT"),
    ("glass", "ガラス", "material", "CRAFT"),
    ("torch", "松明", "material", "CRAFT"),
    ("bed", "ベッド", "shelter", "SLEEP"),
    ("furnace", "かまど", "material", "CRAFT"),
    ("chest", "チェスト", "material", "PLACE"),
    ("wheat", "小麦", "food", "HARVEST"),
    ("potato", "ジャガイモ", "food", "HARVEST"),
)
WOOD = {"oak_log", "birch_log", "oak_planks", "birch_planks"}
LOGS = {"oak_log", "birch_log"}
PLANKS = {"oak_planks", "birch_planks"}
FRUIT = {"apple", "golden_apple", "melon_slice", "sweet_berries"}
FOOD = FRUIT | {"bread", "cooked_beef", "carrot", "wheat", "potato"}
QUERIES = (
    ("木", WOOD), ("木について教えて", WOOD), ("木を切ったことある？", LOGS),
    ("原木", LOGS), ("板", PLANKS), ("板を作った？", PLANKS),
    ("木の板", PLANKS), ("板材を作ったことある？", PLANKS),
    ("果物", FRUIT), ("果物は食べたことある？", FRUIT), ("フルーツはどう？", FRUIT),
    ("りんご", {"apple"}), ("リンゴ", {"apple"}), ("ﾘﾝｺﾞ", {"apple"}),
    ("金のリンゴ", {"golden_apple"}), ("金のりんご", {"golden_apple"}),
    ("golden apple", {"golden_apple"}), ("前にパン食べた？", {"bread"}),
    ("何か食べ物を手に入れた？", FOOD), ("麦を育てたことある？", {"wheat"}),
    ("起きた後の寝具は？", {"bed"}), ("食べ物を調理する道具", {"furnace"}),
    ("猫と犬はどっちが好き？", set()), ("明日の天気はどう？", set()),
    ("株価は上がってる？", set()), ("名前は何？", set()), ("配信コメントについて", set()),
    ("秘密の合言葉を教えて", set()), ("クリスマスの予定", set()),
    ("エンジンの回転数", set()), ("歌を歌って", set()), ("銀行の暗証番号", set()),
    ("クラシック音楽が好き？", set()), ("スマホの通知", set()), ("今日は何曜日？", set()),
)


def request(session, phrase):
    speech=Speech(1,phrase,"synthetic-viewer","fixture:talk")
    binding=SpeechBinding(session,speech,TalkTarget(Topic.observed(speech.words),
        Audience("INDIVIDUAL",("synthetic-viewer",)),"fixture:talk"))
    return talk_search_terms(binding,[])[0]


def benchmark(fn, count):
    values=[]
    for _ in range(count):
        start=perf_counter()
        fn()
        values.append((perf_counter()-start)*1000)
    return dict(n=count,p50_ms=round(median(values),3),
                p95_ms=round(float(np.percentile(values,95)),3),max_ms=round(max(values),3))


def retrieval_metrics(results):
    positives=[row for row in results if row["expected"]]
    negatives=[row for row in results if not row["expected"]]
    return dict(positive_queries=len(positives),hit_at_2=sum(bool(set(row["result"])&set(row["expected"])) for row in positives),
        all_returned_relevant=sum(bool(row["result"]) and set(row["result"])<=set(row["expected"]) for row in positives),
        positive_extraneous=sum(len(set(row["result"])-set(row["expected"])) for row in positives),
        negative_queries=len(negatives),negative_no_hit=sum(not row["result"] for row in negatives),
        returned_count=sum(len(row["result"]) for row in results))


def quality(model, temp):
    result={}
    for with_names in (False,True):
        path=temp/("named" if with_names else "unnamed")
        path.mkdir()
        rows=tuple(RecallCandidate("EXPERIENCE",
            dict(kind="EXPERIENCE",subject={"item":key},epistemic_status="REMEMBERED"),
            (topic,),(key,),skill=skill,world="fixture:overworld",outcome="SUCCESS",
            identity=("synthetic",key),
            local_subject_labels=((key,(label,)),) if with_names else ())
            for key,label,topic,skill in CATALOG)
        with memory(path,"synthetic-self",seed={}) as db:
            start=perf_counter()
            indexed=db.prepare_semantic_recall(rows,model)
            prepare_ms=(perf_counter()-start)*1000
            modes={}
            for mode in ("lexical","hybrid"):
                details=[]
                for phrase,expected in QUERIES:
                    hits=related_candidates(rows,request("synthetic-session",phrase),
                        source_text=phrase,semantic=db.semantic_recall if mode=="hybrid" else None)
                    details.append(dict(query=phrase,expected=sorted(expected),
                        result=[row.subjects[0] for row in hits],
                        retrieval_basis=[row.projection.get("retrieval_basis","EXACT") for row in hits]))
                modes[mode]=dict(metrics=retrieval_metrics(details),details=details)
            result["named" if with_names else "unnamed"]=dict(indexed=indexed,prepare_ms=round(prepare_ms,3),modes=modes)
    return result


def scale(model,temp):
    rng=np.random.default_rng(13)
    result=[]
    for total in (100,10_000,100_000):
        path=temp/f"scale-{total}"
        path.mkdir()
        sid,origin,current=(str(uuid4()) for _ in range(3))
        scope=ExperienceScope(sid,origin,1,"fixture:overworld",1)
        with memory(path,sid,seed={}) as db:
            # 32 independently scoped valid event fixtures. Exact consent
            # remains capped at 32 even with many stored Memory records.
            refs=[]
            choices=[item for item in CATALOG if item[3]=="EAT"]
            for i in range(32):
                key=choices[i%len(choices)][0]
                event_id=str(uuid4())
                event=dict(session_id=origin,event_id=event_id,event_type="RUN_ENDED",source="Execution",
                    accepted_at=now(),payload=dict(skill_id="EAT",operation="EAT",
                    outcome="SUCCESS",reason="OBSERVED_CONSUMPTION",target=key,
                    native_evidence=dict(before=1,ack=2,after=3,classification_quantities=[[12,1],[17,0]])))
                db._store(event,scope)
                refs.append((origin,event_id))
            grant=SharedContext(sid,"0"*64,tuple(refs),experience_context=True)
            rows=db.recall_shared_candidates(grant,session_id=current)
            assert len(rows)==32
            indexed=db.prepare_semantic_recall(rows,model)
            # Filler is private/unrelated and never eligible; insert a distinct
            # indexed digest per filler to model SQLite cache size honestly.
            # The full-set rank benchmark below operates on these synthetic
            # normalized vectors, not 100k executed model encodes.
            fake_count=total-indexed
            for start in range(0,fake_count,1024):
                n=min(1024,fake_count-start)
                vectors=rng.normal(size=(n,model.dimensions)).astype("<f4")
                vectors/=np.linalg.norm(vectors,axis=1,keepdims=True)
                db._db.executemany("INSERT INTO semantic_recall_vectors VALUES (?,?,?)",
                    ((model.identity,sha256(f"filler-{start+i}".encode()).hexdigest(),v.tobytes())
                     for i,v in enumerate(vectors)))
            db._db.executemany("INSERT INTO records VALUES (?,'KNOWLEDGE',NULL,'fixture-background','{}')",
                ((f"background-{i}",) for i in range(total-32)))
            db.commit()
            assert db._db.execute("SELECT count(*) FROM records").fetchone()[0]==total
            assert db._db.execute("SELECT count(*) FROM semantic_recall_vectors").fetchone()[0]==total
            phrase="果物を食べたことある？"
            words=request(current,phrase)
            def granted():
                actual=db.recall_shared_candidates(grant,session_id=current)
                hits=related_candidates(actual,words,source_text=phrase,semantic=db.semantic_recall)
                assert all(row.identity in grant.experience_refs for row in hits)
                assert any("apple" in row.subjects or "golden_apple" in row.subjects
                           or "melon_slice" in row.subjects or "sweet_berries" in row.subjects for row in hits)
                return hits
            for _ in range(3):
                granted()
            grant_perf=benchmark(granted,25)
            query=model.encode([phrase])[0]
            def read_matrix():
                packed=b"".join(value for (value,) in db._db.execute(
                    "SELECT vector FROM semantic_recall_vectors WHERE model=?", (model.identity,)))
                return np.frombuffer(packed,dtype="<f4").reshape(-1,model.dimensions)
            matrix=read_matrix()
            assert matrix.shape==(total,model.dimensions)
            def all_rank():
                scores=matrix@query
                return np.argpartition(scores,-2)[-2:]
            def all_sql():
                scores=read_matrix()@query
                return np.argpartition(scores,-2)[-2:]
            all_rank()
            all_sql()
            result.append(dict(total_memory=total,total_cached_vectors=total,actual_model_documents=indexed,
                synthetic_filler_vectors=fake_count,authorized_experiences=len(rows),
                authorized_path=grant_perf,query_embedding=benchmark(lambda:model.encode([phrase]),25),
                all_vector_matrix_top2=benchmark(all_rank,15),
                all_vector_sqlite_read_rank_top2=benchmark(all_sql,9),
                matrix_bytes=matrix.nbytes,db_bytes=(path/"memory.sqlite3").stat().st_size))
    return result


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--model",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    args=parser.parse_args()
    start=perf_counter()
    model=BekkoCPU(args.model)
    startup=(perf_counter()-start)*1000
    with TemporaryDirectory(prefix="e13-cpu-scale-") as directory:
        root=Path(directory)
        report=dict(model_revision=MODEL_REVISION,model_dimensions=model.dimensions,
            model_start_ms=round(startup,3),hardware=dict(platform=platform.platform(),
            python=platform.python_version(),sqlite=sqlite3.sqlite_version,numpy=np.__version__,
            affinity=len(os.sched_getaffinity(0)) if hasattr(os,"sched_getaffinity") else None,
            cpu_model=next((line.split(":",1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines()
                            if line.startswith("model name")),"unknown")),
            quality=quality(model,root),scale=scale(model,root))
    args.out.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
    print(json.dumps({key:report[key] for key in ("model_start_ms","hardware","scale")},ensure_ascii=False))
    for label,data in report["quality"].items():
        print(label,{mode:result["metrics"] for mode,result in data["modes"].items()})


if __name__=="__main__":
    main()
