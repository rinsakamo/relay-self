"""RT04, RT11. Keep the directory lock through the entire launcher lifetime."""

import fcntl
import json
import logging
import os
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from .long_goal import LongGoalBook
from .memory import innate_profile, memory
from .state import Continuity, Soul, Understanding, now, require, valid_id, valid_time


@contextmanager
def exclusive(root: Path, *, create=False, restoring=False):
    if create:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW
    with os.fdopen(os.open(root / "self.lock", flags, 0o600), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("individual already locked") from exc
        if not restoring:
            require(not (root / "restore.incomplete").exists(), "explicit restore incomplete")
        if create:
            require(
                all(p.name == "self.lock" for p in root.iterdir()), "individual directory not empty"
            )
        yield


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def read_json(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    require(isinstance(data, dict), "expected JSON object")
    return data


def versioned(data):
    return type(data.get("format_version")) is int and data["format_version"] == 1


@dataclass
class Individual:
    root: Path
    self_id: str
    soul: Soul
    understanding: Understanding
    continuity: Continuity
    generation: int = 0
    current: str = "save_b.json"
    unreadable_slots: set[str] = field(default_factory=set, repr=False)
    # In-memory publication cut: reviews applied after a JSON snapshot has
    # already been captured cannot belong to that generation.
    checkpoint_generation: int | None = field(default=None, repr=False, compare=False)
    long_goals: LongGoalBook = field(default_factory=LongGoalBook, repr=False, compare=False)

    @property
    def dream_review_generation(self):
        return max(self.generation, self.checkpoint_generation or 0)

    def snapshot(self):
        return dict(
            format_version=1,
            self_id=self.self_id,
            generation=self.generation + 1,
            saved_at=now(),
            understanding=self.understanding.export(),
            continuity=self.continuity.export(),
            long_goals=self.long_goals.export(),
        )

    def save(self, db, data):
        target = "save_a.json" if self.current == "save_b.json" else "save_b.json"
        if target in self.unreadable_slots:
            # Open failure did not establish ownership or age. Never overwrite blind.
            try:
                existing = read_json(self.root / target)
            except (FileNotFoundError, ValueError, RecursionError):
                pass  # gone or now demonstrably malformed
            else:
                if "self_id" in existing:
                    require(existing["self_id"] == self.self_id, "foreign Save Point")
                generation = existing.get("generation")
                require(
                    type(generation) is not int or generation <= self.generation,
                    "a newer Save Point became readable; restart before saving",
                )
        # IMP48: fsync JSON, then commit Memory, then publish the other slot.
        with NamedTemporaryFile(
            dir=self.root, mode="w", encoding="utf-8", delete_on_close=False
        ) as file:
            json.dump(data, file, ensure_ascii=False, allow_nan=False)
            file.flush()
            os.fsync(file.fileno())
            file.close()
            db.commit()
            os.replace(file.name, self.root / target)
            sync_dir(self.root)
        self.current = target
        self.generation += 1
        self.unreadable_slots.discard(target)


def create(root, soul_text, texts, world="mock"):
    soul = Soul(soul_text)
    seed = innate_profile(world)
    with exclusive(root, create=True):
        identity = str(uuid4())
        state = Individual(root, identity, soul, Understanding.initial(texts), Continuity())
        meta = dict(format_version=1, self_id=identity, created_at=now())
        for filename, value in [("self.json", json.dumps(meta)), ("soul.txt", soul.text)]:
            with (root / filename).open("x", encoding="utf-8") as file:
                file.write(value)
                file.flush()
                os.fsync(file.fileno())
        with memory(root, identity, seed=seed, seed_profile=world) as db:
            state.save(db, state.snapshot())
        return identity


def prepare_world_classification(root, world):
    """Explicit offline preparation. Existing Self and its save slots are unchanged."""
    require(world == "minecraft", "unsupported classification migration")
    with exclusive(root):
        state = restore(root)
        with memory(root, state.self_id) as db:
            return db.prepare_world_classification(world)


def import_external_knowledge(root, rows):
    """Offline operator import; preserve Self, Soul and existing Save Points."""
    with exclusive(root):
        state = restore(root)
        with memory(root, state.self_id) as db:
            ids = db.import_external_knowledge(rows)
            db.commit()
            return ids


def restore(root):
    meta = read_json(root / "self.json")
    require(
        versioned(meta) and valid_id(meta.get("self_id")) and valid_time(meta.get("created_at")),
        "invalid self.json",
    )
    identity = meta["self_id"]
    soul = Soul((root / "soul.txt").read_bytes().decode())
    best = None
    unreadable_slots = set()
    for filename in ("save_a.json", "save_b.json"):
        try:
            data = read_json(root / filename)
        except (FileNotFoundError, ValueError, RecursionError):
            continue
        except OSError:
            unreadable_slots.add(filename)
            logging.warning("Save slot %s unreadable; checking the other generation", filename)
            continue
        # Foreign data is a mix-up, never silently overwrite it on the next save.
        if "self_id" in data:
            require(data["self_id"] == identity, "foreign Save Point")
        try:
            require(
                versioned(data) and data["self_id"] == identity and valid_time(data["saved_at"])
            )
            gen = data["generation"]
            require(type(gen) is int and gen > 0)
            candidate = Individual(
                root,
                identity,
                soul,
                Understanding.restore(data["understanding"]),
                Continuity.restore(data["continuity"]),
                gen,
                filename,
                long_goals=LongGoalBook.restore(data['long_goals']) if 'long_goals' in data else LongGoalBook(),
            )
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if best is None or gen > best.generation:
            best = candidate
    require(best is not None, "no valid Save Point")
    best.unreadable_slots = unreadable_slots
    return best
