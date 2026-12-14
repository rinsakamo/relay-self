import asyncio
import json
import sqlite3
from contextlib import closing, contextmanager
from threading import Lock
from uuid import uuid4

from .state import require


class Memory:
    def __init__(self, db):
        self._db = db
        self._lock = Lock()
        self.queue = asyncio.Queue(maxsize=64)
        self.dropped = 0

    def accept(self, event):
        if event["event_type"] in ("RUN_ENDED", "BODY_DIED", "BODY_RESTORED"):
            try:
                self.queue.put_nowait(event)
            except asyncio.QueueFull:
                self.dropped += 1

    def _store(self, event):
        key = event["session_id"] + ":" + event["event_id"]
        with self._lock:
            self._db.execute(
                """INSERT INTO records VALUES (?, 'EXPERIENCE', ?, 'Continuity', ?)
                   ON CONFLICT(id) DO NOTHING""",
                (key, event["payload"]["target"], json.dumps(event, ensure_ascii=False)),
            )

    async def consume(self):
        while (event := await self.queue.get()) is not None:
            write = asyncio.create_task(asyncio.to_thread(self._store, event))
            try:
                await asyncio.shield(write)
            except asyncio.CancelledError:
                await write
                raise

    def commit(self):
        with self._lock:
            self._db.commit()

    def inspect(self, record_id):
        with self._lock:
            row = self._db.execute(
                "SELECT kind,payload FROM records WHERE id=?", (record_id,)
            ).fetchone()
        return {"kind": row[0], "payload": json.loads(row[1])} if row else None

    def classify(self, target_type):
        with self._lock:
            row = self._db.execute(
                "SELECT payload FROM records WHERE kind='CLASSIFICATION' AND target_type=?",
                (target_type,),
            ).fetchone()
        return json.loads(row[0])["category"] if row else "Unknown"


INNATE = {"mock": {"apple": "Food", "bread": "Food", "player": "Person", "zombie": "HostileEntity"}}


@contextmanager
def memory(root, self_id, *, seed=None):
    path = root / "memory.sqlite3"
    if seed is not None:
        path.touch(exist_ok=False)
    # mode=rw never creates a missing DB on restart.
    with closing(
        sqlite3.connect(path.absolute().as_uri() + "?mode=rw", uri=True, check_same_thread=False)
    ) as db:
        db.execute("PRAGMA synchronous=FULL")
        if seed is not None:
            db.execute("CREATE TABLE identity(self_id TEXT PRIMARY KEY, format_version INTEGER)")
            db.execute("INSERT INTO identity VALUES (?,1)", (self_id,))
            db.execute("""CREATE TABLE records(
                id TEXT PRIMARY KEY, kind TEXT NOT NULL, target_type TEXT,
                source TEXT NOT NULL, payload TEXT NOT NULL CHECK(json_valid(payload)))""")
            db.execute("""CREATE UNIQUE INDEX classification ON records(target_type)
                        WHERE kind='CLASSIFICATION'""")
            db.executemany(
                "INSERT INTO records VALUES (?,'CLASSIFICATION',?,'INNATE',?)",
                (
                    (str(uuid4()), target, json.dumps({"category": category}))
                    for target, category in seed.items()
                ),
            )
        require(db.execute("PRAGMA quick_check").fetchall() == [("ok",)], "corrupt Memory")
        require(
            db.execute("SELECT self_id,format_version FROM identity").fetchall() == [(self_id, 1)],
            "Memory identity or version mismatch",
        )
        db.execute("SELECT id, kind, target_type, source, payload FROM records LIMIT 0")
        yield Memory(db)
