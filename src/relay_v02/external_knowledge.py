"""Operator-provided knowledge: bounded, attributed claims, not observations.

Domain is the adapter's explicit versioned identity. Dimension alone never
establishes a persistent world; local claims require the full observation scope.
"""

import json
import re
from hashlib import sha256

from .action_learning import valid_scope
from .creation import inventory_recipe
from .menu import menu_recipe_rule_id
from .observations import LIMITS

SOURCES = frozenset({"Oracle", "PlayerGuide"})
MAX_ROWS = 256
MAX_RESULTS = 2
MAX_QUERY_SUBJECTS = 32


def _key(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9_.:/-]{1,96}", value))


def _text(value, limit):
    return (type(value) is str and bool(value) and value == value.strip() and len(value) <= limit
            and not any(ord(ch) < 32 for ch in value))


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def normalize(row, owner):
    required = {"source", "domain", "topic", "subjects", "text", "condition"}
    if (type(row) is not dict or not required <= row.keys() <= required | {"level", "scope", "origin", "prediction", "labels"}
            or type(row["source"]) is not str or row["source"] not in SOURCES or not _key(row["domain"]) or not _key(row["topic"])
            or not _text(row["text"], 256) or not _text(row["condition"], 128)
            or type(row["subjects"]) not in (list, tuple) or not 1 <= len(row["subjects"]) <= 8
            or not all(_key(item) for item in row["subjects"])):
        raise ValueError("invalid external knowledge claim")
    data = {**row, "subjects": sorted(set(row["subjects"]))}
    # Optional player-visible or taught labels, keyed by the exact typed
    # selector and canonical value. Names help lookup; they do not establish
    # source identity, approve disclosure, or verify the knowledge prose.
    if "labels" in data:
        labels = data["labels"]
        fields = {"subject", "skill", "topic", "kind", "outcome", "world"}
        if (type(labels) is not dict or not labels or not labels.keys() <= fields
                or any(type(mapping) is not dict or not mapping or len(mapping) > 8
                       or any(not _key(key) or type(values) not in (list, tuple)
                              or not 1 <= len(values) <= 8
                              or not all(_text(value, 64) and value.isprintable() for value in values)
                              or len(set(values)) != len(values)
                              for key, values in mapping.items())
                       for mapping in labels.values())
                or sum(len(values) for mapping in labels.values() for values in mapping.values()) > 32
                or not labels.get("subject", {}).keys() <= set(data["subjects"])
                or not labels.get("topic", {}).keys() <= {data["topic"]}
                or not labels.get("world", {}).keys() <= {data["domain"], data.get("level")}
                or not labels.get("kind", {}).keys() <= {"EXPERIENCE","KNOWLEDGE","UNDERSTANDING","WILL"}
                or not labels.get("outcome", {}).keys() <= {"SUCCESS","FAILED"}):
            raise ValueError("invalid external retrieval labels")
        data["labels"] = {field: {key: sorted(values) for key, values in sorted(mapping.items())}
                          for field, mapping in sorted(labels.items())}
    level, scope = data.get("level"), data.get("scope")
    if level is not None and not _key(level):
        raise ValueError("invalid external knowledge level")
    if scope is not None:
        if type(scope) not in (list, tuple) or len(scope) != 5:
            raise ValueError("invalid external knowledge scope")
        self_id, session, body, sc_level, native = scope
        if (self_id != owner or not valid_scope((self_id, session, body, (sc_level, native)))
                or level is not None and level != sc_level):
            raise ValueError("invalid external knowledge scope")
        data.update(scope=list(scope), level=sc_level)
    if "origin" in data and not _text(data["origin"], 128):
        raise ValueError("invalid external knowledge origin")
    prediction = data.get("prediction")
    if prediction is not None:
        cap = LIMITS["Inventory"]
        if (type(prediction) is not dict or set(prediction) != {"operation", "subject", "predicate", "before", "expected_delta", "recipe_id"}
                or type(prediction["operation"]) is not str or prediction["operation"] not in {"CRAFT", "TABLE_CRAFT"}
                or type(prediction["recipe_id"]) is not str
                or re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:/#-]{0,127}", prediction["recipe_id"]) is None
                or prediction["predicate"] != "ACTION_INVENTORY_DELTA"
                or prediction["subject"] not in data["subjects"]
                or type(prediction["before"]) is not int or type(prediction["expected_delta"]) is not int
                or not 0 <= prediction["before"] <= cap
                or not 0 <= prediction["before"] + prediction["expected_delta"] <= cap):
            raise ValueError("invalid external knowledge typed prediction")
    for optional in ("level", "scope", "prediction"):
        if data.get(optional) is None:
            data.pop(optional, None)
    return data


def matches_prediction(prediction, probe):
    """One current matching recipe execution can test a typed prediction."""
    if (type(prediction) is not dict or probe.predicate != "ACTION_INVENTORY_DELTA"
            or (prediction.get("operation"), prediction.get("subject"), prediction.get("before")) != (
                    probe.operation, probe.subject, probe.before)):
        return False
    if probe.operation == "CRAFT":
        recipe = inventory_recipe(probe.target)
        recipe_id = recipe.rule_id if recipe is not None else None
    elif probe.operation == "TABLE_CRAFT":
        recipe_id = menu_recipe_rule_id(probe.target)
    else:
        return False
    return recipe_id is not None and prediction.get("recipe_id") == recipe_id


def record_key(row):
    return "external:" + sha256(_json(row).encode()).hexdigest()


def create_index(db):
    db.execute("""CREATE TABLE IF NOT EXISTS external_knowledge_index(
        id TEXT NOT NULL REFERENCES records(id), domain TEXT NOT NULL,
        scope TEXT NOT NULL, level TEXT NOT NULL, subject TEXT NOT NULL, topic TEXT NOT NULL,
        at TEXT NOT NULL, PRIMARY KEY(id,subject))""")
    db.execute("""CREATE INDEX IF NOT EXISTS external_knowledge_subject
        ON external_knowledge_index(domain,scope,level,subject,at DESC,id DESC)""")
    db.execute("""CREATE INDEX IF NOT EXISTS external_knowledge_topic
        ON external_knowledge_index(domain,scope,level,topic,at DESC,id DESC) WHERE subject=''""")


def scope_keys(scope):
    return ((scope.key, scope.level), ("", scope.level), ("", ""))


def lookup(db, domain, scope, topic, subjects, *, limit=MAX_RESULTS, include_topic=True):
    if not _key(domain):
        return ()
    # Seeks for exact typed subjects first, not language matches. When no
    # typed subject is known, use a bounded topic lookup instead.
    selected = tuple(dict.fromkeys(item for item in subjects if _key(item)))[:MAX_QUERY_SUBJECTS]
    rows = {}
    for rank, (scope_key, level) in enumerate(scope_keys(scope)):
        keys = [("subject", item) for item in selected]
        if not keys and include_topic and _key(topic):
            keys = [("topic", topic)]
        for column, value in keys:
            topic_filter = " AND subject=''" if column == "topic" else ""
            for ident, at in db.execute(
                f"SELECT id,at FROM external_knowledge_index WHERE domain=? AND scope=? AND level=? "
                f"AND {column}=?{topic_filter} ORDER BY at DESC,id DESC LIMIT ?",
                (domain, scope_key, level, value, limit),
            ):
                if ident in rows:
                    rows[ident][2] += 1
                else:
                    rows[ident] = [rank, at, 1]
    result = sorted(rows, key=lambda key: (rows[key][2], -rows[key][0], rows[key][1], key), reverse=True)
    return tuple(result[:limit])


def applicable(payload, domain, scope):
    return (payload.get("domain") == domain and payload.get("level", scope.level) == scope.level
            and ("scope" not in payload or _json(payload["scope"]) == scope.key))


def view(record_id, payload):
    # The prose is remembered; only an independent typed observation may
    # test the explicitly machine-readable prediction, not its whole text.
    result = {"record_id": record_id, "source": payload["source"], "domain": payload["domain"],
              "text": payload["text"], "condition": payload["condition"], "subjects": payload["subjects"], "certainty": "UNVERIFIED_CLAIM",
              "epistemic_status": "REMEMBERED", "verification": "UNVERIFIED"}
    for key in ("origin", "level", "prediction"):
        if key in payload:
            result[key] = payload[key]
    if (check := payload.get("latest_check")) is not None:
        result["verification"] = {"status": check["status"], "observed_delta": check["observed_delta"],
                                  "scope": "ONE_PAST_MATCHED_MEASUREMENT_NOT_CLAIM_PROOF"}
    if "scope" in payload:
        result["applicability"] = "EXACT_CURRENT_SCOPE_ONLY"
    return result
