"""Mid-save restart: disarmed paired copy and existing Runtime entry."""
import asyncio
import fcntl
import gzip
import json
import shutil
import sqlite3
import subprocess
import sys
from hashlib import md5, sha256
from time import time_ns
from uuid import UUID, uuid4

import pytest

from adapters.mineflayer.v02_effects import EffectJournal
from relay_v02.backup import NORMAL, online_backup
from relay_v02.minecraft_dev import DevStartup
from relay_v02.perception import Frame, State
from relay_v02.plugins import Ref, SurvivalWorld
from relay_v02.storage import create, restore
from relay_v02.studio_viewer_store import StudioViewerStore
from test_v02_a2 import Trace, until
from test_v02_b1_stop import events, started
from test_v02_c2_question import QuestionBackend
from tools.v02_prepare_minecraft_resume import prepare

BOT = "ResumeBot"
STUDIO = "studio-fixture"


def paper_fixture(paper):
    paper.mkdir()
    (paper/"paper.jar").write_bytes(b"fixture, never executed")
    (paper/"eula.txt").write_text("eula=true\n")
    (paper/"server.properties").write_text(
        "server-ip=127.0.0.1\nserver-port=25667\nonline-mode=false\nlevel-name=world\n"
        "enable-rcon=false\nenable-query=false\nenable-jmx-monitoring=false\n")
    for name in ("world","world_nether","world_the_end"):
        level = paper/name
        level.mkdir()
        (level/"session.lock").write_bytes(b"old-java-lease")
        (level/"uid.dat").write_bytes(uuid4().bytes)
        (level/"level.dat").write_bytes(gzip.compress(b"\x0a\x00\x00\x00"))
        (level/"region").mkdir()
        (level/"region"/"r.0.0.mca").write_bytes(name.encode())
    player = UUID(bytes=md5(("OfflinePlayer:"+BOT).encode(), usedforsecurity=False).digest(),version=3)
    (paper/"world"/"playerdata").mkdir()
    (paper/"world"/"playerdata"/f"{player}.dat").write_bytes(gzip.compress(b"\x0a\x00\x00\x00"))
    (paper/"logs").mkdir()
    (paper/"logs"/"latest.log").write_text("old process diagnostic")
    return player


async def interrupted_checkpoint(root, copy):
    """Create an actual in-flight QUESTION checkpoint, then stop the fixture.

    Preserve the already published cut before its later terminal (rather
    than rewriting a Run or inventing a failure). The caller subsequently
    receives the offline copy to stage, with an expired request in history.
    """
    sid=create(root,"同じリルム",["私は箱を覚えている。"])
    EffectJournal.create(root/"world.sqlite3",sid)
    backend=QuestionBackend(mode="hold")
    body=SurvivalWorld(health=20,hunger=20,bread=1,apple=0)
    stop,worker,session=await started(root,backend,body)
    try:
        body.hunger, body.bread=12,0
        await session.perception.wait_through(body.publish())
        await until(backend.dispatched.is_set)
        started_run=events(session,"RUN_STARTED")[0]
        assert started_run["skill_id"]=="QUESTION" and not events(session,"RUN_ENDED")
        assert session.persistence.accept("save",False)["status"]=="ACCEPTED"
        await until(lambda:(session.persistence.last or {}).get("status")=="SUCCESS")
        copy.mkdir(mode=0o700)
        for name in (*NORMAL,"world.sqlite3"):
            if name=="memory.sqlite3":
                online_backup(root/name,copy/name)
            elif (root/name).is_file():
                shutil.copyfile(root/name,copy/name)
        (copy/"self.lock").touch(mode=0o600)
        checkpoint=restore(copy)
        assert checkpoint.generation==2 and not any(
            e["event_type"]=="RUN_ENDED" for e in checkpoint.continuity.history)
        return checkpoint, session.session_id, started_run
    finally:
        backend.release.set()
        stop.set()
        await asyncio.wait_for(worker,4)


def digest_tree(root):
    return {str(x.relative_to(root)):sha256(x.read_bytes()).hexdigest()
            for x in root.rglob("*") if x.is_file()}


def test_stopped_checkpoint_restarts_same_self_and_world_copy_without_old_request(tmp_path):
    async def run():
        source=tmp_path/"old-self"
        previous,old_session,old_run=await interrupted_checkpoint(tmp_path/"original-runtime",source)
        paper=tmp_path/"paper"
        player=paper_fixture(paper)
        registry=StudioViewerStore(source,previous.self_id,STUDIO)
        viewers={"a"*32:{"actor":"b"*32,"display_name":"ナナ"}}
        registry.load()
        registry.replace({},viewers)
        (source/"old-cookie-secret.txt").write_text("not an exported session")
        before=digest_tree(tmp_path)
        dst=tmp_path/"restarted"
        cli=subprocess.run([sys.executable,"-m","tools.v02_prepare_minecraft_resume",
            "--self",str(source),"--paper",str(paper),"--destination",str(dst),
            "--username",BOT,"--generation","2","--studio-world",STUDIO],
            text=True,capture_output=True,timeout=10)
        assert cli.returncode==0,cli.stderr
        result=json.loads((dst/"resume-manifest.json").read_text())
        assert result["status"]=="DISARMED_COPY_READY" and result["generation"]==2
        assert result["viewer_registry_copied"] and result["physical_ledger_ready"]
        assert result["levels"]==["world","world_nether","world_the_end"]
        assert (dst/"paper"/"world"/"uid.dat").read_bytes()==(paper/"world"/"uid.dat").read_bytes()
        assert (dst/"paper"/"world"/"playerdata"/f"{player}.dat").read_bytes()==(
            paper/"world"/"playerdata"/f"{player}.dat").read_bytes()
        assert not (dst/"paper"/"world"/"session.lock").exists()
        assert not (dst/"paper"/"logs").exists()
        assert not (dst/"self"/"old-cookie-secret.txt").exists()
        assert StudioViewerStore(dst/"self",previous.self_id,STUDIO).load()==viewers
        assert restore(dst/"self").continuity.export()==previous.continuity.export()
        # The genuine DEV factory opens the existing copied ledger, never
        # provisions/reset it. Native is still disarmed in this CPU test.
        dev=DevStartup(25667,BOT,frozenset({"MOVE"}),"off","observed_steps")
        live=dev.body(dst/"self")
        assert live.journal.ready() and live._session is None
        # Use the real Runtime start path, with a synthetic independently
        # observed Body rather than requiring Paper/Gemma on the test host.
        backend=Trace("B")
        body=SurvivalWorld(health=20,hunger=8,bread=0,apple=1)
        stop,worker,s=await started(dst/"self",backend,body)
        try:
            assert s.session_id!=old_session and s.individual.self_id==previous.self_id
            assert s.individual.soul==previous.soul and s.individual.understanding==previous.understanding
            assert s.individual.continuity.history[:-1]==previous.continuity.history
            assert not s.execution.runs
            late=Frame(previous.self_id,old_session,999,time_ns()//1_000_000,
                       (State("BodyHunger",1),State("Inventory",1,"bread")))
            body.frames.put_nowait(late)
            fresh=body.publish()
            await s.perception.wait_through(fresh)
            assert s.perception.get("BodyHunger").state.value==8
            assert s.perception.get("Inventory","bread").state.value==0
            ref=Ref(previous.self_id,old_session,old_run["run_id"],old_run["request_id"])
            assert (await body.operate("EAT","apple",ref)).reason=="STALE"
            await until(lambda: len(backend.prompts)>=1 and s.execution.defers==1)
            assert backend.prompts[0]["current"]["hunger"]==8
            assert not events(s,"RUN_STARTED")
            assert s.memory.inspect(old_run["request_id"]) is None
        finally:
            stop.set()
            await asyncio.wait_for(worker,4)
        assert restore(dst/"self").generation==3
        assert before=={key:sha256((tmp_path/key).read_bytes()).hexdigest() for key in before}
    asyncio.run(run())


@pytest.fixture
def saved(tmp_path):
    root=tmp_path/"source"
    asyncio.run(interrupted_checkpoint(tmp_path/"online-fixture",root))
    paper=tmp_path/"paper"
    paper_fixture(paper)
    return root,paper,tmp_path/"copy"


@pytest.mark.parametrize("problem",[
    "generation","unresolved","foreign","missing_player","incomplete_prefix",
    "symlink","existing_output","missing_uid","busy_self","busy_paper",
])
def test_ineligible_sources_never_prepare_or_change_originals(saved,problem):
    source,paper,dst=saved
    handles=[]
    generation=2
    if problem=="generation":
        generation=3
    elif problem=="unresolved":
        with sqlite3.connect(source/"world.sqlite3") as db:
            db.execute("INSERT INTO moves VALUES (?,?,?,?,?,'PREPARED_UNRESOLVED',NULL)",
                       ("request","session","native","run","forward"))
    elif problem=="foreign":
        with sqlite3.connect(source/"world.sqlite3") as db:
            db.execute("UPDATE identity SET self_id='foreign'")
    elif problem=="missing_player":
        next((paper/"world"/"playerdata").glob("*.dat")).unlink()
    elif problem=="incomplete_prefix":
        file=source/restore(source).current
        data=json.loads(file.read_text())
        data["memory_checkpoint"]["status"]="INCOMPLETE"
        data["memory_checkpoint"]["dropped"]=1
        file.write_text(json.dumps(data))
    elif problem=="symlink":
        (paper/"world"/"region"/"linked").symlink_to(source/"self.json")
    elif problem=="existing_output":
        dst.mkdir()
        (dst/"keep.txt").write_text("existing")
    elif problem=="missing_uid":
        (paper/"world"/"uid.dat").unlink()
    else:
        path=source/"self.lock" if problem=="busy_self" else paper
        # Separate open descriptions conflict with the preparation's shared lease.
        import os
        fd=os.open(path,os.O_RDONLY)
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        handles.append(fd)
    before=(digest_tree(source),digest_tree(paper))
    try:
        with pytest.raises((OSError,ValueError,RuntimeError,sqlite3.Error)):
            prepare(source,paper,dst,username=BOT,generation=generation)
    finally:
        import os
        for fd in handles:
            os.close(fd)
    assert (digest_tree(source),digest_tree(paper))==before
    if problem=="existing_output":
        assert (dst/"keep.txt").read_text()=="existing"
    else:
        assert not dst.exists()
