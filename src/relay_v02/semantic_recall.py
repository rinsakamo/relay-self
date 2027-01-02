"""Optional CPU semantic ranking and evidence-bound associative recall.

These are disposable search indexes in the existing Memory database. Neither
similarity nor a linked name establishes identity, truth, permission, or
present World state. No network/download or generative inference at runtime.
"""
import json
import os
from collections import Counter
from dataclasses import replace
from datetime import datetime
from hashlib import sha256
from math import isfinite, log1p
from pathlib import Path
from re import findall
from threading import Lock
from unicodedata import category, normalize

from .experience_confidence import decayed_weight
from .shared_reply import _ACTION_WORDS

MODEL_REVISION = "c721113d59a1d91b447450324f51c4b3332c924a"
MODEL_FILES = {
    "openvino/openvino_model.xml": "087070db9d3f9fbf00b61bd672aac28f046b316db5b073a4c25086ad1ce7d9e6",
    "openvino/openvino_model.bin": "03330e53ab0dd085ff7e24e0dceb9669177f06414657b76276c130eb9e40d53a",
    "tokenizer.json": "8bd47075711f75a143d1b78e01a41cc65c1c591b00d3cfeffc23db07adce1392",
}
DIMENSIONS = 128
MIN_SIMILARITY = .34
SIMILARITY_WINDOW = .10
ASSOCIATION_MIN_SIMILARITY = .25
ASSOCIATION_WINDOW = .20
ASSOCIATION_HALF_LIFE_MS = 30 * 24 * 60 * 60 * 1000
MIN_ASSOCIATION_WEIGHT = .25
# Typed item roles already backed by measured EXPERIENCE projections. No
# game taxonomy, person's name, conversation content or free-text concept ID.
ITEM_ROLES = frozenset(("item", "material", "product"))
MAX_RECALL_CUES = 3
MAX_RECALL_CUE_CHARS = 64
_KANA_TRANSLATION = {code: code-0x60 for code in range(0x30a1, 0x30f7)}


def validate_cues(rows, allowed):
    """Opaque retrieval hints bound to presented source IDs, never facts."""
    return (type(rows) is tuple and len(rows) <= len(allowed)
            and all(type(pair) is tuple and len(pair) == 2 and type(pair[0]) is str
                    and pair[0] in allowed and type(pair[1]) is tuple
                    and 1 <= len(pair[1]) <= MAX_RECALL_CUES
                    and all(type(cue) is str and 0 < len(cue) <= MAX_RECALL_CUE_CHARS
                            and cue == cue.strip() and any(ch.isalnum() for ch in cue)
                            and all(category(ch)[0] != "C" for ch in cue)
                            for cue in pair[1]) and len(set(pair[1])) == len(pair[1])
                    for pair in rows)
            and len({pair[0] for pair in rows}) == len(rows))


def cue_source_digest(record_id, projection):
    # Exact immutable source projection fields only: no current state, cue,
    # source ID aliases, timestamp, or scope inferred from a generated string.
    evidence = {key: projection.get(key) for key in
                ("skill", "outcome", "reason", "subject", "observed_types", "changes")}
    return sha256(json.dumps([record_id, evidence], ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _grams(text):
    text = normalize("NFKC", text).casefold().translate(_KANA_TRANSLATION)
    return {word[start:start + size] for word in findall(r"[\w]+", text)
            for size in (2, 3) for start in range(len(word) - size + 1)}


def rare_overlap(query, docs):
    """Scarce Unicode 2/3-grams across the authorized bounded candidate set.
    No global statistics, new dictionary, or exact-match authority."""
    terms = _grams(query)
    grams = [_grams(text) for text in docs]
    if not terms:
        return [0.] * len(grams)
    frequency = Counter(term for doc in grams for term in doc)
    weights = {term: log1p((len(grams) - frequency[term] + .5) / (frequency[term] + .5))
               for term in terms}
    denominator = sum(weights.values())
    return [sum(weights[term] for term in terms & doc) / denominator for doc in grams]


class BekkoCPU:
    """Pinned MIT Bekko a8m, official OpenVINO CPU variant, mask mean pooling.

    The release is prefix-free. Truncate/renormalize to 128 dimensions as
    documented by the author; the local search index is explicitly versioned.
    """

    identity = f"bekko-a8m:{MODEL_REVISION}:openvino:mean:{DIMENSIONS}:v2"
    dimensions = DIMENSIONS

    def __init__(self, directory):
        # Official openvino_telemetry 2026.5.1 honors this before setup
        # and on every send. Opt out process-locally, before any import;
        # retain it for possible runtime shutdown handlers as well.
        os.environ["OPENVINO_TELEMETRY_OPTOUT"] = "1"
        os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
        directory = Path(directory)
        for name, expected in MODEL_FILES.items():
            with (directory / name).open("rb") as stream:
                digest = sha256()
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() != expected:
                raise ValueError("incompatible Bekko model artifact")
        import numpy as np
        from openvino import Core
        from tokenizers import Tokenizer

        self._np = np
        self._tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
        self._tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")
        self._tokenizer.enable_truncation(max_length=128)
        self._model = Core().compile_model(str(directory / "openvino/openvino_model.xml"), "CPU", {
            "INFERENCE_NUM_THREADS": 2, "PERFORMANCE_HINT": "LATENCY",
        })
        self._lock = Lock()

    def encode(self, texts):
        np = self._np
        with self._lock:
            encoded = self._tokenizer.encode_batch(list(texts))
            ids = np.asarray([x.ids for x in encoded], dtype=np.int64)
            mask = np.asarray([x.attention_mask for x in encoded], dtype=np.int64)
            hidden = self._model({"input_ids": ids, "attention_mask": mask})[0]
            vectors = (hidden[:, :, :self.dimensions] * mask[:, :, None]).sum(axis=1)
            vectors /= np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-12)
            return np.asarray(vectors, dtype="<f4")


def candidate_type_text(row):
    """A constant-size facet of the existing typed provenance.

    A query may ask broadly for a source category (e.g. what was learned
    from guides) rather than name a record subject. The long document's
    concrete subject can dilute that request; one cached type vector per
    category retains the meaning without inventing a keyword dictionary.
    """
    if row.kind == "EXPERIENCE":
        return "自分が実際に行った過去の行動、体験。"
    if row.kind == "KNOWLEDGE":
        return "手引きから学んだ知識、説明書、教わったこと。"
    return ""


def candidate_text(row):
    """Only fields from an independently granted, typed projection.

    No hidden identifier, world detail, actor name, raw event or private
    alias is pulled from another record to enrich a sentence.
    """
    # Encode the existing typed *meaning* along with literal subjects. These
    # are type descriptions, not query aliases or evidence of a new event.
    # The source and optional world/time fields are already in this exact
    # granted projection; never fetch them from an unshared record.
    components = []
    if row.kind == "EXPERIENCE":
        components.extend(("自分が実際に行った過去の行動・体験", "my firsthand past experience"))
        if row.skill in _ACTION_WORDS:
            components.extend(_ACTION_WORDS[row.skill])
    elif row.kind == "KNOWLEDGE":
        components.extend(("教わった知識・手引き・説明", "knowledge learned from guidance"))
        components.extend((row.projection.get("source"), row.projection.get("condition"),
                           row.projection.get("domain")))
    if row.projection.get("observed_level") is not None:
        components.append(row.projection["observed_level"])
    for key in row.subjects:
        if key:
            components.append(key.replace("_", " "))
    for key, names in row.local_subject_labels:
        if key in row.subjects:
            components.extend(names)
    for field, key, names in row.labels:
        if field == "subject" and key in row.subjects or field == "topic" and key in row.topics:
            components.extend(names)
    components.extend(row.topics)
    if row.skill:
        components.append(row.skill)
    if type(row.projection.get("text")) is str:
        components.append(row.projection["text"])
    return " ".join(dict.fromkeys(normalize("NFKC", part) for part in components
                                  if type(part) is str and part.strip()))[:1024]


def candidate_record_id(row):
    # Source IDs are internal only, not searchable text.
    if row.kind == "EXPERIENCE" and len(row.identity) == 2:
        return ":".join(row.identity)
    return None


def _item_subjects(row):
    if row.kind != "EXPERIENCE":
        return frozenset()
    return frozenset(value for role, value in row.projection.get("subject", {}).items()
                     if role in ITEM_ROLES and value in row.subjects)


def create_indexes(db):
    db.execute("""CREATE TABLE IF NOT EXISTS semantic_recall_vectors(
        model TEXT NOT NULL, digest TEXT NOT NULL, vector BLOB NOT NULL,
        PRIMARY KEY(model, digest))""")
    db.execute("""CREATE TABLE IF NOT EXISTS memory_association_evidence(
        evidence TEXT NOT NULL REFERENCES records(id), level TEXT NOT NULL,
        material TEXT NOT NULL, product TEXT NOT NULL, observed_at TEXT NOT NULL,
        PRIMARY KEY(evidence, level, material, product))""")
    db.execute("""CREATE TABLE IF NOT EXISTS memory_recall_cues(
        evidence TEXT NOT NULL REFERENCES records(id), digest TEXT NOT NULL,
        cue TEXT NOT NULL, PRIMARY KEY(evidence, digest, cue))""")


def dream_associations(experience):
    """Learn a directed relation only from an independently measured DREAM source.

    Review couples already checked material consumption and product gain in
    the same experience. Free-text DREAM speculation and mere co-presentation
    of two unrelated records never produce a stronger link.
    """
    target, facts = dict(experience.target), dict(experience.facts)
    material, product = target.get("material"), target.get("product")
    counts = tuple(facts.get(name) for name in (
        "material_before", "material_after", "product_before", "product_after"))
    if (experience.outcome != "SUCCESS" or not experience.observed_level
            or not material or not product or material == product
            or not all(type(n) is int and n >= 0 for n in counts)
            or not counts[0] > counts[1] or not counts[2] < counts[3]):
        return ()
    return ((experience.record_id, experience.observed_level, material, product, experience.at),)


def association_weights(eligible, evidence_rows, at):
    """Evidence contributes once and only when its exact projected source is
    also authorized. World-level scope cannot be inferred when hidden.
    """
    if type(at) is not str:
        return {}
    current = datetime.fromisoformat(at)
    if current.tzinfo is None:
        return {}
    granted = {candidate_record_id(row): row for row in eligible if candidate_record_id(row)}
    strengths, seen = {}, set()
    for record_id, world, material, product, observed in evidence_rows:
        row = granted.get(record_id)
        if row is None or row.world != world or not row.world:
            continue
        subject = row.projection.get("subject", {})
        changes = row.projection.get("changes", {})
        if (subject.get("material") != material or subject.get("product") != product
                or row.outcome != "SUCCESS" or not material or not product or material == product
                or not {"material", "product"} <= changes.keys()):
            continue
        try:
            if (not changes["material"]["before"] > changes["material"]["after"]
                    or not changes["product"]["before"] < changes["product"]["after"]
                    or datetime.fromisoformat(observed) != datetime.fromisoformat(row.timestamp)):
                continue
            key = (world, material, product)
            if (record_id, key) in seen:
                continue
            seen.add((record_id, key))
            elapsed = (current - datetime.fromisoformat(observed)).total_seconds() * 1000
            if elapsed < 0:
                continue
            strengths[key] = strengths.get(key, 0.) + decayed_weight(
                1, elapsed, half_life_ms=ASSOCIATION_HALF_LIFE_MS)
        except (ValueError, KeyError, TypeError, OverflowError):
            continue
    return {key: weight for key, weight in strengths.items() if weight >= MIN_ASSOCIATION_WEIGHT}


def _hint(row, basis):
    return replace(row, projection={**row.projection, "retrieval_basis": basis})


def type_supported_score(content, category):
    # Both signals must qualify: the existing weaker content threshold and
    # a positive type match. Never rerank already qualified record content
    # or allow type similarity alone to manufacture an unrelated match.
    content, category = float(content), float(category)
    if ASSOCIATION_MIN_SIMILARITY <= content < MIN_SIMILARITY <= category:
        return min(category, content + SIMILARITY_WINDOW)
    return content


def select_semantic(rows, scores, strengths, *, limit=2):
    """One directly related seed, at most one one-hop relation or further
    high-scoring candidate. A semantic hit is explicitly not identity proof.
    """
    ordered = sorted(((float(score), row.timestamp, row.identity, row)
                      for row, score in zip(rows, scores, strict=True)
                      if isfinite(float(score)) and float(score) >= ASSOCIATION_MIN_SIMILARITY),
                     key=lambda item: item[:3], reverse=True)
    if not ordered or limit < 1 or ordered[0][0] < MIN_SIMILARITY:
        return ()
    best, _, _, seed = ordered[0]
    selected = [_hint(seed, "SEMANTIC_CANDIDATE")]
    if limit == 1:
        return tuple(selected)
    # A linked second candidate must still be relevant and in the authorized
    # set. No expansion through an ungranted intermediate or a second hop.
    seed_items = _item_subjects(seed)
    linked = []
    for score, timestamp, identity, row in ordered[1:]:
        if score < best - ASSOCIATION_WINDOW:
            continue
        linked_weight = 0.
        if row.world and row.world == seed.world:
            items = _item_subjects(row) - seed_items
            for (world, left, right), strength in strengths.items():
                if world == row.world and ((left in seed_items and right in items)
                                             or (right in seed_items and left in items)):
                    linked_weight = max(linked_weight, strength)
        if linked_weight:
            linked.append((linked_weight, score, timestamp, identity, row))
    if linked:
        row = max(linked, key=lambda item: item[:4])[-1]
        selected.append(_hint(row, "ASSOCIATIVE_CANDIDATE"))
    else:
        for score, _, _, row in ordered[1:]:
            if score < max(MIN_SIMILARITY, best - SIMILARITY_WINDOW):
                break
            selected.append(_hint(row, "SEMANTIC_CANDIDATE"))
            if len(selected) >= limit:
                break
    return tuple(selected[:limit])


class SemanticRecallIndex:
    """One model and a durable digest-keyed cache in Memory, not a new DB.

    Preparation is off the ordinary cognition path. At recall, missing or
    malformed vectors are ignored, never re-encoded from records on demand.
    """
    def __init__(self, db, lock, encoder):
        import numpy as np

        self.db, self.lock, self.encoder, self.np = db, lock, encoder, np

    def _digest(self, text):
        return sha256(text.encode("utf-8")).hexdigest()

    def _get(self, texts):
        keys = tuple(dict.fromkeys(self._digest(text) for text in texts if text))
        found = {}
        with self.lock:
            for i in range(0, len(keys), 256):
                batch = keys[i:i+256]
                if not batch:
                    continue
                for digest, raw in self.db.execute(
                    "SELECT digest,vector FROM semantic_recall_vectors WHERE model=? AND digest IN ("
                    + ",".join("?" for _ in batch) + ")", (self.encoder.identity, *batch)
                ):
                    if type(raw) is bytes and len(raw) == 4 * self.encoder.dimensions:
                        vector = self.np.frombuffer(raw, dtype="<f4")
                        norm = float(self.np.linalg.norm(vector))
                        if self.np.isfinite(vector).all() and .98 <= norm <= 1.02:
                            found[digest] = vector
        return found

    def _encode(self, texts):
        matrix = self.np.asarray(self.encoder.encode(texts), dtype="<f4")
        if matrix.shape != (len(texts), self.encoder.dimensions) or not self.np.isfinite(matrix).all():
            raise ValueError("invalid semantic vectors")
        norms = self.np.linalg.norm(matrix, axis=1, keepdims=True)
        if not self.np.all(norms > 0):
            raise ValueError("zero semantic vector")
        return matrix / norms

    def _cues(self, rows):
        # Only an exact authorized original, already independently projected,
        # can contribute. Do not expose the cue itself to Context or let it
        # create a new source. Context-redacted grants do not use DREAM cues.
        grants = {candidate_record_id(row): row for row in rows if row.world and candidate_record_id(row)}
        cues = {}
        with self.lock:
            for record_id, row in grants.items():
                digest = cue_source_digest(record_id, row.projection)
                stored = self.db.execute(
                    "SELECT cue FROM memory_recall_cues JOIN experience_index ON experience_index.id=evidence"
                    " WHERE dream_generation IS NOT NULL AND evidence=? AND digest=? ORDER BY cue LIMIT ?",
                    (record_id, digest, MAX_RECALL_CUES + 1),
                ).fetchall()
                values = tuple(item[0] for item in stored)
                if values and validate_cues(((record_id, values),), {record_id}):
                    cues[row.identity] = values
        return cues

    def prepare(self, rows):
        cues = self._cues(rows)
        texts = tuple(dict.fromkeys(text for row in rows
                                    for text in (candidate_text(row), candidate_type_text(row),
                                                 *cues.get(row.identity, ())) if text))
        found = self._get(texts)
        pending = [text for text in texts if text and self._digest(text) not in found]
        for i in range(0, len(pending), 32):
            batch = pending[i:i+32]
            matrix = self._encode(batch)
            with self.lock:
                self.db.executemany("INSERT OR REPLACE INTO semantic_recall_vectors VALUES (?,?,?)",
                    ((self.encoder.identity, self._digest(text), vector.tobytes())
                      for text, vector in zip(batch, matrix, strict=True)))
        return len(pending)

    def search(self, rows, query, *, limit, at):
        if type(query) is not str or not query.strip() or not rows:
            return ()
        texts = [candidate_text(row) for row in rows]
        facets = {row.kind: candidate_type_text(row) for row in rows}
        found = self._get((*texts, *facets.values()))
        usable = [(row, found[self._digest(text)]) for row, text in zip(rows, texts, strict=True)
                  if text and self._digest(text) in found]
        if not usable:
            return ()
        # Exactly one query embedding for this selected TALK episode.
        vector = self._encode((normalize("NFKC", query)[:512],))[0]
        matrix = self.np.stack([x for _, x in usable])
        raw = matrix @ vector
        allowed = tuple(row for row, _ in usable)
        # Match the existing type facet using the SAME query vector. A type
        # match can only lift content by the established semantic comparison
        # window: it cannot rescue arbitrarily unrelated record text.
        type_scores = {kind: float(found[self._digest(text)] @ vector)
                       for kind, text in facets.items() if text and self._digest(text) in found}
        typed = [type_supported_score(score, type_scores.get(row.kind, score))
                 for row, score in zip(allowed, raw, strict=True)]
        scores = [float(score) + min(.10, .14 * rare)
                  for score, rare in zip(typed, rare_overlap(query, [candidate_text(row) for row in allowed]), strict=True)]
        refs = tuple(dict.fromkeys(candidate_record_id(row) for row in allowed
                                   if row.world and candidate_record_id(row)))
        associations = []
        if refs:
            with self.lock:
                for i in range(0, len(refs), 256):
                    batch = refs[i:i+256]
                    associations.extend(self.db.execute(
                        "SELECT evidence,level,material,product,observed_at FROM memory_association_evidence "
                        "JOIN experience_index ON experience_index.id=evidence "
                        "WHERE dream_generation IS NOT NULL AND evidence IN (" + ",".join("?" for _ in batch) + ")", batch))
        strengths = association_weights(allowed, associations, at)
        direct = select_semantic(allowed, scores, strengths, limit=limit)
        if direct:
            return direct
        # A cue cannot displace a direct result. Reuse the already encoded
        # query and require positive original-content support. A contaminated
        # cue can at worst nominate an actual, permitted original as a candidate.
        cues = self._cues(allowed)
        found_cues = self._get(text for texts in cues.values() for text in texts)
        for i, row in enumerate(allowed):
            if raw[i] < .20:
                continue
            similarity = [float(found_cues[self._digest(text)] @ vector)
                          for text in cues.get(row.identity, ()) if self._digest(text) in found_cues]
            if similarity and max(similarity) >= MIN_SIMILARITY:
                scores[i] = max(scores[i], min(typed[i] + .16, max(similarity) - .03))
        selected = select_semantic(allowed, scores, strengths, limit=limit)
        return tuple(_hint(row, "DREAM_CUE_CANDIDATE") for row in selected)
