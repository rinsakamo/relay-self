import asyncio
import json
import math
import sqlite3
from collections import OrderedDict
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from threading import Lock
from uuid import uuid4

from . import dev_trace as trace
from . import external_knowledge as external
from .action_learning import (
    ACTION_OPERATIONS,
    MENU_ACTION_OPERATIONS,
    ActionExperiment,
    ActionPrediction,
    ActionProbe,
    ActionWitness,
    OutcomeWitness,
    action_prediction_from_record,
    equivalent_action_probe,
)
from .agro import CROPS, AgroProof, AgroView, corroborates_agro
from .chat import Speech, SpeechBinding
from .classification_profiles import (
    MINECRAFT_FOOD_PROFILE,
    minecraft_classifications,
    minecraft_food_profile,
)
from .creation import corroborates_creation, placement_product
from .dialogue_memory import (
    DIALOGUE_ATTRIBUTE_CHARS,
    DIALOGUE_KIND,
    DIALOGUE_SOURCE,
    DIALOGUE_WHERE,
    MAX_DIALOGUE_EVIDENCE,
    MAX_DIALOGUE_FACTS,
    MAX_DIALOGUE_SOURCE_HISTORY,
    DialogueClaim,
    DreamDialogue,
    canonical_dialogue_time,
    declarative_quotes,
    dialogue_digest,
    project_dialogue_fact,
)
from .disclosure import MAX_SHARED_EXPERIENCES, SharedContext
from .display_names import DisplayName, valid_display_names
from .dream_experience import DreamExperience, dream_projection, related_outcome_pair
from .experience_confidence import (
    combat_weight,
    complete_condition,
    confidence_band,
    evidence_totals,
    observed_result,
)
from .failure_review import PURPOSE_PROGRESS_STAGES
from .home_knowledge import HistoricalBed, witnessed_bed_cell
from .long_goal import LongGoalProposal
from .menu import FOOD_CARRY_RESERVE
from .move_evaluation import move_stop_class
from .observations import (
    LIMITS,
    ObservedBlock,
    observed_block_name,
    observed_entity_kind,
    valid_observed_objects,
)
from .observed_effects import measured_effect
from .prerequisites import item_name
from .relationship import RELATIONSHIP_LIMIT, relationship_view
from .semantic_recall import (
    SemanticRecallIndex,
    create_indexes,
    cue_source_digest,
    dream_associations,
    validate_cues,
)
from .shared_reply import observed_changes
from .state import now, require, valid_id
from .survival import FOOD_RESERVE_GOAL, HUNGER_GOAL
from .talk_recall import RecallCandidate, RecallQuery
from .think import ImagineInput, MaterialEvidence
from .walk import subject_target

# The existing records table remains the one source of experience. Only
# explicit, scoped observations enter the new bounded lookup; legacy
# unscoped responses are not upgraded to stable relationship evidence.
_RELATIONSHIP_WHERE = (
    "kind='EXPERIENCE' AND source='Continuity' "
    "AND json_extract(payload,'$.source')='Perception' "
    "AND json_extract(payload,'$.payload.relationship')=1 "
    "AND json_extract(payload,'$.event_type') IN ('SPEECH_CONTACT_OBSERVED','SPEECH_RESPONSE_OBSERVED')"
)

# A bounded, typed projection of outcomes, never the underlying free-form record.
# These pairs are issued by the physical paths after their observed terminal.
_EXPERIENCE_TOPICS = {
    "MOVE": "view", "LOOK": "view", "DIG": "material", "PICKUP": "material",
    "CRAFT": "material", "PLACE": "material", "EAT": "food", "HARVEST": "food",
    "SLEEP": "shelter", "TABLE_CRAFT": "material", "DEPOSIT": "material", "WITHDRAW": "material",
    "USE": "material", "UNUSE": "material", "EQUIP": "material", "UNEQUIP": "material",
}
def experience_topic(operation):
    return _EXPERIENCE_TOPICS.get(operation)


_SUCCESS_REASONS = {
    "MOVE": {"OBSERVED_ARRIVAL", "OBSERVED_PROGRESS", "DESTINATION_ARRIVED"},
    "LOOK": {"OBSERVED_FOCUS"},
    "DIG": {"OBSERVED_BLOCK_REMOVAL"}, "PICKUP": {"OBSERVED_PICKUP"},
    "CRAFT": {"OBSERVED_CRAFT"}, "PLACE": {"OBSERVED_PLACEMENT"},
    "EAT": {"OBSERVED_CONSUMPTION"}, "HARVEST": {"OBSERVED_HARVEST"},
    "SLEEP": {"OBSERVED_SLEEP"}, "TABLE_CRAFT": {"OBSERVED_TABLE_CRAFT"},
    "DEPOSIT": {"OBSERVED_DEPOSIT"}, "WITHDRAW": {"OBSERVED_WITHDRAWAL"},
    "USE": {"OBSERVED_EQUIPPED"}, "UNUSE": {"OBSERVED_UNEQUIPPED"},
    "EQUIP": {"OBSERVED_EQUIPPED", "OBSERVED_FARM_HAND"}, "UNEQUIP": {"OBSERVED_UNEQUIPPED"},
}
_FAILURE_REASONS = {
    "MOVE": {"DESTINATION_BLOCKED", "NO_OBSERVED_PROGRESS", "DESTINATION_NO_PROGRESS"},
}
_OUTCOME_REASONS = {"SUCCESS": _SUCCESS_REASONS, "FAILED": _FAILURE_REASONS}
_TOPICS = frozenset(_EXPERIENCE_TOPICS.values())
RETRIEVED_LIMIT = 2
_RECENT_LIMIT = 4

# Only exact positive typed source attributes. No text matching, old grants,
# raw coordinates, entity IDs, or claims of the same persistent World.
_Q_PATHS = (
    ("block:", "observed_look.subject.block"),
    ("entity:", "observed_look.subject.kind"),
    ("block:", "observed_block.block.block"),
    ("feature:", "observed_environment.kind"),
    ("entity:", "observed_nearby_kind"),
)
_Q_TOPIC = ("CASE WHEN json_extract(payload,'$.observation.missing_target.target_type')='Food' "
            f"AND json_extract(payload,'$.observation.missing_target.goal_id')='{FOOD_RESERVE_GOAL}' "
            "THEN 'need:FoodReserve:' || json_extract(payload,'$.observation.missing_target.minimum') "
            "WHEN json_extract(payload,'$.observation.missing_target.target_type')='Food' "
            "THEN 'need:Food' "
            "WHEN json_extract(payload,'$.observation.missing_target.target_type')='Inventory' "
            "THEN 'need:Inventory:' || json_extract(payload,'$.observation.missing_target.item') || ':' || "
            "json_extract(payload,'$.observation.missing_target.minimum') "
            "WHEN json_type(payload,'$.observation.observed_change.before')='text' "
            "THEN 'change:' || json_extract(payload,'$.observation.observed_change.before') || ':' || "
            "json_extract(payload,'$.observation.observed_change.after.kind') ") + " ".join(
    f"WHEN json_type(payload,'$.observation.{path}')='text' THEN '{prefix}' || "
    f"json_extract(payload,'$.observation.{path}')"
    for prefix, path in _Q_PATHS
) + " END"
_Q_OPEN = ("kind='QUESTION' AND source='Execution' AND json_valid(payload) "
           "AND json_extract(payload,'$.source.skill_id')='QUESTION' "
           "AND json_extract(payload,'$.epistemic_status')='HYPOTHETICAL' "
           "AND (" + " OR ".join(
               f"json_extract(payload,'$.result.hypotheses[{i}].status')='UNTESTED'"
               for i in range(3)
           ) + ")")


# Indexed exact test condition, not a text search or a stored execution grant.
# COALESCE keeps legacy action predictions and newly deferred intent compatible.
_PENDING_PRED = ("coalesce(json_extract(payload,'$.observation.action_prediction'),"
                 "json_extract(payload,'$.observation.deferred_action_prediction'))")
def _action_probe_keys(expression, prefix):
    def field(name):
        return f"json_extract({expression},'$.{prefix}{name}')"
    predicate = f"coalesce({field('predicate')},'ACTION_INVENTORY_DELTA')"
    return (
        field("scope"), predicate, field("operation"), field("subject"), field("before"),
        f"CASE WHEN {predicate}='ACTION_INVENTORY_DELTA' THEN {field('target')} END",
        field("cell"), field("basis"), field("heading"),
    )


_PENDING_KEYS = _action_probe_keys(_PENDING_PRED, "probe.")
_PENDING_WHERE = (
    "kind='QUESTION' AND source='Execution' AND json_valid(payload) AND ("
    "json_type(payload,'$.observation.action_prediction')='object' OR "
    "(json_extract(payload,'$.observation.action_prediction') IS NULL AND "
    "json_type(payload,'$.observation.deferred_action_prediction')='object')) "
    "AND json_extract(payload,'$.source.skill_id')='QUESTION' "
    "AND json_extract(payload,'$.epistemic_status')='HYPOTHETICAL' AND ("
    + " OR ".join(
        f"json_extract({_PENDING_PRED},'$.hypothesis_index')={i} AND "
        f"json_extract(payload,'$.result.hypotheses[{i}].status')='UNTESTED'"
        for i in range(3)
    ) + ")"
)
_PENDING_QUERY = (
    f"SELECT id,payload FROM records WHERE {_PENDING_WHERE} AND "
    + " AND ".join(f"({key}) IS ?" for key in _PENDING_KEYS)
    + " ORDER BY id LIMIT 8"
)


def _probe_query_values(probe):
    def encoded(row):
        return json.dumps(row, separators=(",", ":")) if row is not None else None
    return (
        encoded(probe.scope), probe.predicate, probe.operation, probe.subject, probe.before,
        probe.target if probe.predicate == "ACTION_INVENTORY_DELTA" else None,
        encoded(probe.cell), probe.basis, encoded(probe.heading),
    )


# Keep the comparison identical to the pending-test binding, but on the
# independently witnessed action rather than an unresolved QUESTION. Exact
# matching is used only during QUESTION presentation, never for physical
# authority, or to consume a future hypothesis. Historical evidence can be
# superseded by a later observation (including a contradictory result).
_KNOWN_PROBE = "json_extract(payload,'$.evidence.action_probe')"
_KNOWN_KEYS = _action_probe_keys(_KNOWN_PROBE, "")
_KNOWN_WHERE = (
    "kind='KNOWLEDGE' AND source='Execution' AND json_valid(payload) AND "
    "json_extract(payload,'$.epistemic_status')='OBSERVED' AND "
    "json_extract(payload,'$.verification_status') IN ('SUPPORTED','REFUTED') AND "
    "json_type(payload,'$.evidence.action_probe')='object' AND "
    "json_type(payload,'$.evidence.observed_sequence')='integer' AND "
    "(json_type(payload,'$.evidence.observed_delta')='integer' OR "
    "json_extract(payload,'$.evidence.observed_outcome') IN ('SUCCESS','FAILED'))"
)
_KNOWN_QUERY = (f"SELECT 1 FROM records WHERE {_KNOWN_WHERE} AND "
                + " AND ".join(f"({key}) IS ?" for key in _KNOWN_KEYS) + " LIMIT 1")


# A historical analogy compares a bounded, typed observed outcome against a
# currently qualified probe. It deliberately excludes the old coordinate and
# execution target from the match, and preserves scope, operation, material,
# and (for movement) exact route basis and direction. No access by free text.
_ANALOGY_KEYS = (*_KNOWN_KEYS[:5], *_KNOWN_KEYS[7:])
_ANALOGY_WHERE = (
    f"{_KNOWN_WHERE} AND json_extract(payload,'$.evidence.predicate')='ACTION_OBSERVED_OUTCOME'"
)
_ANALOGY_QUERY = (f"SELECT id,payload FROM records WHERE {_ANALOGY_WHERE} AND "
                  + " AND ".join(f"({key}) IS ?" for key in _ANALOGY_KEYS)
                  + " ORDER BY json_extract(payload,'$.evidence.observed_sequence') DESC,id DESC LIMIT 8")


def _analogy_query_values(probe):
    exact = _probe_query_values(probe)
    return (*exact[:5], *exact[7:])


# Related historical evidence never changes same-scope action/write authority.
_RELATED_VERIFICATION_KEYS = tuple(
    f"json_extract(payload,'$.evidence.{field}')"
    for field in ("self_id", "level", "predicate", "operation", "subject")
)
_RELATED_VERIFICATION_QUERY = (
    f"SELECT id,payload FROM records WHERE {_KNOWN_WHERE} AND "
    + " AND ".join(f"({key})=?" for key in _RELATED_VERIFICATION_KEYS)
    + " ORDER BY json_extract(payload,'$.evidence.observed_at') DESC,id DESC LIMIT 8"
)


def _stored_action_prediction(observation):
    row = observation.get("action_prediction")
    if row is None:
        row = observation.get("deferred_action_prediction")
    try:
        return action_prediction_from_record(row)
    except (TypeError, ValueError):
        return None


def question_topic(observation):
    if type(observation) is not dict or "review_evidence" in observation:
        return None
    need = observation.get("missing_target")
    if need is not None:
        if type(need) is not dict or type(need.get("goal_id")) is not str or not need["goal_id"]:
            return None
        if need.get("target_type") == "Food" and need["goal_id"] == HUNGER_GOAL and set(need) == {"goal_id", "target_type"}:
            return "need:Food"
        if (need.get("target_type") == "Food" and need["goal_id"] == FOOD_RESERVE_GOAL
                and type(need.get("minimum")) is int and need["minimum"] == FOOD_CARRY_RESERVE
                and set(need) == {"goal_id", "target_type", "minimum"}):
            return f"need:FoodReserve:{need['minimum']}"
        if (need.get("target_type") == "Inventory" and item_name(need.get("item"))
                and type(need.get("minimum")) is int and 1 <= need["minimum"] <= LIMITS["Inventory"]):
            return f"need:Inventory:{need['item']}:{need['minimum']}"
        return None
    change = observation.get("observed_change")
    if change is not None:
        if type(change) is not dict or type(change.get("after")) is not dict:
            return None
        before, after = change.get("before"), change["after"].get("kind")
        if (before, after) not in (("air", "flower"), ("flower", "air")):
            return None
        return f"change:{before}:{after}"
    for prefix, path in _Q_PATHS:
        value = observation
        for key in path.split("."):
            value = value.get(key) if type(value) is dict else None
        if type(value) is not str:
            continue
        if prefix == "block:":
            if not observed_block_name(value):
                return None
        elif prefix == "feature:":
            if value not in {"water", "height_change", "chest", "tree_part", "flower"}:
                return None
        elif not observed_entity_kind(value):
            return None
        return prefix + value
    return None


def _question_review_focus(review):
    """Stable relatedness from bound evidence, not the model-facing view.

    Retain exact target/plan identity. A changed observation may reopen the
    question, but the historical answer is never evidence of a current grant.
    """
    from .failure_review import FailureEvidence
    from .route_construction import RouteObstruction, ShelterReview
    from .world_expectations import WorldMismatch

    if isinstance(review, FailureEvidence):
        strategy = review.strategy
        recipe = strategy.recipe
        if recipe[0] == "purpose":
            # Drop the episode number, keep the exact material/method basis.
            recipe = (recipe[0], *recipe[2:])
        elif recipe[0] == "frontier":
            # Body target cell/heading are stable; local observation digest
            # and coverage revision are not. Prior measurement is historical.
            recipe = recipe[:6]
        return ["failure", strategy.goal_id, strategy.skill, *recipe]
    if isinstance(review, ShelterReview):
        return ["shelter", *review.geometry.anchor] if review.geometry is not None else None
    if isinstance(review, RouteObstruction):
        return ["route", *review.cell, list(review.heading) if review.heading is not None else None]
    if isinstance(review, WorldMismatch):
        return ["mismatch", *review.expected.key, *review.observed.key]
    return None


_Q_VERIFIED = ("kind='QUESTION' AND source='Execution' AND json_valid(payload) "
               "AND json_extract(payload,'$.source.skill_id')='QUESTION' AND ("
               + " OR ".join(
                   f"json_extract(payload,'$.result.hypotheses[{i}].status') IN ('SUPPORTED','REFUTED')"
                   for i in range(3)) + ")")
_RELATED_INSPECTION_QUERY = (
    f"SELECT id,payload FROM records WHERE {_Q_VERIFIED} AND ({_Q_TOPIC})=? "
    "AND json_extract(payload,'$.source.self_id')=? "
    "ORDER BY json_extract(payload,'$.updated_at') DESC,id DESC LIMIT 8"
)


def _question_recall_query():
    return (f"SELECT id,payload FROM records WHERE {_Q_OPEN} AND ({_Q_TOPIC})=? "
            "ORDER BY json_extract(payload,'$.created_at') DESC,id DESC LIMIT 8")


def _question_recall_projection(record_id, payload, topic, self_id):
    if type(payload) is not dict or payload.get("epistemic_status") != "HYPOTHETICAL":
        return ()
    source, observation, result = (payload.get(k) for k in ("source", "observation", "result"))
    if not all(type(v) is dict for v in (source, observation, result)):
        return ()
    if (source.get("skill_id") != "QUESTION" or source.get("request_id") != record_id
            or source.get("self_id", self_id) != self_id
            or not all(type(source.get(k)) is str and source[k] for k in ("session_id", "run_id", "request_id"))
            or question_topic(observation) != topic
            or not all(type(observation.get(k)) is int and observation[k] >= 0
                       for k in ("input_sequence", "opening_sequence"))
            or observation["opening_sequence"] > observation["input_sequence"]):
        return ()
    question, hypotheses = result.get("question"), result.get("hypotheses")
    if (type(question) is not str or not question.strip() or len(question) > 512
            or type(hypotheses) is not list or not 1 <= len(hypotheses) <= 3):
        return ()
    reason = observation.get("historical_context")
    if reason not in (None, "LOOK_AGED", "OBSERVATION_UNSAMPLED", "NEED_CHANGED", "ROUTE_CHANGED"):
        return ()
    # One recalled hypothesis per source is enough to conserve input budget.
    # Source text remains data, not a command or present observation.
    for h in hypotheses:
        if (type(h) is dict and set(h) == {"claim", "prediction", "status"}
                and h.get("status") == "UNTESTED"
                and all(type(h.get(k)) is str and h[k].strip() and len(h[k]) <= 512
                        for k in ("claim", "prediction"))):
            view = dict(question=question, claim=h["claim"], prediction=h["prediction"],
                        status="UNTESTED", epistemic_status="HYPOTHETICAL",
                        scope_relationship="PAST_QUESTION_CURRENT_WORLD_BODY_UNVERIFIED")
            if reason is not None:
                view["historical_context"] = reason
            return (view,)
    return ()


@dataclass(frozen=True)
class ExperienceScope:
    self_id: str
    session_id: str
    body_epoch: int
    level: str
    native_epoch: int

    @property
    def key(self):
        return json.dumps(
            (self.self_id, self.session_id, self.body_epoch, self.level, self.native_epoch),
            separators=(",", ":"),
        )


@dataclass(frozen=True)
class Experience:
    session_id: str
    event_id: str
    at: str
    skill: str
    outcome: str
    reason: str
    historical: bool = False
    subject_appraisal: tuple = ()
    purpose_progress: tuple = ()
    movement_progress: tuple = ()

    @property
    def ref(self):
        return self.session_id, self.event_id

    def view(self):
        # No raw target, chat, coordinates, Self/world identifiers or native handles.
        view = dict(skill=self.skill, outcome=self.outcome, reason=self.reason,
                    at=self.at, epistemic_status="REMEMBERED")
        if self.historical:
            # A matching dimension name is a relevance hint only. It
            # establishes neither World identity nor current Body/Target.
            view["scope_relationship"] = "PAST_SESSION_CURRENT_WORLD_BODY_UNKNOWN"
        if self.subject_appraisal:
            view["subject_appraisal"] = dict(self.subject_appraisal)
        if self.purpose_progress:
            view["purpose_progress"] = [dict(row) for row in self.purpose_progress]
        if self.movement_progress:
            view["movement_progress"] = dict(self.movement_progress)
        return view


def attributed_scope(perception, motive_scope):
    if motive_scope is None:
        return None
    self_id, session_id, body_epoch, (level, native_epoch) = motive_scope
    if (self_id, session_id, body_epoch) != (
        perception.self_id, perception.session_id, perception.body_epoch,
    ) or type(level) is not str or not level or type(native_epoch) is not int or native_epoch < 1:
        return None
    # A dimension/epoch is only meaningful inside its authenticated session.
    # Do not pretend to identify the same server/world or body after reconnect.
    return ExperienceScope(self_id, session_id, body_epoch, level, native_epoch)


def _remembered_purpose_progress(row):
    """A settled, previously observed count/stage is not today's state or an effect claim."""
    evidence = row.get("native_evidence")
    if (row.get("skill_id") != "MOVE" or row.get("operation") != "MOVE"
            or not isinstance(evidence, dict) or evidence.get("pose_confirmed") is False
            or not isinstance(evidence.get("native_session"), str) or not evidence["native_session"]
            or type(evidence.get("segments")) is not int or not 1 <= evidence["segments"]
            or not all(type(row.get(key)) is int for key in ("before_sequence", "after_sequence"))
            or type(evidence.get("after")) is not int
            or not row["before_sequence"] < evidence["after"] <= row["after_sequence"]):
        return ()
    outcome, reason = row.get("outcome"), row.get("reason")
    arrived = (outcome, reason) == ("SUCCESS", "DESTINATION_ARRIVED")
    partial = not arrived and (outcome, reason) in {
        ("FAILED", "DESTINATION_BLOCKED"), ("FAILED", "DESTINATION_NO_PROGRESS"),
        ("UNKNOWN", "DESTINATION_LIMIT"), ("UNKNOWN", "DESTINATION_TARGET_LOST"),
        ("UNKNOWN", "DESTINATION_UNCONFIRMED"),
    }
    if partial:
        stopped = evidence.get("stopped_route")
        if not isinstance(stopped, dict) or stopped.get("observed_sequence") != evidence["after"]:
            return ()
    elif not arrived:
        return ()
    rows, motives = row.get("purpose_progress"), row.get("motive_refs", ())
    if not isinstance(rows, (list, tuple)) or not isinstance(motives, (list, tuple)):
        return ()
    valid, seen = [], set()
    required = {"goal_id", "stage", "before_count", "after_count", "outcome", "reason"}
    for item in rows:
        if (not isinstance(item, dict) or not required <= item.keys() <= required | {"subject_kind"}
                or type(item.get("goal_id")) is not str or not 0 < len(item["goal_id"]) <= 128
                or not item["goal_id"].isprintable() or item["goal_id"] in seen
                or item["goal_id"] != row.get("goal_id") and item["goal_id"] not in motives
                or item.get("outcome") != outcome or item.get("reason") != reason
                or type(item.get("stage")) is not str or item["stage"] not in PURPOSE_PROGRESS_STAGES
                or not all(type(item.get(k)) is int and 0 <= item[k] < 2**53
                           for k in ("before_count", "after_count"))):
            continue
        stage = item["stage"]
        if (partial and stage not in {"APPROACH_UNFINISHED", "RESOURCE_RECOGNIZED", "ACQUIRED", "GOAL_MET"}
                or arrived and stage == "APPROACH_UNFINISHED"):
            continue
        # An earlier wire without explicit MOVE evaluation supports only
        # its original, narrow unfinished-approach projection.
        if partial and not isinstance(row.get("move_evaluation"), dict) and (
                stage != "APPROACH_UNFINISHED" or (outcome, reason, evidence.get("move_stop_reason")) not in {
                    ("UNKNOWN", "DESTINATION_LIMIT", "TIME_LIMIT"),
                    ("UNKNOWN", "DESTINATION_TARGET_LOST", "TARGET_LOST")}):
            continue
        if (stage in {"ACQUIRED", "GOAL_MET"} and item["after_count"] <= item["before_count"]
                or stage not in {"ACQUIRED", "GOAL_MET"} and item["after_count"] != item["before_count"]):
            continue
        seen.add(item["goal_id"])
        # Past identity and route data are not carried into the new Context.
        fact = {k: item[k] for k in ("goal_id", "stage", "before_count", "after_count")}
        if subject_target(row.get("target")) is not None and observed_entity_kind(item.get("subject_kind")):
            fact["subject_kind"] = item["subject_kind"]
        fact["basis"] = "PAST_MATCHED_OBSERVATION_CURRENT_UNVERIFIED"
        valid.append(tuple(fact.items()))
    return tuple(valid)


def _remembered_movement_progress(row):
    """Only the same matched Action receipt, with no historical coordinates in Context."""
    proof, native = row.get("move_evaluation"), row.get("native_evidence")
    if (row.get("skill_id") != "MOVE" or row.get("operation") != "MOVE"
            or not isinstance(proof, dict) or not isinstance(native, dict)
            or native.get("pose_confirmed") is False or not native.get("native_session")
            or not all(type(n) is int for n in (row.get("before_sequence"), row.get("after_sequence"), native.get("after")))
            or not row["before_sequence"] < native["after"] <= row["after_sequence"]
            or (row.get("outcome"), row.get("reason")) != (proof.get("outcome"), proof.get("reason"))
            or native.get("move_stop_reason") != proof.get("stop_cause")):
        return ()
    kind = move_stop_class(row["outcome"], row["reason"], native.get("move_stop_reason"))
    if kind != proof.get("physical_assessment"):
        return ()
    facts = {"physical_assessment": kind, "arrival": proof.get("arrival") is True and row["outcome"] == "SUCCESS"
             and row["reason"] in {"DESTINATION_ARRIVED", "OBSERVED_ARRIVAL"},
             "basis": "PAST_MATCHED_OBSERVATION_CURRENT_UNVERIFIED"}
    distance = proof.get("displacement_blocks")
    if (proof.get("after_sequence") == native["after"] and type(proof.get("before_sequence")) is int
            and row["before_sequence"] < proof["before_sequence"] < native["after"]
            and type(distance) in (int, float) and math.isfinite(distance) and 0 <= distance <= 100_000):
        facts["displacement_blocks"] = round(distance, 2)
        facts["partial_displacement"] = not facts["arrival"] and distance >= .05
    elif (native.get("frontier") and native.get("pose_confirmed") is True
          and type(native.get("horizontal_blocks")) in (int, float)
          and math.isfinite(native["horizontal_blocks"]) and 0 <= native["horizontal_blocks"] <= 16.01
          and native["horizontal_blocks"] == proof.get("horizontal_blocks")):
        facts["horizontal_blocks"] = round(native["horizontal_blocks"], 2)
        facts["partial_displacement"] = not facts["arrival"] and native["horizontal_blocks"] >= .05
    coverage = row.get("coverage_revision_gain")
    if type(coverage) is int and 0 <= coverage < 2**31 and isinstance(native.get("frontier"), str):
        facts["coverage_revision_gain"] = coverage
    return tuple(facts.items())


def _index_values(event, scope):
    if (not isinstance(scope, ExperienceScope) or event.get("event_type") != "RUN_ENDED"
            or event.get("source") != "Execution" or event.get("session_id") != scope.session_id):
        return None
    row = event["payload"]
    skill, outcome, reason = (row.get(field) for field in ("skill_id", "outcome", "reason"))
    if not all(type(v) is str for v in (skill, outcome, reason)):
        return None
    if (reason not in _OUTCOME_REASONS.get(outcome, {}).get(skill, ())
            and not (outcome == "UNKNOWN" and (_remembered_purpose_progress(row)
                or dict(_remembered_movement_progress(row)).get("partial_displacement") is True))):
        return None
    if skill == "SLEEP" and witnessed_bed_cell(event) is None:
        return None
    return scope.key, _EXPERIENCE_TOPICS[skill], event["accepted_at"], skill, outcome, reason


def _remembered_subject_appraisal(row):
    """Conditional comparison from an indexed physical terminal, never an identity.

    Do not infer subject mobility from a route refusal or expose the old body,
    position, subject handle, health value, or unvalidated free-form attributes.
    """
    if (row.get("operation") != "MOVE" or row.get("skill_id") != "MOVE"
            or row.get("reason") not in _OUTCOME_REASONS.get(row.get("outcome"), {}).get("MOVE", ())):
        return ()
    target = subject_target(row.get("target"))
    appraisal = row.get("subject_appraisal")
    if (target is None or type(appraisal) is not dict or appraisal.get("current") != "OBSERVED"
            or appraisal.get("subject") != f"{target.entity_id}:{target.born_seq}"
            or not observed_entity_kind(appraisal.get("kind"))):
        return ()
    result = [("subject_kind", appraisal["kind"]),
              ("appraisal_status", "PAST_CONDITIONS_CURRENT_UNVERIFIED")]
    for key, labels in (
        ("motion", ("HIGHER", "LOWER", "SIMILAR", "UNKNOWN")),
        ("closing", ("APPROACHING", "RECEDING", "UNKNOWN")),
        ("danger", ("OBSERVED_HARM", "KNOWN_DANGER", "NO_DANGER_INDICATION", "UNKNOWN")),
        ("difficulty", ("APPROACH_DIFFICULT", "APPROACH_FAILED", "UNKNOWN")),
    ):
        value = appraisal.get(key)
        if value not in labels:
            continue
        if key == "motion" and value != "UNKNOWN" and appraisal.get("motion_basis") != "OBSERVED_DISPLACEMENT":
            continue
        result.append(("prior_" + key, value))
    if ("prior_motion", appraisal.get("motion")) in result and appraisal.get("motion") != "UNKNOWN":
        result.append(("prior_motion_basis", "OBSERVED_DISPLACEMENT_NOT_MAX_CAPACITY"))
    return tuple(result)


class Memory:
    def __init__(self, db, self_id=None):
        self._db = db
        self._self_id = self_id
        self.knowledge_domain = None
        self._scope = None
        self._dream_session = None
        self._dream_generation = None
        self._lock = Lock()
        self._semantic_recall = None
        self._semantic_grant = None
        self._semantic_session = None
        self._semantic_pending = set()
        self._judgement_cache = OrderedDict()
        self._dialogue_sources = OrderedDict()
        # Per-process rotation after proven malformed terminal reviews; no
        # durable rejection/claim or fabricated forgetting is recorded.
        self._dialogue_dream_failed = OrderedDict()
        self._display_seen = OrderedDict()
        self.queue = asyncio.Queue(maxsize=64)
        self.dropped = 0
        self._accepted = self._written = 0
        self._progress = asyncio.Event()
        self._pending_action_revision = 0
        self._pending_action_count = db.execute(f"SELECT count(*) FROM records WHERE {_PENDING_WHERE}").fetchone()[0]

    @property
    def pending_action_revision(self):
        return self._pending_action_revision

    @property
    def has_pending_action_experiments(self):
        return self._pending_action_count > 0

    @contextmanager
    def attributing(self, scope):
        # A synchronous Continuity notification. No scope metadata enters Continuity.
        previous, self._scope = self._scope, scope
        try:
            yield
        finally:
            self._scope = previous

    def _enqueue(self, event, scope):
        try:
            self.queue.put_nowait((event, scope))
        except asyncio.QueueFull:
            self.dropped += 1
            trace.emit("memory.enqueue", event_id=event["event_id"], accepted=False)
            return False
        else:
            self._accepted += 1
            trace.emit("memory.enqueue", event_id=event["event_id"], accepted=True)
            return True

    def accept(self, event):
        if (event.get("event_type") in ("SPEECH_CONTACT_OBSERVED", "SPEECH_RESPONSE_OBSERVED")
                and event.get("source") == "Perception" and event["payload"].get("relationship") is True
                and type(event["payload"].get("text")) is str):
            # Synchronous trusted Continuity subscription: retain exact source
            # evidence only for bounded currently accepted claims, not arbitrary LLM text.
            key = (event["session_id"], event["payload"]["speech_sequence"],
                   event["payload"]["target"], event["payload"]["route"],
                   event["payload"].get("channel_generation"))
            self._dialogue_sources[key] = json.dumps(event, sort_keys=True, ensure_ascii=False)
            self._dialogue_sources.move_to_end(key)
            while len(self._dialogue_sources) > MAX_DIALOGUE_SOURCE_HISTORY:
                self._dialogue_sources.popitem(last=False)
        kind = event["event_type"]
        if (kind in ("RUN_ENDED", "BODY_DIED", "BODY_RESTORED", "SPEECH_RESPONSE_OBSERVED")
                or kind in ("SPEECH_CONTACT_OBSERVED", "SPEECH_SENT")
                and (event["payload"].get("relationship") is True
                     or kind == "SPEECH_SENT" and event["payload"].get("talk_episode") is not None)):
            self._enqueue(event, self._scope)

    def accept_combat_observation(self, scope, row):
        """Accepted, source-correlated Perception evidence on the ordinary bounded writer."""
        if not self._owned_scope(scope):
            return
        sequence = row.get("observed_sequence")
        if type(sequence) is not int or sequence < 1:
            return
        # Sequence is immutable within this session; no timer or free-form label
        # can generate a second independent experience from the same sample.
        event = dict(session_id=scope.session_id, event_id=f"combat:{sequence}",
                     event_type="COMBAT_OBSERVED", source="SubjectAppraisal", accepted_at=now(),
                     payload=dict(target=row["subject"], combat_judgement={**row, "scope": scope.key}))
        self._enqueue(event, scope)

    def accept_display_names(self, frame):
        """Only accepted Perception frames from the current World Body.
        Public type names are Knowledge, never new episodes, classifications,
        personal names, or authority to disclose an ungranted experience.
        """
        if (frame.self_id != self._self_id or not valid_id(frame.session_id)
                or not frame.percepts or frame.speech or frame.damage is not None
                or frame.body_change == "DIED" or not valid_display_names(frame.display_names)):
            return
        fresh = tuple(row for row in frame.display_names
                      if row.domain == self.knowledge_domain
                      and (frame.session_id, row) not in self._display_seen)
        if not fresh:
            return
        event = dict(event_type="DISPLAY_NAMES_OBSERVED", session_id=frame.session_id,
                     event_id=f"display:{frame.sequence}", sequence=frame.sequence,
                     observed_at=frame.observed_at, names=fresh)
        if self._enqueue(event, None):
            for row in fresh:
                self._display_seen[(frame.session_id, row)] = None
            while len(self._display_seen) > 4096:
                self._display_seen.popitem(last=False)

    @staticmethod
    def _display_key(origin, kind, subject):
        return sha256(json.dumps([origin, kind, subject], separators=(",", ":")).encode()).hexdigest()

    @staticmethod
    def _display_record_id(origin, row):
        return "display:" + sha256(json.dumps([origin, asdict(row)], ensure_ascii=False,
                                              sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def _store_display_names(self, event):
        origin = event["session_id"]
        with self._lock:
            self._db.executemany(
                "INSERT INTO records VALUES (?, 'KNOWLEDGE', ?, 'WorldBodyDisplay', ?) ON CONFLICT(id) DO NOTHING",
                ((self._display_record_id(origin, row), self._display_key(origin, row.kind, row.subject),
                  json.dumps(dict(session_id=origin, sequence=event["sequence"],
                                  observed_at=event["observed_at"], name=asdict(row)),
                             ensure_ascii=False))
                 for row in event["names"])
            )

    def _display_subject_labels(self, origin, kinds, observed_types=()):
        # This helper is called only after exact experience-grant verification.
        # Do not read another session, guess a subject role, or grant the
        # Knowledge record itself. Conflicting provenance is omitted.
        output, conflicts = {}, set()
        # Kind is obtained from the correlated observation, not a label
        # guessed from the string. Crop display uses the observed block.
        bindings = {("item", subject) for role, subject in kinds.items()
                    if role in {"item", "material", "product"}}
        bindings |= {("block" if role == "crop" else role, subject)
                     for role, subject in observed_types}
        # The crop type may also have a positively observed carried/drop
        # item name. It changes no claim about harvesting or inventory gain.
        bindings |= {("item", subject) for role, subject in observed_types if role == "crop"}
        for kind, subject in sorted(bindings):
            key = self._display_key(origin, kind, subject)
            rows = self._db.execute(
                "SELECT id,payload FROM records WHERE kind='KNOWLEDGE' AND source='WorldBodyDisplay'"
                " AND target_type=? LIMIT 17", (key,)).fetchall()
            if len(rows) > 16:
                continue
            names = []
            for ident, raw in rows:
                try:
                    payload = json.loads(raw)
                    name = DisplayName(**payload["name"])
                    if (payload["session_id"] != origin or (name.kind, name.subject) != (kind, subject)
                            or ident != self._display_record_id(origin, name)
                            or type(payload["sequence"]) is not int or payload["sequence"] < 0
                            or type(payload["observed_at"]) is not int or payload["observed_at"] < 0):
                        continue
                    names.append(name)
                except (ValueError, TypeError, KeyError):
                    continue
            # Conflicting languages or domain switches cannot be silently
            # interpreted as aliases. Prefer no match over wrong identity.
            if len({name.domain for name in names}) > 1:
                continue
            by_lang = {}
            for name in names:
                by_lang.setdefault(name.language, set()).add(name.text)
            forms = {language: next(iter(values)) for language, values in sorted(by_lang.items())[:4]
                     if len(values) == 1}
            if forms:
                previous = output.get(subject, {})
                # Conflicting labels for a registry spelling do not merge
                # two types; keep only mutually compatible forms.
                conflicts.update((subject, lang) for lang in previous.keys() & forms.keys()
                                 if previous[lang] != forms[lang])
                output[subject] = {lang: name for lang, name in {**previous, **forms}.items()
                                   if (subject, lang) not in conflicts}
        return {subject: forms for subject, forms in output.items() if forms}

    def _store(self, event, scope=None):
        if event.get("event_type") == "DISPLAY_NAMES_OBSERVED":
            self._store_display_names(event)
            self._refresh_semantic_safely(event, scope)
            return
        key = event["session_id"] + ":" + event["event_id"]
        projection = _index_values(event, scope) if self._owned_scope(scope) else None
        with self._lock:
            inserted = self._db.execute(
                """INSERT INTO records VALUES (?, 'EXPERIENCE', ?, ?, ?)
                   ON CONFLICT(id) DO NOTHING""",
                (key, event["payload"]["target"],
                 "SubjectAppraisal" if event.get("event_type") == "COMBAT_OBSERVED" else "Continuity",
                 json.dumps(event, ensure_ascii=False)),
            )
            if projection is not None and inserted.rowcount == 1:
                self._db.execute(
                    "INSERT INTO experience_index(id,scope,topic,at,skill,outcome,reason,session_id,event_id)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (key, *projection, event["session_id"], event["event_id"]),
                )
            if inserted.rowcount == 1 and self._owned_scope(scope):
                self._index_subject_judgement(key, event, scope)
                self._index_combat_judgement(key, event, scope)
        trace.emit("memory.write", kind="EXPERIENCE", event_id=event["event_id"],
                   record_id=key, session_id=event["session_id"])
        self._refresh_semantic_safely(event, scope, indexed=projection is not None)

    def _index_subject_judgement(self, key, event, scope):
        # This projection is derived only from the exact recorded observed
        # terminal; raw events remain unchanged. Duplicate receipt/run
        # identity cannot strengthen a judgement twice.
        detail = event["payload"]
        row = detail.get("subject_judgement")
        if not isinstance(row, dict) or event.get("event_type") != "RUN_ENDED" or event.get("source") != "Execution":
            return
        target = detail.get("bound_target", detail.get("target"))
        ref = subject_target(target) if isinstance(target, str) else None
        evidence = detail.get("native_evidence")
        sign = observed_result(detail.get("operation"), detail.get("outcome"), detail.get("reason"))
        route = row.get("route")
        condition = row.get("condition")
        issued, after = row.get("issued_sequence"), row.get("observed_sequence")
        if (sign is None or ref is None or row.get("operation") != detail.get("operation")
                or row.get("scope") != scope.key or row.get("subject") != target.removeprefix("subject:")
                or event.get("session_id") != scope.session_id
                or not observed_entity_kind(row.get("kind"))
                or type(condition) is not str or not condition or len(condition) > 1024
                or route is not None and (type(route) is not str or not route or len(route) > 256)
                or type(row.get("observed_at")) is not int or row["observed_at"] < 0
                or not all(type(v) is int for v in (issued, after, detail.get("before_sequence"), detail.get("after_sequence")))
                or not detail["before_sequence"] <= issued < after <= detail["after_sequence"]
                or not isinstance(evidence, dict) or evidence.get("after") != after
                or evidence.get("pose_confirmed") is False
                or (sign == -1 and evidence.get("move_stop_reason") is not None
                    and move_stop_class(detail.get("outcome"), detail.get("reason"), evidence.get("move_stop_reason"))
                    not in {"LOCAL_CLEARANCE", "CONTROL_STALLED"})
                or not isinstance(detail.get("request_id"), str) or not detail["request_id"]):
            return
        # The condition projection has only measured water, equipment and
        # ambient feature labels. Reject malformed fabricated keys on readback.
        try:
            parsed = json.loads(condition)
            water, submerged, armor = parsed
            if (any(v is not None and (type(v) is not int or v not in (0, 1)) for v in (water, submerged))
                    or armor is not None and (type(armor) is not list or len(armor) not in (1, 4)
                                              or any(v is not None and (type(v) is not str or not v) for v in armor))
                    or water is None and submerged is None and armor is None
                    or json.dumps(parsed, separators=(",", ":")) != condition):
                return
        except (ValueError, TypeError):
            return
        inserted = self._db.execute(
            "INSERT OR IGNORE INTO subject_judgement_index "
            "(id,scope,level,operation,subject_ref,kind,condition,route,at,sign,request_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (key, scope.key, scope.level, row["operation"], row["subject"], row["kind"],
             condition, route, row["observed_at"], sign, detail["request_id"]),
        )
        if inserted.rowcount:
            # Evidence changes invalidate bounded read caches, never trigger
            # a model or timer from Memory.
            self._judgement_cache.clear()

    def _index_combat_judgement(self, key, event, scope):
        """A narrow typed projection of an accepted, independently witnessed exchange."""
        detail = event["payload"]
        row = detail.get("combat_judgement")
        if not isinstance(row, dict):
            return
        target = detail.get("bound_target", detail.get("target"))
        subject = row.get("subject")
        condition = row.get("condition")
        issued, after = row.get("issued_sequence"), row.get("observed_sequence")
        hp_before, hp_after = row.get("before_hp"), row.get("after_hp")
        if (not isinstance(target, str) or subject_target("subject:" + target.removeprefix("subject:")) is None
                or row.get("scope") != scope.key or event.get("session_id") != scope.session_id
                or row.get("operation") != "COMBAT" or subject != target.removeprefix("subject:")
                or not observed_entity_kind(row.get("kind")) or type(condition) is not str
                or len(condition) > 1024 or type(row.get("observed_at")) is not int
                or row["observed_at"] < 0 or not all(type(v) is int for v in (issued, after, hp_before, hp_after))
                or not (0 < issued < after and 0 <= hp_after <= hp_before <= LIMITS["BodyHealth"])):
            return
        try:
            water, submerged, armor = parsed = json.loads(condition)
            if (not complete_condition(condition) or any(type(v) is not int or v not in (0, 1)
                    for v in (water, submerged)) or type(armor) is not list or
                    any(type(v) is not str or not v for v in armor)
                    or json.dumps(parsed, separators=(",", ":")) != condition):
                return
        except (ValueError, TypeError):
            return
        if (event.get("event_type"), event.get("source"), row.get("basis")) == (
                "COMBAT_OBSERVED", "SubjectAppraisal", "OBSERVED_SOURCE_HP_LOSS"):
            if after != issued + 1 or hp_before <= hp_after:
                return
            sign = -1
        elif (event.get("event_type"), event.get("source"), row.get("basis")) == (
                "RUN_ENDED", "Execution", "OBSERVED_HIT_NO_NET_LOSS"):
            evidence = detail.get("native_evidence")
            if ((detail.get("operation"), detail.get("outcome"), detail.get("reason"))
                    != ("ATTACK", "SUCCESS", "OBSERVED_HIT") or hp_before != hp_after or hp_after <= 0
                    or not isinstance(evidence, dict) or evidence.get("after") != after
                    or not all(type(v) is int for v in (detail.get("before_sequence"), detail.get("after_sequence")))
                    or not detail["before_sequence"] <= issued < after <= detail["after_sequence"]):
                return
            sign = 1
        else:
            return
        inserted = self._db.execute(
            "INSERT OR IGNORE INTO subject_judgement_index "
            "(id,scope,level,operation,subject_ref,kind,condition,route,at,sign,request_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (key, scope.key, scope.level, "COMBAT", subject, row["kind"], condition,
             None, row["observed_at"], sign, f"combat:{after}"))
        if inserted.rowcount:
            self._judgement_cache.clear()

    def combat_judgement(self, scope, subject, kind, condition, observed_at, exclude_since=None):
        """Comparable combat experience only, no historical/current target authority."""
        if not self._owned_scope(scope):
            return 0., 0.
        rows = self._subject_judgement_rows(scope, subject, kind, condition, observed_at, "COMBAT")
        positive = negative = 0.
        for old_scope, old_subject, _, at, sign in rows:
            if (type(at) is not int or at > observed_at or sign not in (-1, 1)
                    or exclude_since is not None and old_scope == scope.key and old_subject == subject
                    and at >= exclude_since):
                continue
            # Conditional generalization is weak, especially across sessions:
            # the same dimension label is not authenticated World continuity.
            quality = 1. if old_scope == scope.key and old_subject == subject else .35 if old_scope == scope.key else .2
            amount = combat_weight(sign, observed_at - at, quality)
            if sign > 0:
                positive += amount
            else:
                negative += amount
        return positive, negative

    def _subject_judgement_rows(self, scope, subject, kind, condition, observed_at, operation):
        if (not self._owned_scope(scope) or type(subject) is not str or not subject
                or not observed_entity_kind(kind) or type(condition) is not str or not condition
                or type(observed_at) is not int or observed_at < 0):
            return ()
        try:
            complete_condition(condition)
        except (TypeError, ValueError):
            return ()
        key = (scope.level, operation, kind, condition, scope.key, subject)
        with self._lock:
            rows = self._judgement_cache.get(key)
            if rows is None:
                # Two key seeks avoid a common species crowding a concrete
                # individual out of the bounded evidence window.
                general = self._db.execute(
                    "SELECT id,scope,subject_ref,route,at,sign FROM subject_judgement_index "
                    "WHERE level=? AND operation=? AND kind=? AND condition=? ORDER BY at DESC,id DESC LIMIT 32",
                    key[:4],
                ).fetchall()
                individual = self._db.execute(
                    "SELECT id,scope,subject_ref,route,at,sign FROM subject_judgement_index "
                    "WHERE scope=? AND subject_ref=? AND operation=? AND kind=? AND condition=? "
                    "ORDER BY at DESC,id DESC LIMIT 32",
                    (scope.key, subject, operation, kind, condition),
                ).fetchall()
                rows = tuple(tuple(row[1:]) for row in {r[0]:r for r in (*general, *individual)}.values())
                self._judgement_cache[key] = rows
                if len(self._judgement_cache) > 64:
                    self._judgement_cache.popitem(last=False)
            else:
                self._judgement_cache.move_to_end(key)
        return rows

    def subject_judgement(self, scope, subject, kind, condition, route, observed_at, operation="MOVE"):
        rows = self._subject_judgement_rows(scope, subject, kind, condition, observed_at, operation)
        if not rows:
            return "UNKNOWN", 0
        return confidence_band(*evidence_totals(rows, scope=scope.key, subject=subject,
                                                route=route, observed_at=observed_at,
                                                complete=complete_condition(condition)))

    def _owned_scope(self, scope):
        return isinstance(scope, ExperienceScope) and scope.self_id == self._self_id

    def _experience(self, row, *, historical=False):
        result = Experience(*row, historical=historical)
        if result.skill != "MOVE":
            return result
        # The indexed result is already bounded. Only fetch the corresponding
        # raw event now, never query the long-term store for each frame.
        item = self._db.execute(
            "SELECT payload FROM records WHERE id=? AND kind='EXPERIENCE' AND source='Continuity'",
            (f"{result.session_id}:{result.event_id}",),
        ).fetchone()
        if item is None:
            return result
        try:
            event = json.loads(item[0])
            detail = event["payload"]
            if (event["event_type"] != "RUN_ENDED" or event["source"] != "Execution"
                    or (event["session_id"], event["event_id"], event["accepted_at"]) !=
                       (result.session_id, result.event_id, result.at)
                    or (detail["skill_id"], detail["outcome"], detail["reason"]) !=
                       (result.skill, result.outcome, result.reason)):
                return result
            return replace(result, subject_appraisal=_remembered_subject_appraisal(detail),
                           purpose_progress=_remembered_purpose_progress(detail),
                           movement_progress=_remembered_movement_progress(detail))
        except (AttributeError, KeyError, TypeError, ValueError):
            return result

    def recent_experience(self, scope, topic, refs):
        if not self._owned_scope(scope) or topic not in _TOPICS:
            return ()
        rows = []
        with self._lock:
            for session_id, event_id in refs[:_RECENT_LIMIT]:
                item = self._db.execute(
                    "SELECT session_id, event_id, at, skill, outcome, reason FROM experience_index"
                    " WHERE id=? AND scope=? AND topic=?",
                    (f"{session_id}:{event_id}", scope.key, topic),
                ).fetchone()
                if item:
                    rows.append(self._experience(item))
        return tuple(rows)

    @staticmethod
    def _query(exclude):
        return (
            "SELECT session_id, event_id, at, skill, outcome, reason FROM experience_index"
            " WHERE scope=? AND topic=?"
            + (" AND id NOT IN (" + ",".join("?" for _ in exclude) + ")" if exclude else "")
            + " ORDER BY at DESC, id DESC LIMIT ?"
        )

    def retrieve(self, scope, topic, *, exclude_event_ids=()):
        if not self._owned_scope(scope) or topic not in _TOPICS:
            return ()
        exclude = tuple(f"{session}:{event}" for session, event in exclude_event_ids[:_RECENT_LIMIT])
        params = (scope.key, topic, *exclude, RETRIEVED_LIMIT)
        with self._lock:
            return tuple(self._experience(row) for row in self._db.execute(self._query(exclude), params))

    @staticmethod
    def _historical_query(exclude):
        return (
            "SELECT session_id, event_id, at, skill, outcome, reason FROM experience_index"
            " WHERE json_valid(scope) AND json_extract(scope,'$[0]')=? AND json_extract(scope,'$[3]')=? AND topic=?"
            " AND session_id<>?"
            + (" AND id NOT IN (" + ",".join("?" for _ in exclude) + ")" if exclude else "")
            + " ORDER BY at DESC, id DESC LIMIT ?"
        )

    def retrieve_historical(self, scope, topic, *, exclude_event_ids=(), limit=RETRIEVED_LIMIT):
        """Only historical, scope-independent outcomes: never current authority."""
        if (not self._owned_scope(scope) or topic not in _TOPICS
                or type(limit) is not int or not 0 < limit <= RETRIEVED_LIMIT):
            return ()
        exclude = tuple(f"{session}:{event}" for session, event in exclude_event_ids[:_RECENT_LIMIT])
        params = (scope.self_id, scope.level, topic, scope.session_id, *exclude, limit)
        with self._lock:
            return tuple(self._experience(row, historical=True) for row in
                         self._db.execute(self._historical_query(exclude), params))

    def relationship(self, binding, *, disclosure, recent=()):
        """Bounded contacts, same route or explicitly verified account linkage.

        Identity linking authorizes no memory transfer: the destination's
        relationship_scope must independently permit these bounded counts.
        """
        speech = binding.speech
        speaker = speech.speaker
        if speaker is None and binding.talk is not None and binding.talk.audience.kind == "INDIVIDUAL":
            speaker = binding.talk.audience.actors[0]
        if (disclosure.self_id != self._self_id or disclosure.relationship_scope is None
                or speech.route != disclosure.relationship_scope or speaker is None
                or speaker == self._self_id):
            return None
        generation = binding.channel.generation if binding.channel is not None else None
        aliases = binding.relationship_aliases
        source = self._dialogue_sources.get((binding.session_id, speech.sequence, speaker, speech.route, generation))
        # An accepted current source fixes the total order even across route
        # generations with independently numbered streams.
        current_order = json.loads(source)["sequence"] if source is not None else None
        if aliases:
            actor_query = "(json_extract(payload,'$.payload.relationship_actor') IN (" + ",".join("?" for _ in aliases) + ") OR (target_type=? AND json_extract(payload,'$.payload.route')=? AND json_extract(payload,'$.payload.relationship_actor') IS NULL))"
            actor_params = (*aliases, speaker, speech.route)
        else:
            actor_query = "target_type=? AND json_extract(payload,'$.payload.route')=?"
            actor_params = (speaker, speech.route)
        if current_order is not None:
            order_query = "(json_extract(payload,'$.session_id') != ? OR json_extract(payload,'$.sequence') < ?)"
            order_params = (binding.session_id, current_order)
        elif binding.channel is None:
            order_query = "(json_extract(payload,'$.session_id') != ? OR json_extract(payload,'$.payload.speech_sequence') < ?)"
            order_params = (binding.session_id, speech.sequence)
        else:
            # Called on newly accepted stimulus before its Continuity write.
            # Earlier accepted events on other routes are already witnesses.
            order_query = ("(json_extract(payload,'$.session_id') != ? OR "
                           "json_extract(payload,'$.payload.route') != ? OR "
                           "json_extract(payload,'$.payload.channel_generation') IS NOT ? OR "
                           "json_extract(payload,'$.payload.speech_sequence') < ?)")
            order_params = (binding.session_id, speech.route, generation, speech.sequence)
        with self._lock:
            rows = self._db.execute(
                "SELECT id,json_extract(payload,'$.session_id'), json_extract(payload,'$.accepted_at'), "
                "json_extract(payload,'$.sequence'),json_extract(payload,'$.payload.response_to'), "
                "json_extract(payload,'$.payload.reaction') FROM records WHERE " + _RELATIONSHIP_WHERE +
                " AND " + actor_query + " AND " + order_query +
                " ORDER BY json_extract(payload,'$.accepted_at') DESC, "
                "json_extract(payload,'$.sequence') DESC,id DESC LIMIT ?",
                (*actor_params, *order_params, RELATIONSHIP_LIMIT),
            ).fetchall()
        evidence = {key: (session, at, seq, response, reaction)
                    for key, session, at, seq, response, reaction in rows}
        included = 0
        for event in reversed(recent):
            if event.get("event_type") not in ("SPEECH_RESPONSE_OBSERVED", "SPEECH_CONTACT_OBSERVED"):
                continue
            payload = event["payload"]
            session = event["session_id"]
            same_route = payload.get("target") == speaker and payload.get("route") == speech.route
            account = payload.get("relationship_actor")
            matched = (account in aliases or same_route and account is None) if aliases else same_route
            if event["source"] != "Perception" or payload.get("relationship") is not True or not matched:
                continue
            if session == binding.session_id:
                if current_order is not None:
                    if event["sequence"] >= current_order:
                        continue
                elif (binding.channel is None or payload.get("route") == speech.route
                      and payload.get("channel_generation") == generation):
                    if payload["speech_sequence"] >= speech.sequence:
                        continue
            key = session + ":" + event["event_id"]
            evidence[key] = (session, event["accepted_at"], event["sequence"],
                             payload.get("response_to"), payload.get("reaction"))
            included += 1
            if included >= RELATIONSHIP_LIMIT:
                break
        ordered = sorted(evidence.items(), key=lambda entry: (entry[1][1], entry[1][2], entry[0]),
                         reverse=True)[:RELATIONSHIP_LIMIT]
        return relationship_view(((session, at, dict(response_to=response, reaction=reaction))
                                  for _, (session, at, _, response, reaction) in ordered),
                                 route=speech.route, speaker=speaker, at=now())

    def _dialogue_scope(self, binding, disclosure):
        if (type(binding) is not SpeechBinding or type(binding.speech) is not Speech
                or type(disclosure) is not SharedContext or disclosure.self_id != self._self_id
                or disclosure.relationship_scope is None or binding.speech.route != disclosure.relationship_scope
                or binding.speech.speaker is None or binding.speech.speaker == self._self_id):
            return None
        try:
            if not valid_id(binding.session_id):
                return None
        except (TypeError, ValueError):
            return None
        return (binding.session_id, binding.speech.sequence, binding.speech.speaker, binding.speech.route,
                binding.channel.generation if binding.channel is not None else None)

    def register_dialogue_claim(self, binding, claim, event, *, disclosure):
        """Register a model-selected lexical self-report only from actual accepted speech."""
        key = self._dialogue_scope(binding, disclosure)
        if (key is None or type(claim) is not DialogueClaim or not claim.validate(binding.speech)
                or binding.talk is not None and claim.quote not in declarative_quotes(binding.speech.text)):
            return False
        session, sequence, actor, route, generation = key
        accepted = self._dialogue_sources.get(key)
        try:
            if (accepted is None or type(event) is not dict
                    or json.dumps(event, sort_keys=True, ensure_ascii=False) != accepted
                    or event["payload"]["text"] != binding.speech.text
                    or event["payload"].get("response_to") != binding.speech.response_to
                    or event["payload"].get("reaction") != binding.speech.reaction
                    or not valid_id(event["event_id"])
                    or type(event["sequence"]) is not int or event["sequence"] < 1):
                return False
            accepted_at = canonical_dialogue_time(event["accepted_at"])
        except (TypeError, ValueError, KeyError, RecursionError, OverflowError):
            return False
        if event["payload"].get("relationship_actor") != binding.relationship_actor:
            return False
        return self._insert_dialogue_claim(event, claim, accepted_at)

    @staticmethod
    def _claim_id(event):
        payload = event["payload"]
        return (f"dialogue:{event['session_id']}:{payload['speech_sequence']}"
                if payload.get("channel_generation") is None else
                f"dialogue:{event['session_id']}:{event['event_id']}")

    def _insert_dialogue_claim(self, event, claim, accepted_at, *, locked=False):
        # One immutable claim per actual accepted source, independent of how
        # it was interpreted (selected TALK or subsequent private DREAM).
        source = event["payload"]
        ident = self._claim_id(event)
        payload = dict(type=DIALOGUE_KIND, epistemic_status="HEARD", self_id=self._self_id,
                       actor=source["target"], route=source["route"], session_id=event["session_id"],
                       speech_sequence=source["speech_sequence"], event_id=event["event_id"],
                       accepted_at=accepted_at, sequence=event["sequence"], attribute=claim.attribute,
                       value=claim.value, quote=claim.quote, interpretation="UNVERIFIED")
        if source.get("channel_generation") is not None:
            payload["channel_generation"] = source["channel_generation"]
        if source.get("relationship_actor") is not None:
            payload["verified_account"] = source["relationship_actor"]

        def insert():
            return self._db.execute(
                "INSERT INTO records VALUES (?, 'KNOWLEDGE', ?, ?, ?) ON CONFLICT(id) DO NOTHING",
                (ident, source["target"], DIALOGUE_SOURCE, json.dumps(payload, ensure_ascii=False)),
            ).rowcount == 1
        if locked:
            return insert()
        with self._lock:
            return insert()

    def _dialogue_dream_projection(self, record_id, raw, session_id):
        """Exact accepted viewer source and optional existing self-report."""
        try:
            event = json.loads(raw)
            source = event["payload"]
            if (event["source"] != "Perception"
                    or event["event_type"] not in ("SPEECH_CONTACT_OBSERVED", "SPEECH_RESPONSE_OBSERVED")
                    or source.get("relationship") is not True
                    or source["target"] == self._self_id
                    or not valid_id(event["session_id"]) or not valid_id(event["event_id"])
                    or record_id != event["session_id"] + ":" + event["event_id"]
                    or type(event["sequence"]) is not int or event["sequence"] < 1):
                return None
            # Validate actual accepted text and binding shape; no display
            # name, utterance content or DREAM cue may supply actor identity.
            Speech(source["speech_sequence"], source["text"], source["target"], source["route"],
                   source.get("response_to"), source.get("reaction"))
            if not source["target"] or not source["route"]:
                return None
            at = canonical_dialogue_time(event["accepted_at"])
            ident = self._claim_id(event)
            stored = self._db.execute("SELECT payload FROM records WHERE id=? AND " + DIALOGUE_WHERE,
                                      (ident,)).fetchone()
            claim = None
            claim_payload = None
            if stored is not None:
                claim_payload = json.loads(stored[0])
                if (claim_payload["self_id"], claim_payload["actor"], claim_payload["route"],
                        claim_payload["event_id"], claim_payload["accepted_at"],
                        claim_payload.get("verified_account")) != (
                        self._self_id, source["target"], source["route"], event["event_id"], at,
                        source.get("relationship_actor")):
                    return None
                claim = DialogueClaim(*(claim_payload[k] for k in ("attribute", "value", "quote")))
            prior_attributes = ()
            if claim is None:
                # Same original actor/route/account scope and actual source
                # time, not time of DREAM. Reuse property keys on correction.
                prior = self._db.execute(
                    "SELECT json_extract(payload,'$.attribute') AS attribute FROM records WHERE " + DIALOGUE_WHERE +
                    " AND json_extract(payload,'$.self_id')=? AND target_type=? AND json_extract(payload,'$.actor')=?"
                    " AND json_extract(payload,'$.route')=? AND json_extract(payload,'$.verified_account') IS ?"
                    " AND json_extract(payload,'$.accepted_at')<=?"
                    " AND (json_extract(payload,'$.session_id')<>? OR json_extract(payload,'$.sequence')<?)"
                    " GROUP BY attribute ORDER BY MAX(json_extract(payload,'$.accepted_at')) DESC, attribute LIMIT ?",
                    (self._self_id, source["target"], source["target"], source["route"], source.get("relationship_actor"), at,
                     event["session_id"], event["sequence"], MAX_DIALOGUE_FACTS)).fetchall()
                prior_attributes = tuple(row[0] for row in prior if isinstance(row[0], str)
                                         and 1 <= len(row[0]) <= DIALOGUE_ATTRIBUTE_CHARS
                                         and row[0].isprintable() and row[0] == row[0].strip())
            row = DreamDialogue(record_id, session_id, dialogue_digest([event, claim_payload]), source["text"],
                                claim, prior_attributes)
            return row, event, ident
        except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
            return None

    def dream_dialogue_candidates(self, session_id, generation):
        if not self._self_id or not self._valid_dream_session(session_id, generation):
            return ()
        with self._lock:
            if not self._prepare_dream_review(session_id, generation):
                return ()
            # Try other pending originals before a malformed terminal's
            # source again. Once all have had an opportunity, start a new
            # cycle. Raw evidence and its review eligibility remain intact.
            def pending(exclude):
                filter_sql = (" AND id NOT IN (" + ",".join("?" for _ in exclude) + ")") if exclude else ""
                return self._db.execute(
                    "SELECT id,payload FROM records WHERE " + _RELATIONSHIP_WHERE +
                    " AND json_type(payload,'$.payload.text')='text' AND length(json_extract(payload,'$.payload.text'))>0"
                    " AND NOT EXISTS (SELECT 1 FROM dialogue_dream_review WHERE evidence=records.id)" +
                    filter_sql + " ORDER BY json_extract(payload,'$.accepted_at'),json_extract(payload,'$.sequence'),id LIMIT 8",
                    tuple(exclude)).fetchall()

            for excluding in (tuple(self._dialogue_dream_failed), ()):
                for record_id, raw in pending(excluding):
                    result = self._dialogue_dream_projection(record_id, raw, session_id)
                    if result is not None:
                        if not excluding:
                            self._dialogue_dream_failed.clear()
                        return (result[0],)
                if not excluding:
                    break
        return ()

    def defer_invalid_dream_dialogue(self, expected):
        """Rotate an exact original only after its submitted terminal failed parsing."""
        if type(expected) is not DreamDialogue:
            return False
        with self._lock:
            if expected.review_session != self._dream_session:
                return False
            original = self._db.execute("SELECT payload FROM records WHERE id=? AND " + _RELATIONSHIP_WHERE,
                                        (expected.record_id,)).fetchone()
            actual = self._dialogue_dream_projection(expected.record_id, original[0], expected.review_session) if original else None
            if actual is None or actual[0] != expected:
                return False
            self._dialogue_dream_failed[expected.record_id] = expected.digest
            self._dialogue_dream_failed.move_to_end(expected.record_id)
            while len(self._dialogue_dream_failed) > MAX_DIALOGUE_SOURCE_HISTORY:
                self._dialogue_dream_failed.popitem(last=False)
        return True

    def review_dream_dialogue(self, expected, session_id, generation, *, claim=None, cues=()):
        """Bind tags and optionally a missed HEARD claim to exactly one original."""
        if (not self._valid_dream_session(session_id, generation)
                or type(expected) is not DreamDialogue or expected.review_session != session_id
                or claim is not None and (type(claim) is not DialogueClaim or expected.claim is not None
                    or claim.quote not in declarative_quotes(expected.text))
                or type(cues) is not tuple
                or cues and ((claim is None and expected.claim is None)
                    or not validate_cues(((expected.record_id, cues),), {expected.record_id}))):
            return False
        with self._lock:
            if self._dream_session != session_id or generation < self._dream_generation:
                return False
            original = self._db.execute("SELECT payload FROM records WHERE id=? AND " + _RELATIONSHIP_WHERE,
                                        (expected.record_id,)).fetchone()
            if original is None:
                return False
            row = self._dialogue_dream_projection(expected.record_id, original[0], session_id)
            if row is None or row[0] != expected or self._db.execute(
                    "SELECT 1 FROM dialogue_dream_review WHERE evidence=?", (expected.record_id,)).fetchone():
                return False
            _, event, claim_id = row
            if not self._db.in_transaction:
                self._db.execute("BEGIN")
            self._db.execute("SAVEPOINT dialogue_review")
            try:
                if claim is not None and not self._insert_dialogue_claim(
                        event, claim, canonical_dialogue_time(event["accepted_at"]), locked=True):
                    self._db.execute("ROLLBACK TO dialogue_review")
                    return False
                if cues:
                    raw = self._db.execute("SELECT payload FROM records WHERE id=? AND " + DIALOGUE_WHERE,
                                           (claim_id,)).fetchone()
                    if raw is None:
                        self._db.execute("ROLLBACK TO dialogue_review")
                        return False
                    digest = dialogue_digest(json.loads(raw[0]))
                    self._db.executemany("INSERT OR IGNORE INTO memory_recall_cues VALUES (?,?,?)",
                                         ((claim_id, digest, cue) for cue in cues))
                self._db.execute("INSERT INTO dialogue_dream_review VALUES (?,?,?,?,?)",
                                 (expected.record_id, claim_id if (claim or expected.claim) else None,
                                  int(claim is not None), generation + 1, session_id))
            except (sqlite3.Error, ValueError, TypeError):
                self._db.execute("ROLLBACK TO dialogue_review")
                return False
            finally:
                self._db.execute("RELEASE dialogue_review")
            self._dialogue_dream_failed.pop(expected.record_id, None)
        return True

    def dialogue_facts(self, binding, *, disclosure, limit=MAX_DIALOGUE_FACTS):
        """Bounded typed same-actor self-reports. Exclude current/future same-session speech."""
        key = self._dialogue_scope(binding, disclosure)
        if key is None or type(limit) is not int or not 1 <= limit <= MAX_DIALOGUE_FACTS:
            return ()
        session, sequence, actor, route, generation = key
        accepted = self._dialogue_sources.get(key)
        if accepted is None:
            return ()
        current_event = json.loads(accepted)
        payload = current_event["payload"]
        if (payload["text"], payload.get("response_to"), payload.get("reaction")) != (
            binding.speech.text, binding.speech.response_to, binding.speech.reaction
        ):
            return ()
        try:
            current_at = canonical_dialogue_time(current_event["accepted_at"])
        except (ValueError, TypeError, KeyError, OverflowError):
            return ()
        where = (DIALOGUE_WHERE + " AND target_type=? AND json_extract(payload,'$.route')=? "
                 "AND (json_extract(payload,'$.session_id')<>? OR json_extract(payload,'$.sequence')<?) "
                 "AND json_extract(payload,'$.accepted_at')<=?")
        params = actor, route, session, current_event["sequence"], current_at
        if binding.relationship_actor is not None:
            where += " AND (json_extract(payload,'$.verified_account') = ? OR json_extract(payload,'$.verified_account') IS NULL)"
            params += (binding.relationship_actor,)
        else:
            where += " AND json_extract(payload,'$.verified_account') IS NULL"
        with self._lock:
            current = self._db.execute(
                "SELECT attribute,quote,id,payload FROM (SELECT json_extract(payload,'$.attribute') AS attribute,"
                "json_extract(payload,'$.quote') AS quote,json_extract(payload,'$.accepted_at') AS at,json_extract(payload,'$.sequence') AS seq,id,payload,"
                "ROW_NUMBER() OVER (PARTITION BY json_extract(payload,'$.attribute') ORDER BY "
                "json_extract(payload,'$.accepted_at') DESC,json_extract(payload,'$.sequence') DESC,id DESC) AS rank "
                "FROM records WHERE " + where + ") WHERE rank=1 ORDER BY at DESC,seq DESC,id DESC LIMIT ?",
                (*params, MAX_DIALOGUE_SOURCE_HISTORY),
            ).fetchall()
            # Scope/accepted source are checked *before* this bounded topic rank.
            # Four newer unrelated self-reports must not bury an older requested
            # attribute. No user name/actor is inferred from text.
            from .understanding_recall import ranked_dialogue_attributes
            topic = binding.talk.topic.terms if binding.talk is not None else ()
            ranked = []
            cue_keys = {}
            for attribute, quote, ident, raw in current:
                if not isinstance(attribute, str):
                    continue
                try:
                    cue_keys[ident] = dialogue_digest(json.loads(raw))
                except (ValueError, TypeError, RecursionError):
                    continue
                ranked.append((attribute, quote, ident))
            # Same scope-bounded candidate IDs only; one tag lookup rather
            # than a new DB/semantic pass per viewer attribute.
            tags = {}
            if cue_keys:
                cue_rows = self._db.execute(
                    "SELECT evidence,digest,cue FROM memory_recall_cues WHERE evidence IN (" +
                    ",".join("?" for _ in cue_keys) + ") ORDER BY evidence,cue",
                    tuple(cue_keys)).fetchall()
                for ident, digest, cue in cue_rows:
                    if cue_keys.get(ident) == digest and len(tags.setdefault(ident, [])) < 3:
                        tags[ident].append(cue)
            ranked = [(attribute, quote, tuple(tags.get(ident, ()))) for attribute, quote, ident in ranked]
            selected = ranked_dialogue_attributes(
                tuple(ranked), (binding.speech.text, *topic), limit=limit)
            evidence = [self._db.execute(
                "SELECT payload FROM records WHERE " + where
                + " AND json_extract(payload,'$.attribute')=? "
                  "ORDER BY json_extract(payload,'$.accepted_at') DESC, "
                  "json_extract(payload,'$.sequence') DESC,id DESC LIMIT ?",
                (*params, attribute, MAX_DIALOGUE_EVIDENCE),
            ).fetchall() for attribute in selected]
        results = []
        for rows in evidence:
            try:
                values = [json.loads(row[0]) for row in rows]
            except (ValueError, TypeError, RecursionError):
                continue
            if any(row.get("self_id") != self._self_id or row.get("actor") != actor
                   or row.get("route") != route for row in values):
                continue
            if (fact := project_dialogue_fact(values, now(), route=route, speaker=actor)) is not None:
                results.append(fact)
        return tuple(results)

    def _disclosed_experience(self, origin, event_id, session_id, *, same_session=False):
        """Internal projection only; an exact same-session grant is still historical."""
        if origin == session_id and not same_session:
            return None
        record_id = f"{origin}:{event_id}"
        index = self._db.execute(
            "SELECT id,scope,topic,at,skill,outcome,reason,session_id,event_id "
            "FROM experience_index WHERE id=? AND session_id=? AND event_id=?",
            (record_id, origin, event_id),
        ).fetchone()
        if index is None or index[5] not in ("SUCCESS", "FAILED"):
            return None
        try:
            projection = self._dream_projection(index, session_id, include_derived_context=False)
        except (ValueError, TypeError, KeyError):
            return None
        if projection is None:
            return None
        view = dict(skill=projection.skill, outcome=projection.outcome,
                    reason=projection.reason, epistemic_status="REMEMBERED",
                    scope_relationship=projection.scope_relationship)
        if projection.observed_types:
            view["observed_types"] = [list(row) for row in projection.observed_types]
        kinds = {key: value for key, value in projection.target
                 if key in ("item", "material", "product", "kind") and observed_entity_kind(value)}
        if kinds:
            view["subject"] = kinds
        changes = observed_changes(projection.facts)
        for attribute, subject in (("inventory", "item"), ("material", "material"), ("product", "product")):
            if subject not in kinds:
                changes.pop(attribute, None)
        if changes:
            view["changes"] = changes
        return view, index[2], projection

    def disclosed_experiences(self, refs, *, session_id):
        """Legacy non-TALK L2 path, retaining its existing disclosure contract."""
        result = []
        with self._lock:
            for origin, event_id in refs:
                row = self._disclosed_experience(origin, event_id, session_id)
                if row is not None:
                    result.append(row[0])
                    if len(result) >= RETRIEVED_LIMIT:
                        break
        return tuple(result)

    def _disclosed_lifecycle(self, origin, event_id):
        # These exact Continuity events have no physical index or durable
        # world identity. Share only the source-validated lifecycle fact.
        record = self._db.execute(
            "SELECT payload FROM records WHERE id=? AND kind='EXPERIENCE' AND source='Continuity'",
            (f"{origin}:{event_id}",),
        ).fetchone()
        if record is None:
            return None
        try:
            event = json.loads(record[0])
            body = event["payload"]
            kind = event["event_type"]
            if (event["session_id"] != origin or event["event_id"] != event_id
                    or kind not in ("BODY_DIED", "BODY_RESTORED")
                    or event["source"] != "Perception" or type(body) is not dict
                    or set(body) != {"target", "body_epoch", "frame_sequence"}
                    or body["target"] != "self" or type(body["body_epoch"]) is not int
                    or body["body_epoch"] <= 0 or type(body["frame_sequence"]) is not int
                    or body["frame_sequence"] < 0):
                return None
            at = canonical_dialogue_time(event["accepted_at"])
            if at is None:
                return None
        except (ValueError, TypeError, KeyError):
            return None
        return dict(skill=kind, outcome="FAILED" if kind == "BODY_DIED" else "SUCCESS",
                    reason=kind, epistemic_status="REMEMBERED",
                    scope_relationship="PAST_SESSION_CURRENT_WORLD_BODY_UNKNOWN",
                    observed_at=at, temporal_scope="HISTORICAL", kind="EXPERIENCE")

    def _recall_knowledge(self, ident):
        try:
            payload = self._external_record(ident)
            if payload is None:
                return None
            normalized = external.normalize({key: value for key, value in payload.items()
                                             if key not in ("epistemic_status", "verification_status",
                                                            "created_at", "latest_check")}, self._self_id)
            if external.record_key(normalized) != ident:
                return None
            stamp = canonical_dialogue_time(payload["created_at"])
            if stamp is None:
                return None
            view = dict(kind="KNOWLEDGE", source=normalized["source"], domain=normalized["domain"],
                        topic=normalized["topic"], subjects=normalized["subjects"],
                        text=normalized["text"], condition=normalized["condition"],
                        epistemic_status="REMEMBERED", verification="UNVERIFIED",
                        certainty="UNVERIFIED_CLAIM",
                        temporal_scope="HISTORICAL" if "scope" in normalized else "UNKNOWN",
                        remembered_at=stamp,
                        **({"observed_level": normalized["level"]} if "level" in normalized else {}))
            return RecallCandidate("KNOWLEDGE", view, (normalized["topic"],),
                tuple(normalized["subjects"]), world=normalized.get("level", normalized["domain"]),
                timestamp=stamp, identity=(ident,),
                labels=tuple((field, key, tuple(values))
                             for field, mapping in normalized.get("labels", {}).items()
                             for key, values in mapping.items()),
                label_level=normalized.get("level"))
        except (ValueError, TypeError, KeyError):
            return None

    def _shared_experience_refs(self, disclosure, session_id):
        refs = disclosure.experience_refs
        if disclosure.session_experiences and len(refs) < MAX_SHARED_EXPERIENCES:
            # Only the exact current session's accepted physical records,
            # with a bounded explicit owner opt-in. Never a dialogue grant.
            recent = self._db.execute(
                "SELECT session_id,event_id FROM experience_index WHERE session_id=?"
                " AND json_valid(scope) AND json_extract(scope,'$[0]')=?"
                " AND outcome IN ('SUCCESS','FAILED') ORDER BY at DESC,id DESC LIMIT ?",
                (session_id, self._self_id, MAX_SHARED_EXPERIENCES),
            ).fetchall()
            refs = tuple(dict.fromkeys((*refs, *recent)))[:MAX_SHARED_EXPERIENCES]
        return refs

    def _shared_recall_candidates(self, kind, disclosure, session_id, *, experience_refs=None):
        # Caller holds Memory's lock. Only a subset of the same exact grant
        # may be prepared incrementally, never an ungranted replacement.
        if kind == "EXPERIENCE":
            refs = self._shared_experience_refs(disclosure, session_id)
            for origin, event_id in refs:
                if experience_refs is not None and (origin, event_id) not in experience_refs:
                    continue
                row = self._disclosed_experience(origin, event_id, session_id, same_session=True)
                if row is None:
                    view = self._disclosed_lifecycle(origin, event_id)
                    if view is None:
                        continue
                    topic, subjects, world = "body", (), None
                    if origin == session_id:
                        view["scope_relationship"] = "EARLIER_ACTION_CURRENT_STATE_UNVERIFIED"
                else:
                    view, topic, projection = row
                    subjects = tuple(dict.fromkeys((*view.get("subject", {}).values(),
                                                    *(name for _, name in projection.observed_types))))
                    world = projection.observed_level if disclosure.experience_context else None
                    view.update(kind="EXPERIENCE", temporal_scope="HISTORICAL",
                                observed_at=projection.at, observed_level=projection.observed_level)
                    if view["observed_level"] is None:
                        view.pop("observed_level")
                timestamp = canonical_dialogue_time(view["observed_at"])
                if not disclosure.experience_context:
                    view.pop("observed_at", None)
                    view.pop("observed_level", None)
                names = self._display_subject_labels(origin, view.get("subject", {}),
                                                   view.get("observed_types", ()))
                if names:
                    # Context's existing localized-name budget is eight
                    # forms. Keep all validated aliases for retrieval only.
                    visible = {}
                    for subject, language, label in tuple((subject, language, label)
                            for subject, forms in sorted(names.items())
                            for language, label in sorted(forms.items()))[:8]:
                        visible.setdefault(subject, {})[language] = label
                    view["display_names"] = {"source": "WorldBodyDisplay", "subjects": visible}
                yield RecallCandidate("EXPERIENCE", view, (topic,), subjects,
                    skill=view["skill"], world=world, outcome=view["outcome"],
                    timestamp=timestamp, identity=(origin, event_id),
                    local_subject_labels=tuple((subject, tuple(forms.values()))
                                               for subject, forms in sorted(names.items())))
        elif kind == "KNOWLEDGE":
            for ident in disclosure.knowledge_refs:
                if (row := self._recall_knowledge(ident)) is not None:
                    yield row

    def recall_shared_candidates(self, disclosure, *, session_id):
        """One bounded pass over the exact permitted records; no DB-wide scan."""
        if not isinstance(disclosure, SharedContext) or disclosure.self_id != self._self_id:
            return ()
        with self._lock:
            return tuple(row for kind in ("EXPERIENCE", "KNOWLEDGE")
                         for row in self._shared_recall_candidates(kind, disclosure, session_id))

    def prepare_semantic_recall(self, candidates, encoder, *, session_id=None, generation=None, disclosure=None):
        # A session's explicit disclosure is prepared once before cognition;
        # raw Memory need not be scanned or embedded. Existing vectors are
        # reusable by normalized content digest, never a grant.
        if self._valid_dream_session(session_id,generation):
            with self._lock:
                if not self._prepare_dream_review(session_id,generation):
                    raise ValueError("stale DREAM review generation")
        index = SemanticRecallIndex(self._db, self._lock, encoder)
        added = index.prepare(candidates)
        self._semantic_recall = index
        if isinstance(disclosure, SharedContext) and disclosure.self_id == self._self_id:
            self._semantic_grant, self._semantic_session = disclosure, session_id
        return added

    def _refresh_semantic_safely(self, event, scope, *, indexed=False):
        try:
            self._refresh_semantic(event, scope, indexed=indexed)
        except (sqlite3.Error, ValueError, TypeError, RuntimeError, OSError, KeyError):
            # Optional derived index failure must never corrupt writer progress.
            pass

    def _refresh_semantic(self, event, scope, *, indexed=False):
        """The existing FIFO writer prepares only newly relevant digest keys.
        Raw insert is complete even when the optional CPU index fails."""
        index, grant, session = self._semantic_recall, self._semantic_grant, self._semantic_session
        if index is None or grant is None:
            return
        origin = event["session_id"]
        kind = event["event_type"]
        ref = (origin, event["event_id"])
        # Only dirty authorized records or a newly accepted label. DREAM
        # reviews only mark pending source IDs; their next terminal drains it.
        with self._lock:
            pending = self._semantic_pending
            if kind == "DISPLAY_NAMES_OBSERVED":
                dirty = {pair for pair in grant.experience_refs if pair[0] == origin}
                dynamic_labels = grant.session_experiences and origin == session
            else:
                dirty = {ref} if ref in grant.experience_refs or (
                    grant.session_experiences and indexed and origin == session and self._owned_scope(scope)) else set()
                dynamic_labels = False
            if not (dirty or pending or dynamic_labels):
                return
            dirty |= pending
            if dynamic_labels:
                dirty.update(ref for ref in self._shared_experience_refs(grant, session) if ref[0] == origin)
            rows = tuple(self._shared_recall_candidates("EXPERIENCE", grant, session, experience_refs=dirty))
            self._semantic_pending = set()
        index.prepare(rows)

    @property
    def semantic_recall_ready(self):
        return self._semantic_recall is not None

    def semantic_recall(self, candidates, query, *, limit):
        index = self._semantic_recall
        if index is None:
            return ()
        try:
            return index.search(candidates, query, limit=limit, at=now())
        except (sqlite3.Error, ValueError, RuntimeError, OSError):
            # Index/model failure is not a reason to fabricate a hit, access
            # an ungranted record, or halt an ordinary speech decision.
            return ()

    def recall_shared(self, query, disclosure, *, session_id):
        """Explicit typed lookup retained for non-automatic diagnostic callers."""
        if (not isinstance(query, RecallQuery) or not isinstance(disclosure, SharedContext)
                or disclosure.self_id != self._self_id):
            return ()
        with self._lock:
            result = [row for row in self._shared_recall_candidates(query.kind, disclosure, session_id)
                      if row.matches(query)]
        result.sort(key=lambda row: (row.timestamp, row.identity), reverse=True)
        return tuple(row.projection for row in result[:RETRIEVED_LIMIT])

    @staticmethod
    def _valid_dream_session(session_id, generation):
        return (type(session_id) is str and bool(session_id) and len(session_id) <= 128
                and type(generation) is int and 0 <= generation < 2**63 - 1)

    def _prepare_dream_review(self, session_id, generation):
        # Called under the same lock as candidate lookup and progress writes.
        # A prior-session marker beyond the restored JSON generation was
        # committed before save publication; recover only those unpublished
        # reviews, not reviews whose Understanding update was made durable.
        if self._dream_session != session_id:
            predicate = (" WHERE json_valid(scope) AND json_extract(scope,'$[0]')=?"
                         " AND dream_generation>? AND dream_session<>?")
            parameters = (self._self_id, generation, session_id)
            if not self._db.in_transaction:
                self._db.execute("BEGIN")
            self._db.execute("SAVEPOINT dream_recover")
            try:
                # The derived link must not outlive an unpublished review.
                self._db.execute(
                    "DELETE FROM memory_association_evidence WHERE evidence IN "
                    "(SELECT id FROM experience_index" + predicate + ")", parameters)
                self._db.execute(
                    "DELETE FROM memory_recall_cues WHERE evidence IN "
                    "(SELECT id FROM experience_index" + predicate + ")", parameters)
                self._db.execute(
                    "UPDATE experience_index SET dream_generation=NULL,dream_session=NULL" + predicate,
                    parameters)
                pending = ("SELECT claim FROM dialogue_dream_review WHERE generation>? AND session<>?")
                self._db.execute(
                    "DELETE FROM memory_recall_cues WHERE evidence IN (" + pending + ")",
                    (generation, session_id))
                self._db.execute(
                    "DELETE FROM records WHERE id IN (" + pending + " AND generated=1)",
                    (generation, session_id))
                self._db.execute("DELETE FROM dialogue_dream_review WHERE generation>? AND session<>?",
                                 (generation, session_id))

            except sqlite3.Error:
                self._db.execute("ROLLBACK TO dream_recover")
                raise
            finally:
                self._db.execute("RELEASE dream_recover")
            self._dream_session, self._dream_generation = session_id, generation
        elif generation < self._dream_generation:
            return False
        else:
            self._dream_generation = generation
        return True

    @staticmethod
    def _dream_query(*, recent=False):
        priority = "" if recent else "CASE WHEN outcome='FAILED' THEN 0 ELSE 1 END, "
        return (
            "SELECT id,scope,topic,at,skill,outcome,reason,session_id,event_id FROM experience_index"
            " WHERE json_valid(scope) AND json_extract(scope,'$[0]')=? AND dream_generation IS NULL"
            f" ORDER BY {priority}at DESC,id DESC LIMIT ?"
        )

    def _dream_projection(self, index, session_id, *, include_derived_context=True):
        if index is None:
            return None
        record_id, scope_key, topic, at, skill, outcome, reason, origin_session, event_id = index
        parsed = json.loads(scope_key)
        if (not isinstance(parsed, list) or len(parsed) != 5 or parsed[0] != self._self_id
                or parsed[1] != origin_session or record_id != f"{origin_session}:{event_id}"
                or type(parsed[2]) is not int or parsed[2] < 0
                or type(parsed[3]) is not str or not parsed[3]
                or type(parsed[4]) is not int or parsed[4] < 1):
            return None
        scope = ExperienceScope(*parsed)
        item = self._db.execute(
            "SELECT payload FROM records WHERE id=? AND kind='EXPERIENCE' AND source='Continuity'",
            (record_id,),
        ).fetchone()
        if item is None:
            return None
        event = json.loads(item[0])
        if (not isinstance(event, dict) or not isinstance(event.get("payload"), dict)
                or event.get("event_id") != event_id):
            return None
        try:
            if _index_values(event, scope) != (scope_key, topic, at, skill, outcome, reason):
                return None
        except (KeyError, TypeError, ValueError):
            return None
        projection = dream_projection(record_id, event, skill, outcome, reason, at, origin_session,
                                      session_id, scope.level)
        if projection is not None and (skill in {"PICKUP", "CRAFT"} or skill in MENU_ACTION_OPERATIONS) and outcome == "SUCCESS":
            projection = self._dream_linked_measurement(projection, event["payload"], scope)
        if projection is not None and skill in {"DIG", "PLACE", "MOVE"} and outcome in {"SUCCESS", "FAILED"}:
            projection = self._dream_linked_measurement(projection, event["payload"], scope)
        if projection is not None and include_derived_context:
            appraisal = _remembered_subject_appraisal(event["payload"])
            if appraisal:
                projection = replace(projection, facts=projection.facts + appraisal)
            movement = _remembered_movement_progress(event["payload"])
            if movement:
                projection = replace(projection, facts=projection.facts + (("movement_progress", dict(movement)),))
            progress = _remembered_purpose_progress(event["payload"])
            if progress:
                projection = replace(projection, facts=projection.facts + (
                    ("purpose_progress", tuple(dict(row) for row in progress)),))
        return projection

    def _dream_linked_measurement(self, projection, detail, scope):
        # PICKUP's opaque action target is not an item name. Only an existing
        # independently correlated same-run Action experiment can qualify
        # the historical delta; merely successful acquisition cannot.
        links = [detail.get("hypothesis_verification")]
        ordinary = detail.get("ordinary_hypothesis_verification")
        if isinstance(ordinary, list):
            links.extend(ordinary[:8])
        # The same terminal has one independently observed effect. One
        # valid linked measurement suffices; don't duplicate facts per hypothesis.
        for link in links:
            measured = self._dream_measurement_for_link(projection, detail, scope, link)
            if measured != projection:
                return measured
        # No past prediction is required for an ordinary independently
        # observed terminal to be useful evidence. Do not manufacture one.
        observation = detail.get("ordinary_observed_outcome")
        native = detail.get("native_evidence")
        if not isinstance(observation, dict) or not isinstance(native, dict):
            return projection
        try:
            actual = observation["observed_outcome"]
            # Reuse the strict persisted-probe decoder, not its prediction.
            probe = action_prediction_from_record(dict(hypothesis_index=0, expected_delta=0,
                probe=observation["probe"])).probe
            issued, observed = observation["issued_sequence"], observation["observed_sequence"]
        except (TypeError, KeyError, ValueError):
            return projection
        if (probe.predicate != "ACTION_OBSERVED_OUTCOME" or probe.operation != projection.operation
                or probe.scope != (scope.self_id, scope.session_id, scope.body_epoch,
                                  (scope.level, scope.native_epoch))
                or probe.target != detail.get("bound_target", detail.get("target"))
                or actual != projection.outcome or actual not in {"SUCCESS", "FAILED"}
                or type(issued) is not int or type(observed) is not int or not 0 <= issued < observed
                or type(detail.get("before_sequence")) is not int or detail["before_sequence"] > issued
                or type(detail.get("after_sequence")) is not int or detail["after_sequence"] < observed
                or native.get("after") != observed
                or detail.get("reason") not in (
                    {"DIG": {"OBSERVED_BLOCK_REMOVAL"}, "PLACE": {"OBSERVED_PLACEMENT"},
                     "MOVE": {"DESTINATION_ARRIVED"}}[probe.operation]
                    if actual == "SUCCESS" else
                    {"DESTINATION_BLOCKED", "DESTINATION_NO_PROGRESS"} if probe.operation == "MOVE" else set()
                )
                or probe.operation != "MOVE" and not (
                    type(native.get("before")) is int and type(native.get("ack")) is int
                    and issued <= native["before"] < native["ack"] < observed)):
            return projection
        return replace(projection, facts=projection.facts + (("local_action_observation", dict(
            cell=probe.cell, subject=probe.subject, observed_outcome=actual,
            basis="SINGLE_ORDINARY_OBSERVED_ACTION_CURRENT_UNVERIFIED",
        )),))

    def _dream_measurement_for_link(self, projection, detail, scope, link):
        native = detail.get("native_evidence")
        if (not isinstance(link, dict) or not isinstance(native, dict)
                or not isinstance(link.get("knowledge_id"), str)):
            return projection
        row = self._db.execute(
            "SELECT payload FROM records WHERE id=? AND kind='KNOWLEDGE' AND source='Execution'",
            (link["knowledge_id"],),
        ).fetchone()
        if row is None:
            return projection
        fact = json.loads(row[0])
        if not isinstance(fact, dict) or not isinstance(evidence := fact.get("evidence"), dict):
            return projection
        if evidence.get("predicate") == "ACTION_OBSERVED_OUTCOME":
            return self._dream_linked_outcome(projection, detail, scope, fact, evidence, link, native)
        if evidence.get("predicate") in (None, "BLOCK_NAME", "BODY_METER", "INVENTORY_COUNT"):
            if (projection.operation != "MOVE" or projection.outcome != "SUCCESS"
                    or projection.reason not in {"OBSERVED_PROGRESS","OBSERVED_ARRIVAL"}
                    or (evidence.get("session_id"),evidence.get("body_epoch"),
                        evidence.get("level"),evidence.get("native_epoch")) != (
                            scope.session_id,scope.body_epoch,scope.level,scope.native_epoch)
                    or (evidence.get("run_id"),evidence.get("request_id")) != (
                        detail.get("run_id"),detail.get("request_id"))
                    or fact.get("question_id") != link.get("question_id")
                    or fact.get("hypothesis_index") != link.get("hypothesis_index")
                    or fact.get("verification_status") != link.get("status")
                    or type(evidence.get("observed_sequence")) is not int
                    or type(detail.get("before_sequence")) is not int
                    or type(detail.get("after_sequence")) is not int
                    or not detail["before_sequence"] < evidence["observed_sequence"] <= detail["after_sequence"]):
                return projection
            view = self._verified_inspection(link["knowledge_id"],fact)
            if view is None:
                return projection
            view["knowledge_id"] = view.pop("record_id")
            view["predicate"] = view.get("predicate","BLOCK_KIND")
            view["subject"] = view.get("subject",view.get("meter",view.get("expected_block",view.get("expected_kind"))))
            return replace(projection, verification=tuple(view.items()))
        before, after, actual, expected = (evidence.get(k) for k in (
            "before_count", "after_count", "observed_delta", "expected_delta"))
        issued, prior, observed = (evidence.get(k) for k in (
            "issued_sequence", "before_sequence", "observed_sequence"))
        subject = evidence.get("subject")
        if not (
            evidence.get("predicate") == "ACTION_INVENTORY_DELTA" and evidence.get("operation") == projection.operation
            and evidence.get("reason") == detail.get("reason")
            and fact.get("epistemic_status") == "OBSERVED"
            and fact.get("question_id") == link.get("question_id")
            and fact.get("hypothesis_index") == link.get("hypothesis_index")
            and link["knowledge_id"] == f"{fact.get('question_id')}:action-prediction:{fact.get('hypothesis_index')}"
            and (evidence.get("self_id"), evidence.get("session_id"), evidence.get("body_epoch"),
                 evidence.get("level"), evidence.get("native_epoch")) == (
                 scope.self_id, scope.session_id, scope.body_epoch, scope.level, scope.native_epoch)
            and (evidence.get("run_id"), evidence.get("request_id")) == (detail.get("run_id"), detail.get("request_id"))
            and all(type(v) is int for v in (before, after, actual, expected, issued, prior, observed))
            and 0 <= before <= LIMITS["Inventory"] and 0 <= after <= LIMITS["Inventory"] and actual == after - before
            and 0 <= before + expected <= LIMITS["Inventory"] and 0 <= issued < prior < observed
            and native.get("before") == prior and native.get("after") == observed
            # ACQUIRE is a passive correlated vanilla pickup: no game-effect ACK.
            and "ack" in native and (native["ack"] is None if projection.operation == "ACQUIRE"
                else type(native["ack"]) is int and prior < native["ack"] < observed)
            and fact.get("verification_status") == link.get("status") ==
                ("SUPPORTED" if actual == expected else "REFUTED")
            and observed_entity_kind(subject)
        ):
            return projection
        if "action_probe" in evidence and not self._dream_confirm_prediction(detail, scope, fact, evidence, link):
            return projection
        role = evidence.get("transfer_role")
        context = (("transfer_role", role),) if projection.operation == "DEPOSIT" and role in {"input", "fuel", "storage"} else ()
        measured = (("inventory_before", before), ("inventory_after", after), ("observed_delta", actual))
        # CRAFT and PLACE may already expose independently proved details.
        return replace(projection,
                       target=projection.target or (("item", subject),) + context,
                       facts=tuple(dict((*projection.facts, *measured)).items()),
                       verification=(("knowledge_id", link["knowledge_id"]), ("predicate", evidence["predicate"]),
                                     ("subject", subject), ("verification_status", link["status"]),
                                     ("expected_delta", expected), ("observed_delta", actual)))

    def _dream_linked_outcome(self, projection, detail, scope, fact, evidence, link, native):
        # An exact experimental terminal is historical, not a current route,
        # capability or proof of a different Skill. Recheck both durable copies
        # of its witness before projecting a cell or the prediction.
        issued, observed = (evidence.get(k) for k in ("issued_sequence", "observed_sequence"))
        cell = evidence.get("action_cell")
        actual, expected = (evidence.get(k) for k in ("observed_outcome", "expected_outcome"))
        operation = projection.operation
        reason = detail.get("reason")
        success_reason = {"DIG": "OBSERVED_BLOCK_REMOVAL", "PLACE": "OBSERVED_PLACEMENT",
                          "MOVE": "DESTINATION_ARRIVED"}.get(operation)
        known = (actual == "SUCCESS" and reason == success_reason or
                 actual == "FAILED" and operation == "MOVE" and
                 reason in {"DESTINATION_BLOCKED", "DESTINATION_NO_PROGRESS"})
        if not (
            operation in {"DIG", "PLACE", "MOVE"} and known
            and evidence.get("operation") == operation and evidence.get("reason") == reason
            and actual == projection.outcome and expected in {"SUCCESS", "FAILED"}
            and type(evidence.get("expected_delta")) is int
            and evidence["expected_delta"] == int(expected == "SUCCESS")
            and fact.get("epistemic_status") == "OBSERVED"
            and fact.get("question_id") == link.get("question_id")
            and fact.get("hypothesis_index") == link.get("hypothesis_index")
            and link["knowledge_id"] == f"{fact.get('question_id')}:action-prediction:{fact.get('hypothesis_index')}"
            and fact.get("verification_status") == link.get("status") ==
                ("SUPPORTED" if actual == expected else "REFUTED")
            and (evidence.get("self_id"), evidence.get("session_id"), evidence.get("body_epoch"),
                 evidence.get("level"), evidence.get("native_epoch")) == (
                 scope.self_id, scope.session_id, scope.body_epoch, scope.level, scope.native_epoch)
            and (evidence.get("run_id"), evidence.get("request_id")) == (detail.get("run_id"), detail.get("request_id"))
            and type(issued) is int and type(observed) is int and 0 <= issued < observed
            and type(detail.get("before_sequence")) is int and detail["before_sequence"] <= issued
            and type(detail.get("after_sequence")) is int and detail["after_sequence"] >= observed
            and native.get("after") == observed and observed_entity_kind(evidence.get("subject"))
            and type(cell) is list and len(cell) == 3 and all(type(n) is int for n in cell)
            and (operation == "MOVE" or all(type(native.get(k)) is int for k in ("before", "ack"))
                 and issued <= native["before"] < native["ack"] < observed)
        ):
            return projection
        if not self._dream_confirm_prediction(detail, scope, fact, evidence, link):
            return projection
        return replace(projection, facts=projection.facts + (("local_action_verification", dict(
            cell=tuple(cell), subject=evidence["subject"], expected_outcome=expected,
            observed_outcome=actual, verification_status=link["status"],
            basis="SINGLE_OBSERVED_ACTION_CURRENT_UNVERIFIED",
        )),), verification=(("knowledge_id", link["knowledge_id"]), ("predicate", evidence["predicate"]),
                             ("subject", evidence["subject"]), ("verification_status", link["status"]),
                             ("expected_outcome", expected), ("observed_outcome", actual)))

    def _dream_confirm_prediction(self, detail, scope, fact, evidence, link):
        """Correlate both durable copies and the newly qualified execution probe."""
        row = self._db.execute(
            "SELECT payload FROM records WHERE id=? AND kind='QUESTION' AND source='Execution'",
            (fact["question_id"],)).fetchone()
        if row is None:
            return False
        try:
            original = json.loads(row[0])
            prediction = _stored_action_prediction(original["observation"])
            if prediction is None:
                return False
            index = fact["hypothesis_index"]
            if (type(index) is not int or index < 0 or prediction.hypothesis_index != index
                    or prediction.expected_delta != evidence["expected_delta"]
                    or prediction.probe.predicate != evidence["predicate"]
                    or prediction.probe.operation != evidence["operation"]
                    or prediction.probe.subject != evidence["subject"]
                    or prediction.probe.scope != (scope.self_id, scope.session_id, scope.body_epoch,
                                                  (scope.level, scope.native_epoch))
                    or (prediction.probe.cell is not None
                        and list(prediction.probe.cell) != evidence.get("action_cell"))
                    or original["source"]["session_id"] != scope.session_id
                    or original["source"]["request_id"] != fact["question_id"]
                    or original["observation"]["input_sequence"] > evidence["issued_sequence"]
                    or original["result"]["hypotheses"][index]["status"] != link["status"]
                    or original["result"]["hypotheses"][index]["evidence"] != evidence):
                return False
            if "action_probe" in evidence:
                current = action_prediction_from_record({
                    "hypothesis_index": index, "expected_delta": evidence["expected_delta"],
                    "probe": evidence["action_probe"],
                }).probe
                return equivalent_action_probe(prediction.probe, current) and current.target == detail.get("bound_target", detail.get("target"))
            # Legacy witness: old MOVE link did not record its renewed
            # frontier token; retain historic semantics for this format.
            return prediction.probe.operation == "MOVE" or prediction.probe.target == detail.get("target")
        except (KeyError, IndexError, TypeError, ValueError):
            return False

    def dream_candidates(self, session_id, generation):
        """Indexed, bounded prior observations not yet reviewed in a durable DREAM."""
        if not self._self_id or not self._valid_dream_session(session_id, generation):
            return ()
        with self._lock:
            if not self._prepare_dream_review(session_id, generation):
                return ()
            # Small indexed oversample tolerates isolated malformed/missing
            # old payloads without marking them reviewed or scanning history.
            # A corrupt entire top window fails closed rather than guessing.
            rows = self._db.execute(self._dream_query(), (self._self_id, 8)).fetchall()
            # A dense failure stream must not hide a recent supported or
            # refuted experiment simply because its physical action succeeded.
            recent = self._db.execute(self._dream_query(recent=True), (self._self_id, 8)).fetchall()
            rows = tuple(dict.fromkeys((*rows, *recent)))
            results = []
            for row in rows:
                if (projection := self._dream_projection(row, session_id)) is not None:
                    results.append((row[1], projection))
            results.sort(key=lambda item: not bool(item[1].verification))
            if not results:
                return ()
            scope, first = results[0]
            # Prefer a distinct opposite result with the same validated typed
            # target and original scope from this already bounded window.
            # The projected pair remains historical and does not prove equal
            # tools/environment or a universal causal relation.
            opposite = next((item for other_scope, item in results[1:]
                             if other_scope == scope and related_outcome_pair(first, item)), None)
            if opposite is not None:
                return first, opposite
            return tuple(item for _,item in results[:RETRIEVED_LIMIT])

    def review_dream_experiences(self, experiences, session_id, generation, *, recall_cues=()):
        """Mark only the exact still-pending presented records after a validated DREAM."""
        if (not self._valid_dream_session(session_id, generation)
                or type(experiences) is not tuple or not 1 <= len(experiences) <= RETRIEVED_LIMIT
                or any(type(row) is not DreamExperience or row.review_session != session_id for row in experiences)
                or len({r.record_id for r in experiences}) != len(experiences)):
            return False
        if not validate_cues(recall_cues, {row.record_id for row in experiences}):
            return False
        with self._lock:
            if self._dream_session != session_id or generation < self._dream_generation:
                return False
            for expected in experiences:
                row = self._db.execute(
                    "SELECT id,scope,topic,at,skill,outcome,reason,session_id,event_id FROM experience_index"
                    " WHERE id=? AND dream_generation IS NULL",
                    (expected.record_id,),
                ).fetchone()
                if self._dream_projection(row, session_id) != expected:
                    return False
            if not self._db.in_transaction:
                self._db.execute("BEGIN")
            self._db.execute("SAVEPOINT dream_review")
            try:
                for expected in experiences:
                    cursor = self._db.execute(
                        "UPDATE experience_index SET dream_generation=?,dream_session=?"
                        " WHERE id=? AND dream_generation IS NULL",
                        (generation + 1, session_id, expected.record_id),
                    )
                    if cursor.rowcount != 1:
                        self._db.execute("ROLLBACK TO dream_review")
                        return False
                    # Derived from this independently validated measured
                    # record, in the same review transaction. Source remains
                    # immutable; duplicate reviews cannot reinforce a link.
                    self._db.executemany(
                        "INSERT OR IGNORE INTO memory_association_evidence VALUES (?,?,?,?,?)",
                        dream_associations(expected),
                    )
                    # Cues are derived metadata only. Digest binds the
                    # exact shareable projection, not a new source/claim.
                    cues = dict(recall_cues).get(expected.record_id, ())
                    if cues:
                        origin, event_id = expected.record_id.split(":", 1)
                        raw = self._disclosed_experience(origin, event_id, session_id, same_session=True)
                        if raw is None:
                            continue
                        view, _, _ = raw
                        digest = cue_source_digest(expected.record_id, view)
                        self._db.executemany(
                            "INSERT OR IGNORE INTO memory_recall_cues VALUES (?,?,?)",
                            ((expected.record_id, digest, cue) for cue in cues),
                        )
            except sqlite3.Error:
                self._db.execute("ROLLBACK TO dream_review")
                raise
            finally:
                self._db.execute("RELEASE dream_review")
            if self._semantic_grant is not None:
                self._semantic_pending.update(tuple(record_id.split(":", 1)) for record_id, _ in recall_cues)
        return True

    def historical_beds(self, scope):
        """Same-Self historical locations, not same-world identity or movement permission."""
        if not self._owned_scope(scope):
            return ()
        # Limit via the existing ownership/dimension/topic index before reading
        # the exact original record. Never scan older unscoped experience.
        query = self._historical_query(())
        with self._lock:
            rows = self._db.execute(
                query, (scope.self_id, scope.level, "shelter", scope.session_id, RETRIEVED_LIMIT),
            ).fetchall()
            out = []
            for session_id, event_id, at, _, _, _ in rows:
                item = self._db.execute(
                    "SELECT payload FROM records WHERE id=? AND kind='EXPERIENCE' AND source='Continuity'",
                    (f"{session_id}:{event_id}",),
                ).fetchone()
                if item is not None:
                    event = json.loads(item[0])
                    if ((event.get("session_id"), event.get("event_id")) == (session_id,event_id)
                            and (cell := witnessed_bed_cell(event)) is not None):
                        geometry = event.get("payload", {}).get("observed_living_space")
                        # Copy only the bounded observed summary and never infer
                        # an enduring shelter or a current world from history.
                        if (type(geometry) is not dict or geometry.get("completion") != "UNVERIFIED"
                                or set(geometry) != {"anchor","floor","headroom","cover","interior_cells","boundary","fixtures","completion"}):
                            geometry = None
                        out.append(HistoricalBed(session_id,event_id,at,cell,geometry))
            return tuple(out)

    def checkpoint_prefix(self):
        """Capture in the owner loop alongside the Continuity snapshot."""
        return self._accepted, self.dropped

    async def wait_checkpoint_prefix(self, prefix):
        """Wait only for captured FIFO writes, including in-flight, without a DB lock."""
        accepted, dropped = prefix
        while self._written < accepted:
            self._progress.clear()
            await self._progress.wait()
        return dict(
            accepted=accepted,
            written=accepted,
            dropped=dropped,
            status="INCOMPLETE" if dropped else "COMPLETE",
        )

    async def consume(self):
        while (item := await self.queue.get()) is not None:
            write = asyncio.create_task(asyncio.to_thread(self._store, *item))
            try:
                await asyncio.shield(write)
            except asyncio.CancelledError:
                await write
                raise
            finally:
                if write.done() and not write.cancelled() and write.exception() is None:
                    self._written += 1
                    self._progress.set()

    def commit(self):
        with self._lock:
            self._db.commit()

    def inspect(self, record_id):
        with self._lock:
            row = self._db.execute(
                "SELECT kind,payload FROM records WHERE id=?", (record_id,)
            ).fetchone()
        return {"kind": row[0], "payload": json.loads(row[1])} if row else None

    def import_external_knowledge(self, rows):
        """Explicit attributed, unverified operator claims; no experience writes."""
        if (not self._self_id or type(rows) not in (tuple, list)
                or not 1 <= len(rows) <= external.MAX_ROWS):
            raise ValueError("invalid external knowledge batch")
        normalized = tuple(external.normalize(row, self._self_id) for row in rows)
        ids = tuple(external.record_key(row) for row in normalized)
        inserted_ids = []
        with self._lock:
            if not self._db.in_transaction:
                self._db.execute("BEGIN")
            self._db.execute("SAVEPOINT external_import")
            try:
                for ident, row in zip(ids, normalized, strict=True):
                    stamp = now()
                    payload = dict(row, epistemic_status="REMEMBERED", verification_status="UNVERIFIED",
                                   created_at=stamp)
                    inserted = self._db.execute(
                        "INSERT INTO records VALUES (?, 'KNOWLEDGE',NULL,?,?) ON CONFLICT(id) DO NOTHING",
                        (ident, row["source"], json.dumps(payload, ensure_ascii=False)),
                    )
                    if inserted.rowcount == 1:
                        inserted_ids.append(ident)
                        scope = json.dumps(row["scope"], separators=(",", ":")) if "scope" in row else ""
                        self._db.executemany("INSERT INTO external_knowledge_index VALUES (?,?,?,?,?,?,?)", (
                            (ident, row["domain"], scope, row.get("level", ""), subject, row["topic"], stamp)
                            for subject in ("", *row["subjects"])
                        ))
            except sqlite3.Error:
                self._db.execute("ROLLBACK TO external_import")
                raise
            finally:
                self._db.execute("RELEASE external_import")
        # Operator import is not on ordinary cognition. Prepare only newly
        # inserted claims that are already explicitly allowed by this grant.
        index, grant = self._semantic_recall, self._semantic_grant
        if index is not None and grant is not None and inserted_ids:
            try:
                with self._lock:
                    rows = tuple(row for ident in inserted_ids if ident in grant.knowledge_refs
                                 if (row := self._recall_knowledge(ident)) is not None)
                index.prepare(rows)
            except (sqlite3.Error, ValueError, TypeError, RuntimeError, OSError, KeyError):
                pass
        return ids

    def retrieve_external_knowledge(self, domain, scope, topic, subjects):
        """Only L2 callers; no scope, no knowledge. A claim grants no action."""
        if not self._owned_scope(scope) or domain != self.knowledge_domain or domain is None:
            return ()
        with self._lock:
            ids = external.lookup(self._db, domain, scope, topic, subjects)
            return tuple(external.view(ident, payload) for ident in ids
                         if (payload := self._external_record(ident)) is not None
                         and external.applicable(payload, domain, scope))

    def _external_record(self, ident):
        record = self._db.execute("SELECT source,payload FROM records WHERE id=? AND kind='KNOWLEDGE'", (ident,)).fetchone()
        if record is None or record[0] not in external.SOURCES:
            return None
        payload = json.loads(record[1])
        return payload if payload.get("source") == record[0] else None

    def _record_external_check(self, probe, evidence, knowledge_id, origin):
        """Called only inside the independent action verification transaction."""
        if (self.knowledge_domain is None or probe.predicate != "ACTION_INVENTORY_DELTA"
                or "observed_delta" not in evidence):
            return
        scope = ExperienceScope(*probe.scope[:3], *probe.scope[3])
        ids = origin.get("external_knowledge_refs", ())
        if origin.get("external_knowledge_domain") != self.knowledge_domain:
            return
        for ident in ids[:external.MAX_RESULTS]:
            payload = self._external_record(ident)
            if (payload is None or not external.applicable(payload, self.knowledge_domain, scope)
                    or not (prediction := payload.get("prediction"))):
                continue
            if not external.matches_prediction(prediction, probe):
                continue
            delta = evidence["observed_delta"]
            payload["latest_check"] = dict(
                measurement_id=knowledge_id, observed_delta=delta,
                status="SUPPORTED" if delta == prediction["expected_delta"] else "REFUTED",
            )
            self._db.execute("UPDATE records SET payload=? WHERE id=?",
                             (json.dumps(payload, ensure_ascii=False), ident))

    def retrieve_questions(self, observation, *, self_id):
        """Read at most two relevant unresolved hypotheses at QUESTION compile."""
        topic = question_topic(observation)
        if self_id != self._self_id or not self._self_id or topic is None:
            return ()
        rows = []
        with self._lock:
            for record_id, raw in self._db.execute(_question_recall_query(), (topic,)):
                rows.extend(_question_recall_projection(record_id, json.loads(raw), topic, self_id))
                if len(rows) >= RETRIEVED_LIMIT:
                    break
        return tuple(rows)

    def recent_question_thought(self, ref_ids, *, scope, goal_id, context, review=None, plan_id=None):
        """Bounded read of settled Continuity references, not a new retrieval store."""
        if scope is None or scope.self_id != self._self_id:
            return None
        topic = question_topic(context)
        will = context.get("will_evidence")
        review_focus = _question_review_focus(review)
        if context.get("review_evidence") is not None and review_focus is None:
            return None
        focus = (will.get("subject"), will.get("kind"), will.get("outcome")) if isinstance(will, dict) else None
        expected_scope = [scope.session_id, scope.body_epoch, scope.level, scope.native_epoch]
        for key in ref_ids:
            row = self.inspect(key)
            if row is None or row["kind"] != "QUESTION":
                continue
            payload = row["payload"]
            source, observation = payload["source"], payload["observation"]
            if (source.get("request_id") != key or source.get("self_id") != scope.self_id
                    or source.get("skill_id") != "QUESTION"
                    or source.get("thought_scope") != expected_scope
                    or source.get("thought_goal") != goal_id):
                continue
            old_will = observation.get("will_evidence")
            old_focus = ((old_will.get("subject"), old_will.get("kind"), old_will.get("outcome"))
                         if isinstance(old_will, dict) else None)
            if (focus != old_focus or topic != question_topic(observation)
                    or plan_id != source.get("thought_plan")
                    or review_focus != source.get("thought_review")
                    or ((review_focus is None) != ("review_evidence" not in observation))):
                continue
            # The existing typed result is already a semantic summary. Do not
            # build another free-text summary or elevate it to a fact.
            result = payload["result"]
            thought = dict(record_id=key, input_sequence=observation["input_sequence"],
                           epistemic_status="HYPOTHETICAL", question=result["question"][:96])
            if observation.get("historical_context"):
                thought["historical_context"] = observation["historical_context"]
            if proposal := observation.get("proposed_long_goal"):
                thought["proposed_purpose"] = proposal["purpose"][:96]
                if proposal.get("will_mode"):
                    thought["will_mode"] = proposal["will_mode"]
            elif proposal := observation.get("proposed_next_goal"):
                thought["proposed_condition"] = {k: proposal[k] for k in
                    ("operation", "product", "requires", "cell", "block", "desired") if k in proposal}
            # Exactly one measured-or-untested hypothesis, with its status
            # and explicit separation of the actual observation.
            hypotheses = result["hypotheses"]
            tested = next((h for h in hypotheses if h.get("status") in ("SUPPORTED", "REFUTED")
                           and isinstance(h.get("evidence"), dict)), None)
            h = tested or (hypotheses[0] if hypotheses else None)
            if h is not None:
                thought["hypothesis"] = dict(claim=h["claim"][:96], status=h["status"])
                if tested is not None:
                    evidence = tested["evidence"]
                    thought["historical_measurement"] = {
                        k: evidence[k] for k in ("predicate", "operation", "subject", "observed_outcome",
                                                 "observed_delta", "observed_sequence", "reason")
                        if k in evidence
                    }
            return thought
        return None

    def register_question(self, result, *, historical_reason=None, deferred_prediction=None):
        # One attributed open question, committed by the existing Save Point.
        source, ref = result.source, result.source.ref
        stamp = now()
        if deferred_prediction is not None and historical_reason is None:
            raise ValueError("deferred prediction requires historical premise")
        identity = dict(
            session_id=ref.session_id, run_id=ref.run_id, request_id=ref.request_id,
            skill_id="QUESTION", experience_refs=list(source.experience_refs), self_id=ref.self_id,
        )
        observation = dict(opening_sequence=source.opening_sequence, input_sequence=source.input_sequence)
        if historical_reason is not None:
            if historical_reason not in ("LOOK_AGED", "OBSERVATION_UNSAMPLED", "NEED_CHANGED", "ROUTE_CHANGED"):
                raise ValueError("invalid historical QUESTION reason")
            if (result.check is not None or result.action_prediction is not None or result.next_goal is not None
                    or result.block_prediction is not None or result.body_prediction is not None
                    or result.changes or result.material_proposal is not None
                    or any(h.status != "UNTESTED" for h in result.hypotheses)):
                raise ValueError("historical QUESTION cannot propose current effects")
            observation["historical_context"] = historical_reason
            if deferred_prediction is not None:
                if (isinstance(source, ImagineInput)
                        or type(deferred_prediction) is not ActionPrediction
                        or ref.self_id != self._self_id
                        or deferred_prediction.probe.scope[:2] != (ref.self_id, ref.session_id)
                        or deferred_prediction.probe not in dict(source.action_refs).values()
                        or not 0 <= deferred_prediction.hypothesis_index < len(result.hypotheses)):
                    raise ValueError("unbound deferred action prediction")
                observation["deferred_action_prediction"] = deferred_prediction.record_view()

        if isinstance(source, ImagineInput):
            identity.update(
                skill_id="IMAGINE", experience_refs=list(source.experience_refs),
                understanding_revision=source.revision, understanding_ids=list(source.presented_ids),
            )
            observation["idle_landmark"] = source.landmark.view()
        else:
            identity["question_depth"] = source.depth.value
            if source.long_goal_scope is not None:
                identity.update(thought_scope=list(source.long_goal_scope), thought_goal=source.goal_id)
                context = json.loads(source.prompt)
                goal_data = context.get("goal", {})
                if isinstance(goal_data, dict) and isinstance(goal_data.get("will_evidence"), dict):
                    observation["will_evidence"] = goal_data["will_evidence"]
                if review_focus := _question_review_focus(source.review):
                    identity["thought_review"] = review_focus
                if (source.review is None and not source.will_enabled and source.will_plan_ids
                        and "will_evidence" not in observation):
                    identity["thought_plan"] = source.will_plan_ids[0]
                # Link the exact prior record presented by the compiler, not a
                # model-generated ID or an inferred causal relationship.
                recent = context.get("recent_thought")
                if isinstance(recent, dict) and isinstance(recent.get("record_id"), str):
                    prior = self.inspect(recent["record_id"])
                    if (prior is not None and prior["kind"] == "QUESTION"
                            and prior["payload"]["source"].get("self_id") == ref.self_id
                            and prior["payload"]["source"].get("thought_scope") == list(source.long_goal_scope)):
                        identity["prior_question_id"] = recent["record_id"]
            if historical_refs := getattr(source, "prior_verified_measurement_refs", ()):
                # Actual fitted input provenance only; never a writable
                # knowledge reference or a new observation.
                identity["prior_verified_measurement_refs"] = list(historical_refs)
            if external_refs := getattr(source, "external_knowledge_refs", ()):
                if self.knowledge_domain is None:
                    raise ValueError("unbound external knowledge domain")
                identity["external_knowledge_refs"] = list(external_refs)
                identity["external_knowledge_domain"] = self.knowledge_domain
            if source.missing_target is not None:
                observation["missing_target"] = source.missing_target.view()
            if result.next_goal is not None:
                # This is the proposed condition from the bound prompt, not
                # an observed result or permission to perform its recipe.
                observation["proposed_next_goal"] = result.next_goal.view()
            # A historical, rejected or accepted long-term proposal is an
            # attributed thought, not Knowledge, authorization or a completed Goal.
            proposal = result.long_goal
            if proposal is not None:
                options = tuple(dict(source.long_goal_options).values())
                if (type(proposal) is not LongGoalProposal
                        or source.long_goal_scope is None
                        or proposal.will_mode is not None and (
                            proposal.replace_id is None and not source.will_enabled
                            or proposal.replace_id is not None and proposal.replace_id not in source.will_plan_ids)
                        or proposal.will_mode == "COMPLETE" and proposal.replace_id not in source.will_complete_ids
                        or proposal.will_mode is None and (proposal.replace_id in source.will_plan_ids
                            or proposal.replace_id is None and source.will_enabled)
                        or (proposal.replace_id is not None and proposal.replace_id not in source.long_goal_plan_ids)
                        or any(not any((c.kind, c.subject, c.cell) == (o.kind, o.subject, o.cell)
                                       and (c.kind == "inventory" or c.minimum == o.minimum)
                                       for o in options) for c in proposal.conditions)):
                    raise ValueError("unbound long Goal proposal")
                observation["proposed_long_goal"] = proposal.view()
            if source.observed_nearby_kind is not None:
                observation["observed_nearby_kind"] = source.observed_nearby_kind
            if source.observed_environment is not None:
                observation["observed_environment"] = asdict(source.observed_environment)
            if source.observed_block is not None:
                observation["observed_block"] = source.observed_block.view()
            if source.observed_change is not None:
                observation["observed_change"] = asdict(source.observed_change)
            if source.observed_look is not None:
                observation["observed_look"] = source.observed_look.view()
            if source.review is not None:
                observation["review_evidence"] = source.review.view()
        if result.block_prediction is not None and result.check is not None:
            observation["block_prediction"] = dict(
                **asdict(result.block_prediction), anchor=asdict(result.check), self_id=ref.self_id,
            )
        if result.body_prediction is not None and result.check is not None:
            observation["body_prediction"] = dict(
                **asdict(result.body_prediction), anchor=asdict(result.check), self_id=ref.self_id,
            )
        if not isinstance(source, ImagineInput) and (
            prediction := getattr(result, "action_prediction", None)
        ) is not None:
            # The wire contract binds the actual fitted alias; preserve only
            # its canonical typed record, never interpret natural language.
            if (type(prediction) is not ActionPrediction or ref.self_id != self._self_id
                    or prediction.probe.scope[:2] != (ref.self_id, ref.session_id)
                    or prediction.probe not in dict(source.action_refs).values()
                    or not 0 <= prediction.hypothesis_index < len(result.hypotheses)
                    or result.hypotheses[prediction.hypothesis_index].status != "UNTESTED"):
                raise ValueError("invalid question action prediction")
            observation["action_prediction"] = prediction.record_view()
        if not isinstance(source, ImagineInput) and source.knowledge_refs:
            identity["knowledge_refs"] = list(source.knowledge_refs)
            identity["understanding_revision"] = source.revision
            identity["understanding_ids"] = sorted(source.presented_ids)
        if not isinstance(source, ImagineInput) and source.material_offer:
            identity["classification_evidence_ref"] = source.material_offer.record_id
        payload = dict(
            result=dict(
                question=result.question, hypotheses=[asdict(item) for item in result.hypotheses],
            ),
            epistemic_status="HYPOTHETICAL",
            source=identity,
            observation=observation,
            created_at=stamp,
            updated_at=stamp,
        )
        with self._lock:
            self._db.execute(
                "INSERT INTO records VALUES (?, 'QUESTION', ?, 'Execution', ?)",
                (ref.request_id, source.goal_id, json.dumps(payload, ensure_ascii=False)),
            )
            if "action_prediction" in observation or "deferred_action_prediction" in observation:
                self._pending_action_count += 1
                self._pending_action_revision += 1
        trace.emit("memory.write", kind="QUESTION", record_id=ref.request_id,
                   ref=ref, goal_id=source.goal_id, payload=payload, sensitive=True)
        return ref.request_id

    def verify_inspection(self, question_id, anchor, ref, frame, *, issued, body_epoch):
        """Accept once, only a matched later inspection observation of one typed predicate."""
        if (
            frame is None or (frame.self_id, frame.session_id) != (ref.self_id, ref.session_id)
            or self._self_id != ref.self_id or body_epoch != anchor.body_epoch
            or frame.body_change is not None or not frame.native_probe
            or not frame.native_probe.startswith(ref.request_id + ":after:")
            or not isinstance(issued, int) or frame.sequence <= issued
            or not valid_observed_objects(frame.observed_objects, frame.sequence)
        ):
            return None
        objects = frame.observed_objects
        if objects is not None and objects.scope != anchor.level_scope:
            return None  # A different dimension/epoch is not a test of this premise.
        cell = anchor.block.key[:3]
        observed = next((row for row in objects.blocks if row.key[:3] == cell), None) if objects else None
        with self._lock:
            row = self._db.execute(
                "SELECT payload FROM records WHERE id=? AND kind='QUESTION'", (question_id,),
            ).fetchone()
            if row is None:
                return None
            payload = json.loads(row[0])
            origin = payload["source"]
            observation = payload["observation"]
            body_check = observation.get("body_prediction")
            check = observation.get("block_prediction") or body_check
            if (
                not check or check.get("self_id") != ref.self_id
                or origin["session_id"] != ref.session_id or origin["run_id"] == ref.run_id
                or origin["request_id"] != question_id or question_id == ref.request_id
                or observation["input_sequence"] > issued
                or check.get("anchor") != json.loads(json.dumps(asdict(anchor)))
            ):
                return None
            index = check["hypothesis_index"]
            expected = check.get("expected_kind")
            expected_block = check.get("expected_block")
            meter, wanted = check.get("meter"), check.get("expected_value")
            subject = check.get("subject", "self")
            allowed_body = (
                type(wanted) is int and (
                    (subject == "self" and meter in ("BodyHealth", "BodyHunger") and 0 <= wanted <= 20)
                    or (meter == "Inventory" and observed_entity_kind(subject) and 0 <= wanted <= LIMITS["Inventory"])
                )
            )
            hypotheses = payload["result"]["hypotheses"]
            if (
                type(index) is not int or not 0 <= index < len(hypotheses)
                or (body_check is None and (expected not in ("trunk", "chest", anchor.block.kind)
                    or (expected_block is not None and expected_block != anchor.block.block)))
                or (body_check is not None and not allowed_body)
                or hypotheses[index]["status"] != "UNTESTED"
            ):
                return None
            actual = next((s.value for s in frame.percepts if s.type == meter and s.subject == subject), None)
            if body_check is not None:
                # One actual independent post-execution body sample; missing
                # does not prove that the predicted meter was false.
                status = ("UNDETERMINED" if type(actual) is not int else
                          "SUPPORTED" if actual == wanted else "REFUTED")
                fact_present = type(actual) is int
            else:
                status = ("UNDETERMINED" if observed is None else
                          "SUPPORTED" if (observed.block == expected_block if expected_block is not None
                                      else observed.kind == expected) else "REFUTED")
                fact_present = observed is not None
            stamp = now()
            evidence = dict(
                session_id=frame.session_id, run_id=ref.run_id, request_id=ref.request_id,
                observed_sequence=frame.sequence, observed_at=frame.observed_at,
                level=anchor.level_scope[0], native_epoch=anchor.level_scope[1], body_epoch=body_epoch,
                cell=list(cell), expected_kind=expected, observed_block=observed.block if observed else None,
            )
            if expected_block is not None and body_check is None:
                evidence.update(predicate="BLOCK_NAME", expected_block=expected_block)
            if body_check is not None:
                # Anchor cell only describes the inspection context, not the
                # position/effect of a property or a new environmental fact.
                evidence.pop("expected_kind")
                evidence.pop("observed_block")
                if meter == "Inventory":
                    evidence.update(predicate="INVENTORY_COUNT", subject=subject)
                else:
                    evidence["predicate"] = "BODY_METER"
                evidence.update(meter=meter, expected_value=wanted, observed_value=actual)
            hypotheses[index].update(status=status, evidence=evidence)
            payload["updated_at"] = stamp
            knowledge_id = None
            # Keep the paired knowledge and question update atomic without
            # committing the existing Save Point transaction early.
            if not self._db.in_transaction:
                self._db.execute("BEGIN")
            self._db.execute("SAVEPOINT verified_block")
            try:
                if fact_present:
                    predicate = "body-prediction" if body_check is not None else "block-prediction"
                    knowledge_id = f"{question_id}:{predicate}:{index}"
                    fact = dict(question_id=question_id, hypothesis_index=index, verification_status=status,
                                epistemic_status="OBSERVED", evidence=evidence,
                                created_at=stamp, updated_at=stamp)
                    self._db.execute(
                        "INSERT INTO records VALUES (?, 'KNOWLEDGE', ?, 'Execution', ?)",
                        (knowledge_id, subject if meter == "Inventory" else meter if body_check is not None else observed.kind, json.dumps(fact, ensure_ascii=False)),
                    )
                self._db.execute("UPDATE records SET payload=? WHERE id=?",
                                 (json.dumps(payload, ensure_ascii=False), question_id))
            except sqlite3.Error:
                self._db.execute("ROLLBACK TO verified_block")
                raise
            finally:
                self._db.execute("RELEASE verified_block")
        trace.emit("memory.write", kind="QUESTION", record_id=question_id, verification_status=status,
                   knowledge_id=knowledge_id, ref=ref)
        return dict(question_id=question_id, hypothesis_index=index, status=status, knowledge_id=knowledge_id)

    def pending_action_experiments(self, probe: ActionProbe):
        """Seek a bounded set of unresolved tests for one positively offered probe."""
        if type(probe) is not ActionProbe or probe.scope[0] != self._self_id:
            return ()
        plans = []
        with self._lock:
            for record_id, raw in self._db.execute(_PENDING_QUERY, _probe_query_values(probe)):
                payload = json.loads(raw)
                origin, observation = payload["source"], payload["observation"]
                prediction = _stored_action_prediction(observation)
                sequence = observation.get("input_sequence")
                if (prediction is None or not equivalent_action_probe(prediction.probe, probe)
                        or origin.get("self_id") != self._self_id
                        or origin.get("session_id") != probe.scope[1]
                        or origin.get("request_id") != record_id
                        or type(sequence) is not int or sequence < 1):
                    continue
                plans.append(ActionExperiment(record_id, sequence, replace(prediction, probe=probe)))
        return tuple(plans)

    def known_action_probes(self, probes):
        """Find exact conditions with an independently measured older result.

        This is a bounded, indexed lookup for a supplied QUESTION candidate set,
        not a per-observation search. No match means unproven here, not novel or
        false. A match is for priority only: no current outcome, rule, or action
        authority follows from a past observation.
        """
        known = set()
        with self._lock:
            for probe in dict.fromkeys(probes):
                if type(probe) is not ActionProbe or probe.scope[0] != self._self_id:
                    continue
                if self._db.execute(_KNOWN_QUERY, _probe_query_values(probe)).fetchone():
                    known.add(probe)
        return frozenset(known)

    def verify_action_experiment(self, plan: ActionExperiment, ref, witness: ActionWitness | OutcomeWitness | None,
                                 *, reason: str):
        """Consume one selected, same-scope action experiment; never infer a missing delta."""
        if (type(plan) is not ActionExperiment or type(reason) is not str or not reason
                or len(reason) > 256):
            return None
        prediction, probe = plan.prediction, plan.probe
        self_id, session_id, body_epoch, (level, native_epoch) = probe.scope
        if (self_id != self._self_id or (ref.self_id, ref.session_id) != (self_id, session_id)
                or ref.request_id == plan.question_id):
            return None
        outcome_predicate = probe.predicate == "ACTION_OBSERVED_OUTCOME"
        witness_type = OutcomeWitness if outcome_predicate else ActionWitness
        if witness is not None and (
            type(witness) is not witness_type or witness.scope != probe.scope
            or not plan.input_sequence <= witness.issued_sequence
            or not outcome_predicate and witness.before_count != probe.before
        ):
            return None  # Stale or different experimental condition, not refutation.
        if outcome_predicate and witness is not None:
            reasons = ({"DIG": {"OBSERVED_BLOCK_REMOVAL"}, "PLACE": {"OBSERVED_PLACEMENT"},
                        "MOVE": {"DESTINATION_ARRIVED"}}[probe.operation]
                       if witness.observed_success else
                       {"DESTINATION_BLOCKED", "DESTINATION_NO_PROGRESS"} if probe.operation == "MOVE" else set())
            if reason not in reasons:
                return None
        with self._lock:
            row = self._db.execute(
                "SELECT payload FROM records WHERE id=? AND kind='QUESTION' AND source='Execution'",
                (plan.question_id,),
            ).fetchone()
            if row is None:
                return None
            payload = json.loads(row[0])
            origin, observation = payload["source"], payload["observation"]
            index = prediction.hypothesis_index
            recorded = _stored_action_prediction(observation)
            hypotheses = payload["result"]["hypotheses"]
            if (origin["session_id"] != ref.session_id or origin["run_id"] == ref.run_id
                    or origin["request_id"] != plan.question_id
                    or observation["input_sequence"] != plan.input_sequence
                    or recorded is None or recorded.hypothesis_index != index
                    or recorded.expected_delta != prediction.expected_delta
                    or not equivalent_action_probe(recorded.probe, prediction.probe)
                    or not 0 <= index < len(hypotheses) or hypotheses[index]["status"] != "UNTESTED"):
                return None
            stamp = now()
            status = ("UNDETERMINED" if witness is None else
                      "SUPPORTED" if witness.delta == prediction.expected_delta else "REFUTED")
            evidence = dict(
                predicate=probe.predicate, self_id=self_id, session_id=session_id,
                run_id=ref.run_id, request_id=ref.request_id, level=level, native_epoch=native_epoch,
                body_epoch=body_epoch, operation=probe.operation, subject=probe.subject,
                expected_delta=prediction.expected_delta, reason=reason,
                action_probe=prediction.record_view()["probe"],
            )
            if probe.transfer_role is not None:
                evidence["transfer_role"] = probe.transfer_role
            if outcome_predicate:
                evidence.update(expected_outcome="SUCCESS" if prediction.expected_delta else "FAILED")
                if probe.cell is not None:
                    evidence["action_cell"] = probe.cell
            if witness is not None:
                evidence.update(issued_sequence=witness.issued_sequence,
                                observed_sequence=witness.after_sequence, observed_at=stamp)
                if outcome_predicate:
                    evidence["observed_outcome"] = "SUCCESS" if witness.delta else "FAILED"
                else:
                    evidence.update(before_sequence=witness.before_sequence,
                                    before_count=witness.before_count, after_count=witness.after_count,
                                    observed_delta=witness.delta)
            hypotheses[index].update(status=status, evidence=evidence)
            payload["updated_at"] = stamp
            knowledge_id = None
            # Exactly one immutable measurement fact paired atomically with
            # this QUESTION; do not promote absent/ambiguous evidence.
            if not self._db.in_transaction:
                self._db.execute("BEGIN")
            self._db.execute("SAVEPOINT verified_action")
            try:
                if witness is not None:
                    knowledge_id = f"{plan.question_id}:action-prediction:{index}"
                    fact = dict(question_id=plan.question_id, hypothesis_index=index, verification_status=status,
                                epistemic_status="OBSERVED", evidence=evidence,
                                created_at=stamp, updated_at=stamp)
                    self._db.execute(
                        "INSERT INTO records VALUES (?, 'KNOWLEDGE', ?, 'Execution', ?)",
                        (knowledge_id, probe.subject, json.dumps(fact, ensure_ascii=False)),
                    )
                    self._record_external_check(probe, evidence, knowledge_id, origin)
                self._db.execute("UPDATE records SET payload=? WHERE id=?",
                                 (json.dumps(payload, ensure_ascii=False), plan.question_id))
            except sqlite3.Error:
                self._db.execute("ROLLBACK TO verified_action")
                raise
            finally:
                self._db.execute("RELEASE verified_action")
            self._pending_action_count = max(0, self._pending_action_count - 1)
            self._pending_action_revision += 1
        trace.emit("memory.write", kind="QUESTION", record_id=plan.question_id, verification_status=status,
                   knowledge_id=knowledge_id, ref=ref)
        return dict(question_id=plan.question_id, hypothesis_index=index, status=status, knowledge_id=knowledge_id)

    @staticmethod
    def _action_verification_view(record_id, fact):
        evidence = fact["evidence"]
        return dict(
            record_id=record_id, verification_status=fact["verification_status"], epistemic_status="REMEMBERED",
            evidence_scope="SINGLE_OBSERVED_ACTION",
            **({"transfer_role": evidence["transfer_role"]} if "transfer_role" in evidence else {}),
            **{key: evidence[key] for key in ("predicate", "operation", "subject", "before_count",
                "after_count", "expected_delta", "observed_delta", "observed_sequence", "observed_at",
                "expected_outcome", "observed_outcome", "action_cell") if key in evidence
                and (key != "expected_delta" or evidence["predicate"] == "ACTION_INVENTORY_DELTA")},
        )

    @staticmethod
    def _analogy_view(record_id, fact, current):
        if not isinstance(fact, dict) or not isinstance(evidence := fact.get("evidence"), dict):
            return None
        try:
            historical = action_prediction_from_record({
                "hypothesis_index": fact["hypothesis_index"],
                "expected_delta": evidence["expected_delta"], "probe": evidence["action_probe"],
            }).probe
        except (KeyError, TypeError, ValueError):
            return None
        if (fact.get("epistemic_status") != "OBSERVED"
                or fact.get("verification_status") not in {"SUPPORTED", "REFUTED"}
                or evidence.get("predicate") != "ACTION_OBSERVED_OUTCOME"
                or historical.predicate != current.predicate
                or historical.cell == current.cell
                or (historical.scope, historical.operation, historical.subject, historical.before,
                    historical.basis, historical.heading) != (
                    current.scope, current.operation, current.subject, current.before,
                    current.basis, current.heading)
                or not isinstance(evidence.get("action_cell"), list)
                or tuple(evidence["action_cell"]) != historical.cell
                or (evidence.get("self_id"), evidence.get("session_id"), evidence.get("body_epoch"),
                    (evidence.get("level"), evidence.get("native_epoch"))) != historical.scope
                or (evidence.get("operation"), evidence.get("subject")) != (
                    historical.operation, historical.subject)
                or type(evidence.get("issued_sequence")) is not int
                or type(evidence.get("observed_sequence")) is not int
                or not 0 <= evidence["issued_sequence"] < evidence["observed_sequence"]
                or evidence.get("observed_outcome") not in {"SUCCESS", "FAILED"}):
            return None
        expected = "SUCCESS" if evidence["expected_delta"] else "FAILED"
        if (evidence.get("expected_outcome") != expected
                or fact["verification_status"] != ("SUPPORTED" if evidence["observed_outcome"] == expected else "REFUTED")
                or evidence.get("reason") not in (
                    {"DIG": {"OBSERVED_BLOCK_REMOVAL"}, "PLACE": {"OBSERVED_PLACEMENT"},
                     "MOVE": {"DESTINATION_ARRIVED"}}[historical.operation]
                    if evidence["observed_outcome"] == "SUCCESS" else
                    {"DESTINATION_BLOCKED", "DESTINATION_NO_PROGRESS"} if historical.operation == "MOVE" else set()
                )):
            return None
        return dict(Memory._action_verification_view(record_id, fact),
                    evidence_scope="HISTORICAL_ANALOGY_CURRENT_OUTCOME_UNVERIFIED",
                    related_cell=list(current.cell),
                    matched_condition="OPERATION_SUBJECT_AND_SCOPE" if current.operation != "MOVE"
                    else "ROUTE_BASIS_DIRECTION_AND_SCOPE")

    def action_analogy_candidates(self, scope, probes):
        """Find at most two typed, relevant, same-body historical outcomes.

        Current qualifications come from Capability, not Memory. A historical
        material effect is not passage; a route outcome is not transferred
        without matching the measured route basis and direction.
        """
        if not self._owned_scope(scope):
            return ()
        scoped = (scope.self_id, scope.session_id, scope.body_epoch, (scope.level, scope.native_epoch))
        current = tuple(dict.fromkeys(p for p in probes if type(p) is ActionProbe
                                      and p.predicate == "ACTION_OBSERVED_OUTCOME"
                                      and p.scope == scoped))[:16]
        found = {}
        with self._lock:
            for probe in current:
                # Read a small newest window, not an unbounded scan of a
                # common condition that repeatedly occurred at one address.
                for row in self._db.execute(_ANALOGY_QUERY, _analogy_query_values(probe)):
                    if (view := self._analogy_view(row[0], json.loads(row[1]), probe)) is not None:
                        found.setdefault(row[0], (view, probe))
                        break
                if len(found) == RETRIEVED_LIMIT:
                    break
        return tuple(found.values())

    def _verified_inspection(self, ident, fact):
        """Resolve one measured inspection against the original typed QUESTION."""
        try:
            evidence = fact["evidence"]
            index = fact["hypothesis_index"]
            question_id = fact["question_id"]
            row = self._db.execute(
                "SELECT payload FROM records WHERE id=? AND kind='QUESTION' AND source='Execution'",
                (question_id,)).fetchone()
            if row is None or type(index) is not int or not 0 <= index < 3:
                return None
            question = json.loads(row[0])
            observation = question["observation"]
            body = observation.get("body_prediction")
            check = body or observation["block_prediction"]
            anchor = check["anchor"]
            hypothesis = question["result"]["hypotheses"][index]
            source = question["source"]
            cell = evidence["cell"]
            if (ident != f"{question_id}:{'body' if body else 'block'}-prediction:{index}"
                    or source["self_id"] != self._self_id or check["self_id"] != self._self_id
                    or source["request_id"] != question_id or source["session_id"] != evidence["session_id"]
                    or anchor["body_epoch"] != evidence["body_epoch"]
                    or anchor["level_scope"] != [evidence["level"], evidence["native_epoch"]]
                    or cell != [anchor["block"][axis] for axis in "xyz"]
                    or check["hypothesis_index"] != index
                    or hypothesis["evidence"] != evidence or hypothesis["status"] != fact["verification_status"]
                    or fact["epistemic_status"] != "OBSERVED"
                    or fact["verification_status"] not in {"SUPPORTED","REFUTED"}
                    or not observation["input_sequence"] < evidence["observed_sequence"]):
                return None
            if body:
                meter, subject = check["meter"], check.get("subject","self")
                expected, actual = check["expected_value"], evidence["observed_value"]
                limit = LIMITS["Inventory"] if meter == "Inventory" else 20
                if (not (meter == "Inventory" and observed_entity_kind(subject)
                         or meter in {"BodyHealth","BodyHunger"} and subject == "self")
                        or meter != evidence["meter"] or subject != evidence.get("subject","self")
                        or expected != evidence["expected_value"]
                        or evidence["predicate"] != ("INVENTORY_COUNT" if meter == "Inventory" else "BODY_METER")
                        or type(actual) is not int or type(expected) is not int
                        or not 0 <= actual <= limit or not 0 <= expected <= limit):
                    return None
            else:
                expected_block = check.get("expected_block")
                if not observed_block_name(evidence["observed_block"]):
                    return None
                observed = ObservedBlock(*cell,evidence["observed_block"])
                expected = expected_block if expected_block is not None else check["expected_kind"]
                actual = observed.block if expected_block is not None else observed.kind
                if (expected_block != evidence.get("expected_block")
                        or check["expected_kind"] != evidence["expected_kind"]):
                    return None
            if fact["verification_status"] != ("SUPPORTED" if actual == expected else "REFUTED"):
                return None
            return self._verification_view(ident, fact)
        except (KeyError, IndexError, TypeError, ValueError):
            return None

    def related_verified_inspections(self, scope, observation):
        """Typed-question history; never treat the inspection cell as a current fact."""
        topic = question_topic(observation)
        if not self._owned_scope(scope) or topic is None:
            return ()
        results = []
        with self._lock:
            for key, raw in self._db.execute(_RELATED_INSPECTION_QUERY,(topic,self._self_id)):
                question = json.loads(raw)
                obs = question["observation"]
                if question_topic(obs) != topic:
                    continue
                kind = "body" if "body_prediction" in obs else "block" if "block_prediction" in obs else None
                if kind is None:
                    continue
                for index,hypothesis in enumerate(question["result"]["hypotheses"]):
                    if hypothesis.get("status") not in {"SUPPORTED","REFUTED"}:
                        continue
                    ident = f"{key}:{kind}-prediction:{index}"
                    row = self._db.execute(
                        "SELECT payload FROM records WHERE id=? AND kind='KNOWLEDGE' AND source='Execution'",
                        (ident,)).fetchone()
                    if row is None:
                        continue
                    fact = json.loads(row[0])
                    if not isinstance(fact, dict) or not isinstance(evidence := fact.get("evidence"), dict) \
                            or evidence.get("level") != scope.level:
                        continue
                    if (view := self._verified_inspection(ident,fact)) is not None:
                        results.append(dict(view, evidence_scope="HISTORICAL_INSPECTION_CURRENT_UNVERIFIED",
                                            scope_relationship="PAST_READING_CURRENT_CONDITIONS_UNVERIFIED"))
                        if len(results) >= RETRIEVED_LIMIT:
                            return tuple(results)
        return tuple(results)

    def related_verified_actions(self, scope, probes):
        """Bounded historical measurements for qualified related actions, read-only."""
        if not self._owned_scope(scope):
            return ()
        current_scope = (scope.self_id, scope.session_id, scope.body_epoch, (scope.level, scope.native_epoch))
        current = tuple(dict.fromkeys(probe for probe in probes if type(probe) is ActionProbe
                                      and probe.scope == current_scope))[:16]
        with self._lock:
            for probe in current:
                matched = []
                for ident, raw in self._db.execute(_RELATED_VERIFICATION_QUERY, (
                        scope.self_id, scope.level, probe.predicate, probe.operation, probe.subject)):
                    fact = json.loads(raw)
                    evidence = fact["evidence"]
                    try:
                        historical = action_prediction_from_record(dict(
                            hypothesis_index=fact["hypothesis_index"], expected_delta=evidence["expected_delta"],
                            probe=evidence["action_probe"],
                        )).probe
                        old = self._db.execute(
                            "SELECT payload FROM records WHERE id=? AND kind='QUESTION' AND source='Execution'",
                            (fact["question_id"],)).fetchone()
                        if old is None:
                            continue
                        question = json.loads(old[0])
                        prediction = _stored_action_prediction(question["observation"])
                        h = question["result"]["hypotheses"][fact["hypothesis_index"]]
                        if (ident != f"{fact['question_id']}:action-prediction:{fact['hypothesis_index']}"
                                or prediction is None or prediction.hypothesis_index != fact["hypothesis_index"]
                                or prediction.expected_delta != evidence["expected_delta"]
                                or not equivalent_action_probe(prediction.probe, historical)
                                or h["status"] != fact["verification_status"] or h["evidence"] != evidence
                                or question["source"]["self_id"] != scope.self_id
                                or question["source"]["session_id"] != historical.scope[1]
                                or question["source"]["request_id"] != fact["question_id"]
                                or historical.scope != (evidence["self_id"], evidence["session_id"],
                                      evidence["body_epoch"], (evidence["level"], evidence["native_epoch"]))
                                or historical.transfer_role != probe.transfer_role
                                or (historical.predicate, historical.operation, historical.subject) != (
                                    probe.predicate, probe.operation, probe.subject)
                                or (historical.basis, historical.heading) != (probe.basis, probe.heading)):
                            continue
                    except (IndexError, KeyError, TypeError, ValueError):
                        continue
                    row = dict(self._action_verification_view(ident, fact),
                               evidence_scope="HISTORICAL_RELATED_ACTION_CURRENT_UNVERIFIED",
                               scope_relationship=("SAME_BODY_PAST_CONDITIONS_UNVERIFIED"
                                                   if historical.scope == current_scope else
                                                   "PAST_BODY_OR_SESSION_CURRENT_UNVERIFIED"))
                    matched.append(row)
                if matched:
                    first = matched[0]
                    # Prefer contrary measurements to repeating the same
                    # hypothesis status; neither proves identical conditions.
                    other = next((row for row in matched[1:]
                                  if row["verification_status"] != first["verification_status"]), None)
                    return (first, other) if other is not None else tuple(matched[:RETRIEVED_LIMIT])
        return ()

    def related_understanding(self, entries, probes):
        """Bounded, read-only L2 context from durable notes' real provenance.

        An old scope can guide a question, not identify the current World.
        New body/World evidence and outcome qualification remain independent.
        """
        current = tuple(dict.fromkeys(p for p in probes if type(p) is ActionProbe
                                      and p.scope[0] == self._self_id))[:16]
        if not self._self_id or not current:
            return ()
        def relevant(operation, subject, level, basis=None, heading=None):
            return any((p.operation, p.subject, p.scope[3][0]) == (operation, subject, level)
                       and (operation != "MOVE" or p.basis == basis and p.heading == heading)
                       for p in current)
        def matches(record_id):
            item = self._db.execute("SELECT kind,source,payload FROM records WHERE id=?",
                                    (record_id,)).fetchone()
            if item is None:
                return False
            kind, source, raw = item
            fact = json.loads(raw)
            if not isinstance(fact, dict):
                return False
            if kind == "KNOWLEDGE" and source == "Execution":
                evidence = fact.get("evidence")
                if not isinstance(evidence, dict):
                    return False
                try:
                    p = action_prediction_from_record(dict(hypothesis_index=fact["hypothesis_index"],
                        expected_delta=evidence["expected_delta"],probe=evidence["action_probe"])).probe
                except (TypeError, KeyError, ValueError):
                    return False
                return (p.scope[0] == self._self_id and evidence.get("self_id") == self._self_id
                        and fact.get("epistemic_status") == "OBSERVED"
                        and fact.get("verification_status") in {"SUPPORTED", "REFUTED"}
                        and relevant(p.operation,p.subject,p.scope[3][0],p.basis,p.heading))
            if kind == "EXPERIENCE" and source == "Continuity":
                index = self._db.execute(
                    "SELECT id,scope,topic,at,skill,outcome,reason,session_id,event_id"
                    " FROM experience_index WHERE id=?", (record_id,)).fetchone()
                projection = self._dream_projection(index,current[0].scope[1])
                if projection is not None:
                    facts = dict(projection.facts)
                    measurement = facts.get("local_action_verification", facts.get("local_action_observation"))
                    # DREAM's projection intentionally strips the exact route
                    # basis. Never substitute a generic movement label for it.
                    if projection.operation != "MOVE" and isinstance(measurement, dict):
                        return relevant(projection.operation,measurement.get("subject"),projection.observed_level)
            return False
        rows = []
        with self._lock:
            for entry in reversed(entries[-16:]):
                if entry["lenses"] != ["WORLD"] or entry["epistemic_status"] == "OBSERVED":
                    continue
                refs = []
                for source in entry["refs"][:2]:
                    if source.get("knowledge_id") is not None:
                        refs.append(source["knowledge_id"])
                    refs.extend(source.get("evidence_ids", source.get("experience_ids", ())))
                if not any(matches(ref) for ref in tuple(dict.fromkeys(refs))[:8]):
                    continue
                rows.append(dict(id=entry["id"],text=entry["text"], epistemic_status=entry["epistemic_status"],
                                 scope_relationship="HISTORICAL_CURRENT_CONDITIONS_UNVERIFIED"))
                if len(rows) == RETRIEVED_LIMIT:
                    break
        return tuple(rows)

    def action_analogy_knowledge(self, record_id, scope, source_probe, current_probes):
        """Resolve the offered analogy, not an arbitrary new source/condition."""
        if (not self._owned_scope(scope) or type(source_probe) is not ActionProbe
                or source_probe.predicate != "ACTION_OBSERVED_OUTCOME"
                or source_probe.scope != (scope.self_id, scope.session_id, scope.body_epoch,
                                           (scope.level, scope.native_epoch))
                or not any(equivalent_action_probe(source_probe, current) for current in current_probes)):
            return None
        with self._lock:
            row = self._db.execute("SELECT payload FROM records WHERE id=? AND kind='KNOWLEDGE' AND source='Execution'",
                                   (record_id,)).fetchone()
            return self._analogy_view(record_id, json.loads(row[0]), source_probe) if row else None

    @staticmethod
    def _action_subjects(subjects):
        # A typed set of relevant operation/item pairs, not raw SQL or model text.
        if not isinstance(subjects, (tuple, list, set, frozenset)):
            return ()
        pairs = []
        for pair in subjects:
            if (type(pair) is tuple and len(pair) == 2 and type(pair[0]) is str and pair[0] in ACTION_OPERATIONS and pair[0] not in {"MOVE", "DIG"}
                    and observed_entity_kind(pair[1]) and pair not in pairs):
                pairs.append(pair)
        return tuple(pairs)

    @staticmethod
    def _action_verification_query():
        return (
            "SELECT id,payload FROM records WHERE kind='KNOWLEDGE' AND source='Execution'"
            " AND json_extract(payload,'$.evidence.predicate')='ACTION_INVENTORY_DELTA'"
            " AND json_extract(payload,'$.evidence.self_id')=?"
            " AND json_extract(payload,'$.evidence.session_id')=?"
            " AND json_extract(payload,'$.evidence.body_epoch')=?"
            " AND json_extract(payload,'$.evidence.level')=?"
            " AND json_extract(payload,'$.evidence.native_epoch')=?"
            " AND json_extract(payload,'$.evidence.operation')=?"
            " AND json_extract(payload,'$.evidence.subject')=?"
            " ORDER BY json_extract(payload,'$.evidence.observed_sequence') DESC,id DESC LIMIT 1"
        )

    def action_verification_candidates(self, scope, subjects, *, cells=()):
        """At most two newest same-scope relevant measured action effects."""
        if not self._owned_scope(scope):
            return ()
        results = []
        with self._lock:
            for operation, subject in self._action_subjects(subjects):
                row = self._db.execute(self._action_verification_query(), (
                    scope.self_id, scope.session_id, scope.body_epoch, scope.level, scope.native_epoch,
                    operation, subject,
                )).fetchone()
                if row is not None:
                    results.append(self._action_verification_view(row[0], json.loads(row[1])))
            for cell in self._action_cells(cells):
                row = self._db.execute(
                    "SELECT id,payload FROM records WHERE kind='KNOWLEDGE' AND source='Execution'"
                    " AND json_extract(payload,'$.evidence.predicate')='ACTION_OBSERVED_OUTCOME'"
                    " AND json_extract(payload,'$.evidence.self_id')=?"
                    " AND json_extract(payload,'$.evidence.session_id')=?"
                    " AND json_extract(payload,'$.evidence.body_epoch')=?"
                    " AND json_extract(payload,'$.evidence.level')=?"
                    " AND json_extract(payload,'$.evidence.native_epoch')=?"
                    " AND json_extract(payload,'$.evidence.action_cell[0]')=?"
                    " AND json_extract(payload,'$.evidence.action_cell[1]')=?"
                    " AND json_extract(payload,'$.evidence.action_cell[2]')=?"
                    " ORDER BY json_extract(payload,'$.evidence.observed_sequence') DESC,id DESC LIMIT 1",
                    (scope.self_id, scope.session_id, scope.body_epoch, scope.level, scope.native_epoch,
                     *cell)).fetchone()
                if row is not None:
                    results.append(self._action_verification_view(row[0], json.loads(row[1])))
        return tuple(sorted(results, key=lambda row: (row["observed_sequence"], row["record_id"]),
                            reverse=True)[:RETRIEVED_LIMIT])

    @staticmethod
    def _action_cells(cells):
        if type(cells) not in (tuple, list):
            return ()
        return tuple(dict.fromkeys(c for c in cells if type(c) is tuple and len(c) == 3
                                   and all(type(v) is int for v in c)))[:16]

    def action_verification_knowledge(self, record_id, scope, subjects, *, cells=()):
        """Resolve only the exact presented ID of a relevant measured effect."""
        if not self._owned_scope(scope) or not isinstance(record_id, str):
            return None
        with self._lock:
            row = self._db.execute(
                "SELECT payload FROM records WHERE id=? AND kind='KNOWLEDGE' AND source='Execution'",
                (record_id,),
            ).fetchone()
        if row is None:
            return None
        fact = json.loads(row[0])
        evidence = fact.get("evidence")
        if (not isinstance(evidence, dict) or evidence.get("predicate") not in {"ACTION_INVENTORY_DELTA", "ACTION_OBSERVED_OUTCOME"}
                or (evidence.get("self_id"), evidence.get("session_id"), evidence.get("body_epoch"),
                    evidence.get("level"), evidence.get("native_epoch")) != (
                    scope.self_id, scope.session_id, scope.body_epoch, scope.level, scope.native_epoch)
                or (tuple(evidence.get("action_cell", ())) not in self._action_cells(cells)
                    if evidence.get("predicate") == "ACTION_OBSERVED_OUTCOME" else
                    (evidence.get("operation"), evidence.get("subject")) not in self._action_subjects(subjects))):
            return None
        return self._action_verification_view(record_id, fact)

    @staticmethod
    def _verification_query():
        return (
            "SELECT id,payload FROM records WHERE kind='KNOWLEDGE' AND source='Execution'"
            " AND json_extract(payload,'$.evidence.session_id')=?"
            " AND json_extract(payload,'$.evidence.body_epoch')=?"
            " AND json_extract(payload,'$.evidence.level')=?"
            " AND json_extract(payload,'$.evidence.native_epoch')=?"
            " AND json_extract(payload,'$.evidence.cell[0]')=?"
            " AND json_extract(payload,'$.evidence.cell[1]')=?"
            " AND json_extract(payload,'$.evidence.cell[2]')=?"
            " ORDER BY json_extract(payload,'$.evidence.observed_sequence') DESC,id DESC LIMIT 1"
        )

    def verification_candidates(self, scope, objects):
        """Newest verified evidence for each currently observed cell, bounded by projection."""
        if not self._owned_scope(scope) or objects is None or objects.scope != (scope.level, scope.native_epoch):
            return ()
        results = []
        with self._lock:
            for block in objects.blocks:
                row = self._db.execute(
                    self._verification_query(), (scope.session_id, scope.body_epoch, scope.level,
                                                 scope.native_epoch, *block.key[:3]),
                ).fetchone()
                if row is not None:
                    results.append(self._verification_view(row[0], json.loads(row[1])))
        return tuple(sorted(results, key=lambda row: (row["observed_sequence"], row["record_id"]), reverse=True))

    @staticmethod
    def _verification_view(record_id, fact):
        evidence = fact["evidence"]
        result = dict(record_id=record_id, verification_status=fact["verification_status"],
                      cell=evidence["cell"], observed_sequence=evidence["observed_sequence"],
                      observed_at=evidence["observed_at"], epistemic_status="REMEMBERED")
        if evidence.get("predicate") in ("BODY_METER", "INVENTORY_COUNT"):
            result.update({key: evidence[key] for key in ("predicate", "meter", "expected_value", "observed_value")})
            if evidence["predicate"] == "INVENTORY_COUNT":
                result["subject"] = evidence["subject"]
            result["cell_relationship"] = "INSPECTION_CONTEXT_ONLY"
        else:
            result.update(expected_kind=evidence["expected_kind"], observed_block=evidence["observed_block"])
            if evidence.get("predicate") == "BLOCK_NAME":
                result.update(predicate="BLOCK_NAME", expected_block=evidence["expected_block"])
        return result

    def verification_knowledge(self, record_id, scope, objects):
        """Recall a specific recent fact only for the same scoped observed cell."""
        if not self._owned_scope(scope) or objects is None or objects.scope != (scope.level, scope.native_epoch):
            return None
        row = self.inspect(record_id)
        if row is None or row["kind"] != "KNOWLEDGE":
            return None
        fact = row["payload"]
        evidence = fact.get("evidence")
        # Other KNOWLEDGE records (e.g. classification corroboration) may
        # share the store but are not inspection verification predicates.
        if not isinstance(evidence, dict) or "cell" not in evidence:
            return None
        if (
            (evidence["session_id"], evidence["body_epoch"], evidence["level"], evidence["native_epoch"])
            != (scope.session_id, scope.body_epoch, scope.level, scope.native_epoch)
            or not any(tuple(evidence["cell"]) == block.key[:3] for block in objects.blocks)
        ):
            return None
        return self._verification_view(record_id, fact)

    def material_evidence(self, record_id, scope, subject=None):
        """Resolve an exact accepted correlated classification witness.

        The historical method name is retained for compatibility; a witness
        now specifies its closed category and underlying physical condition.
        """
        if not self._owned_scope(scope) or not isinstance(record_id, str):
            return None
        row = self.inspect(record_id)
        if row is None or row["kind"] != "EXPERIENCE":
            return None
        event = row["payload"]
        detail = event["payload"]
        old_proof = detail.get("material_evidence")
        if (detail.get("operation") in {"CRAFT", "TABLE_CRAFT"} and isinstance(old_proof, dict)
                and event.get("source") == "Execution" and event.get("event_type") == "RUN_ENDED"
                and event.get("session_id") == scope.session_id
                and record_id == f'{event["session_id"]}:{event["event_id"]}'
                and old_proof.get("scope") == scope.key
                and detail.get("skill_id") == detail.get("operation")
                and detail.get("outcome") == "SUCCESS"
                and detail.get("reason") == {"CRAFT": "OBSERVED_CRAFT", "TABLE_CRAFT": "OBSERVED_TABLE_CRAFT"}[detail["operation"]]):
            op = detail["operation"]
            effect = measured_effect(op, detail.get("target"), detail.get("native_evidence"))
            marker = (old_proof.get("operation") == op and old_proof.get("target") == detail.get("target"))
            legacy = (op == "CRAFT" and effect is not None and len(effect["ingredients"]) == 1
                      and old_proof.get("product") == detail.get("target")
                      and old_proof.get("subject") == effect["ingredients"][0][0])
            if effect is not None and (marker or legacy):
                return next((MaterialEvidence(record_id, name, effect["product"], "Material", op)
                             for name, _ in effect["ingredients"] if subject in (None, name)), None)
            return None
        requested_subject = subject
        proof = detail.get("classification_evidence") or (
            dict(old_proof, category="Material", operation="CRAFT") if isinstance(old_proof, dict) else None
        )
        native = detail.get("native_evidence")
        if (event["source"] != "Execution" or event["event_type"] != "RUN_ENDED"
                or record_id != f'{event["session_id"]}:{event["event_id"]}'
                or event["session_id"] != scope.session_id or not isinstance(proof, dict)
                or not isinstance(native, dict) or proof.get("scope") != scope.key
                or detail["target"] != proof.get("product") or detail.get("outcome") != "SUCCESS"):
            return None
        product, subject = proof.get("product"), proof.get("subject")
        op, category = proof.get("operation"), proof.get("category")
        if (not isinstance(product, str) or not isinstance(subject, str)
                or detail.get("operation") != op or detail["skill_id"] != op
                or requested_subject not in (None, subject)):
            return None
        before, ack, after = (native.get(key) for key in ("before", "ack", "after"))
        if (not all(type(seq) is int for seq in (before, ack, after)) or not before < ack < after):
            return None
        if op == "SOW":
            witness = native.get("sow_classification")
            if not isinstance(witness, dict):
                return None
            crop = witness.get("crop")
            if (not isinstance(crop, str) or crop not in CROPS or proof.get("crop") != crop
                    or category != "Material" or CROPS[crop]["seed"] != subject
                    or detail["reason"] != "OBSERVED_SOW"
                    or (witness.get("level"), witness.get("epoch")) != (scope.level, scope.native_epoch)):
                return None
            try:
                cell = tuple(witness["cell"])
                before_count, after_count = witness["before"], witness["after"]
                if (not isinstance(before_count, list) or not isinstance(after_count, list)
                        or len(before_count) != 2 or len(after_count) != 2):
                    return None
                opened = AgroView(scope.level, scope.native_epoch, *before_count, cell, None, crop=crop)
                readback = AgroProof(witness["witness"], witness["effect"], cell, crop)
                settled = AgroView(scope.level, scope.native_epoch, *after_count, None, None, readback, crop)
                if not corroborates_agro(op, product, opened, settled, f'{detail["request_id"]}:before'):
                    return None
            except (KeyError, TypeError, ValueError):
                return None
            return MaterialEvidence(record_id, subject, product, category, op, crop=crop)
        quantities = native.get("craft_quantities" if op == "CRAFT" else "classification_quantities")
        if (not isinstance(quantities, list) or len(quantities) != 2
                or not all(isinstance(row, list) and len(row) == 2 and
                           all(type(value) is int and value >= 0 for value in row) for row in quantities)
                or not all(type(seq) is int for seq in (before, ack, after))
                or not before < ack < after):
            return None
        prior, later = map(tuple, quantities)
        if op == "PLACE":
            valid = (category == "Material" and detail["reason"] == "OBSERVED_PLACEMENT"
                     and placement_product(product) == subject
                     and corroborates_creation(op, prior, later, product))
        elif op == "EAT":
            valid = (category == "Food" and detail["reason"] == "OBSERVED_CONSUMPTION"
                     and subject == product and observed_entity_kind(subject)
                     and 0 <= prior[0] < later[0] <= 20 and prior[1] > 0
                     and later[1] == prior[1] - 1)
        else:
            return None
        return MaterialEvidence(record_id, subject, product, category, op) if valid else None

    @staticmethod
    def _classification_fingerprint(row):
        return sha256(json.dumps(list(row), ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()

    @staticmethod
    def _support_id(evidence):
        return (f"{evidence.record_id}:classification-support:{evidence.category}"
                + (f":{evidence.subject}" if evidence.operation in {"CRAFT", "TABLE_CRAFT"} else ""))

    def classification_offer(self, record_id, scope):
        evidence = self.material_evidence(record_id, scope)
        if evidence is None:
            return None
        subjects = (evidence.subject,)
        if evidence.operation in {"CRAFT", "TABLE_CRAFT"}:
            row = self.inspect(record_id)["payload"]["payload"]
            effect = measured_effect(evidence.operation, row["target"], row["native_evidence"])
            subjects = tuple(name for name, _ in effect["ingredients"])
        for subject in subjects:
            evidence = self.material_evidence(record_id, scope, subject)
            with self._lock:
                row = self._db.execute(
                    "SELECT id,source,payload FROM records WHERE kind='CLASSIFICATION' AND target_type=?",
                    (evidence.subject,),
                ).fetchone()
                if row is None:
                    return evidence
                old = json.loads(row[2])
                if (old.get("source_ref") == record_id or self._db.execute(
                    "SELECT 1 FROM records WHERE id=? OR (id=? AND target_type=?)",
                    (self._support_id(evidence), f"{record_id}:classification-support:{evidence.category}", subject),
                ).fetchone()):
                    continue
                return replace(evidence, prior_id=row[0], prior_fingerprint=self._classification_fingerprint(row),
                               prior_category=old["category"])
        return None

    def accept_material_classification(self, offered, proposed, scope, *, mode="ADD"):
        """Apply one explicit, positively witnessed classification; no authority escalation.

        Existing competing types and explicit Unknown are not absence. The
        latter may be corrected only when expressly requested against the
        presented row revision; the old exact value/source is retained.
        """
        if not isinstance(offered, MaterialEvidence) or proposed != offered:
            return "REJECTED"
        bare = replace(offered, prior_id=None, prior_category=None, prior_fingerprint=None)
        if self.material_evidence(offered.record_id, scope, offered.subject) != bare or mode not in ("ADD", "CORRECT_UNKNOWN"):
            return "REJECTED"
        conditions = {"operation": offered.operation, "product": offered.product}
        if offered.operation == "EAT":
            conditions["observed_effect"] = "hunger_increase_and_inventory_decrease"
        elif offered.operation == "SOW":
            conditions.pop("product")
            conditions.update(crop=offered.crop, target=offered.product, observed_effect="seed_count_decrease_on_sow")
        new = dict(category=offered.category, source_ref=offered.record_id, conditions=conditions,
                   epistemic_status="INFERRED", updated_at=now())
        with self._lock:
            old = self._db.execute("SELECT id,source,payload FROM records "
                                   "WHERE kind='CLASSIFICATION' AND target_type=?", (offered.subject,)).fetchone()
            if old is None:
                if mode != "ADD" or offered.prior_id is not None:
                    return "REJECTED"
                self._db.execute("INSERT INTO records VALUES (?,'CLASSIFICATION',?,'Execution',?)",
                                 (str(uuid4()), offered.subject, json.dumps(new, ensure_ascii=False)))
                return "APPLIED"
            prior = json.loads(old[2])
            # Idempotence even for a repeat of a prior completed proposal.
            if prior.get("source_ref") == offered.record_id and prior["category"] == offered.category:
                return "UNCHANGED"
            if offered.prior_id is not None and (
                old[0] != offered.prior_id or self._classification_fingerprint(old) != offered.prior_fingerprint
            ):
                return "REJECTED"
            if mode == "CORRECT_UNKNOWN":
                if (offered.prior_category != "Unknown" or offered.prior_id is None
                        or prior["category"] != "Unknown" or old[1] == "INNATE"):
                    return "HELD_CONFLICT"
                # Preserve the entire old classification as accepted history.
                # No historical experience or unrelated classification is modified.
                new["previous_classification"] = dict(id=old[0], source=old[1], payload=prior)
                self._db.execute("UPDATE records SET source='Execution',payload=? WHERE id=?",
                                 (json.dumps(new, ensure_ascii=False), old[0]))
                return "CORRECTED"
            if prior["category"] != offered.category:
                return "HELD_CONFLICT"
            # Corroboration does not overwrite an INNATE/profile/learned row
            # or manufacture an identical new active classification.
            if offered.prior_id is None:
                return "REJECTED"
            fact = dict(classification_id=old[0], classification_status="SUPPORTED",
                        **new)
            inserted = self._db.execute(
                "INSERT INTO records VALUES (?,'KNOWLEDGE',?,'Execution',?) ON CONFLICT(id) DO NOTHING",
                (self._support_id(offered), offered.subject, json.dumps(fact, ensure_ascii=False)),
            )
            return "CORROBORATED" if inserted.rowcount else "UNCHANGED"

    def classify(self, target_type):
        with self._lock:
            row = self._db.execute(
                "SELECT payload FROM records WHERE kind='CLASSIFICATION' AND target_type=?",
                (target_type,),
            ).fetchone()
        category = json.loads(row[0])["category"] if row else "Unknown"
        trace.emit("memory.classify", target_type=target_type, category=category)
        return category

    def _entity_category(self, kind):
        # A typed entry wins. A legacy item Food classification cannot
        # establish an entity's identity, provisioning suitability or safety.
        if kind != "player" and not observed_entity_kind(kind):
            return None
        with self._lock:
            records = dict(self._db.execute(
                "SELECT target_type,payload FROM records WHERE kind='CLASSIFICATION' "
                "AND target_type IN (?,?)", (f"entity:{kind}", kind),
            ).fetchall())
        typed = records.get(f"entity:{kind}")
        if typed is not None:
            return json.loads(typed)["category"]
        legacy = records.get(kind)
        category = json.loads(legacy)["category"] if legacy is not None else None
        return None if category == "Food" else category

    def classify_entity(self, kind):
        """Current entity classification, distinct from same-named inventory items."""
        return self._entity_category(kind) or "Unknown"

    def classified_entities(self, category):
        """Known entity names, resolving a typed correction before legacy names."""
        if category == "Food":
            return ()  # Item classification is not entity knowledge.
        candidates = {key.removeprefix("entity:") for key in self.classified(category)}
        return tuple(sorted(kind for kind in candidates if self.classify_entity(kind) == category))

    def danger_known(self, kind, hazard_hint=None):
        """Read active danger knowledge for a *currently observed* concrete kind.

        WorldBody may supply a positive registry hint for an unclassified
        kind. It never overwrites an explicit classification (even Unknown),
        and an absent/negative hint is not proof that an individual is safe.
        Source-bound actual damage remains a separate current subject fact.
        This lookup registers no experience, knowledge or attack authority.
        """
        return self.danger_assessment(kind, hazard_hint) is True

    def danger_assessment(self, kind, hazard_hint=None):
        # Explicit Unknown and omitted registry facts are not known-safe.
        if kind == "player":
            return False  # Never categorical hostility; actual source-bound harm is separate.
        if not observed_entity_kind(kind):
            return None
        category = self._entity_category(kind)
        if category is None:
            return hazard_hint if type(hazard_hint) is bool else None
        return None if category == "Unknown" else category == "HostileEntity"

    def classified(self, category):
        """Return current classified target keys, not presumed observations."""
        require(isinstance(category, str) and bool(category), "invalid classification")
        with self._lock:
            rows = self._db.execute(
                "SELECT target_type FROM records WHERE kind='CLASSIFICATION' "
                "AND json_extract(payload,'$.category')=? ORDER BY target_type",
                (category,),
            ).fetchall()
        return tuple(target for (target,) in rows if isinstance(target, str) and target)

    def prepare_world_classification(self, world):
        """Explicit offline additive migration. Never replay prior corrections."""
        require(world == "minecraft", "unsupported classification migration")
        additions = {
            key: value for key, value in minecraft_classifications().items()
            if key not in INNATE["mock"]
        }
        profile = MINECRAFT_FOOD_PROFILE
        with self._lock:
            require(not self._db.in_transaction, "classification migration needs an idle Memory")
            with self._db:
                self._db.execute("BEGIN IMMEDIATE")
                self._db.execute(
                    "CREATE TABLE IF NOT EXISTS classification_profiles(profile TEXT PRIMARY KEY)"
                )
                if self._db.execute(
                    "SELECT 1 FROM classification_profiles WHERE profile=?", (profile,)
                ).fetchone():
                    return 0
                # A previous profile already owns the old vocabulary. Only
                # migrate genuinely new targets, never recreate a prior deletion.
                profiles = {row[0] for row in self._db.execute(
                    "SELECT profile FROM classification_profiles"
                )}
                vocabulary = minecraft_food_profile()
                if "minecraft-food-v2" in profiles:
                    fresh = set(vocabulary["v3_additions"])
                elif "minecraft-food-v1" in profiles:
                    fresh = set(vocabulary["v2_additions"]) | set(vocabulary["v3_additions"])
                else:
                    fresh = set(additions)
                additions = {target: category for target, category in additions.items() if target in fresh}
                inserted = 0
                for target, category in additions.items():
                    # If an old non-Food row already classifies a colliding
                    # entity name, conservatively preserve it as a legacy
                    # correction instead of creating a stronger typed default.
                    if target.startswith("entity:"):
                        legacy = self._db.execute(
                            "SELECT payload FROM records WHERE kind='CLASSIFICATION' AND target_type=?",
                            (target.removeprefix("entity:"),),
                        ).fetchone()
                        if legacy is not None and json.loads(legacy[0])["category"] != "Food":
                            continue
                    # Existing rows, including Unknown or learned corrections, are authoritative.
                    cursor = self._db.execute(
                        "INSERT INTO records "
                        "SELECT ?,'CLASSIFICATION',?,'WorldProfile',? WHERE NOT EXISTS "
                        "(SELECT 1 FROM records WHERE kind='CLASSIFICATION' AND target_type=?)",
                        (
                            str(uuid4()), target,
                            json.dumps({"category": category, "profile": profile}), target,
                        ),
                    )
                    inserted += cursor.rowcount
                self._db.execute(
                    "INSERT INTO classification_profiles VALUES (?)", (profile,)
                )
            return inserted


INNATE = {"mock": {"apple": "Food", "bread": "Food", "player": "Person", "zombie": "HostileEntity"}}


def innate_profile(world):
    if world == "minecraft":
        return {**INNATE["mock"], **minecraft_classifications()}
    require(world in INNATE, "unsupported innate classification profile")
    return INNATE[world]


@contextmanager
def memory(root, self_id, *, seed=None, seed_profile=None):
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
            if seed_profile == "minecraft":
                db.execute(
                    "CREATE TABLE classification_profiles(profile TEXT PRIMARY KEY)"
                )
                db.execute("INSERT INTO classification_profiles VALUES (?)", (MINECRAFT_FOOD_PROFILE,))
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
        # Preserve old records/format version. An older unscoped record still
        # supports ID readback; no speculative backfill or historical scan.
        db.execute("""CREATE TABLE IF NOT EXISTS experience_index(
            id TEXT PRIMARY KEY REFERENCES records(id), scope TEXT NOT NULL, topic TEXT NOT NULL,
            at TEXT NOT NULL, skill TEXT NOT NULL, outcome TEXT NOT NULL, reason TEXT NOT NULL,
            session_id TEXT NOT NULL, event_id TEXT NOT NULL)""")
        db.execute("""CREATE INDEX IF NOT EXISTS experience_session_recent
                      ON experience_index(session_id, at DESC, id DESC)""")
        db.execute("""CREATE INDEX IF NOT EXISTS experience_scope_topic_recent
                      ON experience_index(scope, topic, at DESC, id DESC)""")
        # One SQLite migration on already attributed rows only; no historical
        # backfill from raw, unscoped records or per-start rebuild.
        db.execute("""CREATE INDEX IF NOT EXISTS experience_owner_level_topic_recent
                      ON experience_index(json_extract(scope,'$[0]'), json_extract(scope,'$[3]'),
                                          topic, at DESC, id DESC) WHERE json_valid(scope)""")
        columns = {row[1] for row in db.execute("PRAGMA table_info(experience_index)")}
        if "dream_generation" not in columns:
            db.execute("ALTER TABLE experience_index ADD COLUMN dream_generation INTEGER")
        if "dream_session" not in columns:
            db.execute("ALTER TABLE experience_index ADD COLUMN dream_session TEXT")
        db.execute("""CREATE INDEX IF NOT EXISTS dream_pending_priority_recent
                      ON experience_index(json_extract(scope,'$[0]'),
                        CASE WHEN outcome='FAILED' THEN 0 ELSE 1 END,
                        at DESC,id DESC) WHERE json_valid(scope) AND dream_generation IS NULL""")
        db.execute("""CREATE INDEX IF NOT EXISTS dream_pending_recent
                      ON experience_index(json_extract(scope,'$[0]'), at DESC,id DESC)
                      WHERE json_valid(scope) AND dream_generation IS NULL""")
        db.execute("""CREATE INDEX IF NOT EXISTS dream_review_recovery
                      ON experience_index(json_extract(scope,'$[0]'),dream_generation)
                      WHERE json_valid(scope) AND dream_generation IS NOT NULL""")
        # SQLite derives this from existing typed records at index creation.
        # Lookup is an exact key seek per current observed cell, never an
        # unrelated recent-run window or a per-request raw records scan.
        db.execute("""CREATE INDEX IF NOT EXISTS verification_scope_cell_recent
                      ON records(json_extract(payload,'$.evidence.session_id'),
                                 json_extract(payload,'$.evidence.body_epoch'),
                                 json_extract(payload,'$.evidence.level'),
                                 json_extract(payload,'$.evidence.native_epoch'),
                                 json_extract(payload,'$.evidence.cell[0]'),
                                 json_extract(payload,'$.evidence.cell[1]'),
                                 json_extract(payload,'$.evidence.cell[2]'),
                                 json_extract(payload,'$.evidence.observed_sequence') DESC,id DESC)
                      WHERE kind='KNOWLEDGE' AND source='Execution'""")
        db.execute("""CREATE INDEX IF NOT EXISTS action_verification_scope_subject_recent
                      ON records(json_extract(payload,'$.evidence.self_id'),
                                 json_extract(payload,'$.evidence.session_id'),
                                 json_extract(payload,'$.evidence.body_epoch'),
                                 json_extract(payload,'$.evidence.level'),
                                 json_extract(payload,'$.evidence.native_epoch'),
                                 json_extract(payload,'$.evidence.operation'),
                                 json_extract(payload,'$.evidence.subject'),
                                 json_extract(payload,'$.evidence.observed_sequence') DESC,id DESC)
                      WHERE kind='KNOWLEDGE' AND source='Execution'
                        AND json_extract(payload,'$.evidence.predicate')='ACTION_INVENTORY_DELTA'""")
        db.execute("""CREATE INDEX IF NOT EXISTS outcome_verification_cell_recent
                      ON records(json_extract(payload,'$.evidence.self_id'),
                                 json_extract(payload,'$.evidence.session_id'),
                                 json_extract(payload,'$.evidence.body_epoch'),
                                 json_extract(payload,'$.evidence.level'),
                                 json_extract(payload,'$.evidence.native_epoch'),
                                 json_extract(payload,'$.evidence.action_cell[0]'),
                                 json_extract(payload,'$.evidence.action_cell[1]'),
                                 json_extract(payload,'$.evidence.action_cell[2]'),
                                 json_extract(payload,'$.evidence.observed_sequence') DESC,id DESC)
                      WHERE kind='KNOWLEDGE' AND source='Execution'
                        AND json_extract(payload,'$.evidence.predicate')='ACTION_OBSERVED_OUTCOME'""")
        db.execute("DROP INDEX IF EXISTS question_topic_unresolved_recent")
        db.execute(f"CREATE INDEX IF NOT EXISTS question_topic_unresolved_recent_v2 "
                   f"ON records(({_Q_TOPIC}),json_extract(payload,'$.created_at') DESC,id DESC) "
                   f"WHERE {_Q_OPEN}")
        db.execute(f"CREATE INDEX IF NOT EXISTS question_topic_verified_recent "
                   f"ON records(({_Q_TOPIC}),json_extract(payload,'$.source.self_id'),"
                   "json_extract(payload,'$.updated_at') DESC,id DESC) "
                   f"WHERE {_Q_VERIFIED}")
        db.execute("CREATE INDEX IF NOT EXISTS pending_action_exact ON records("
                   + ",".join(f"({key})" for key in _PENDING_KEYS) + f",id) WHERE {_PENDING_WHERE}")
        db.execute("CREATE INDEX IF NOT EXISTS known_action_exact ON records("
                   + ",".join(f"({key})" for key in _KNOWN_KEYS) + f") WHERE {_KNOWN_WHERE}")
        db.execute("CREATE INDEX IF NOT EXISTS related_verification_recent ON records("
                   + ",".join(f"({key})" for key in _RELATED_VERIFICATION_KEYS)
                   + ",json_extract(payload,'$.evidence.observed_at') DESC,id DESC)"
                   + f" WHERE {_KNOWN_WHERE}")
        db.execute("CREATE INDEX IF NOT EXISTS action_analogy_recent ON records("
                   + ",".join(f"({key})" for key in _ANALOGY_KEYS)
                   + ",json_extract(payload,'$.evidence.observed_sequence') DESC,id DESC)"
                   + f" WHERE {_ANALOGY_WHERE}")
        db.execute("""CREATE TABLE IF NOT EXISTS subject_judgement_index(
            id TEXT PRIMARY KEY REFERENCES records(id), scope TEXT NOT NULL, level TEXT NOT NULL,
            operation TEXT NOT NULL, subject_ref TEXT NOT NULL, kind TEXT NOT NULL, condition TEXT NOT NULL,
            route TEXT, at INTEGER NOT NULL, sign INTEGER NOT NULL CHECK(sign IN (-1,1)),
            request_id TEXT NOT NULL, UNIQUE(scope,request_id))""")
        db.execute("""CREATE INDEX IF NOT EXISTS subject_judgement_kind_recent
            ON subject_judgement_index(level,operation,kind,condition,at DESC,id DESC)""")
        db.execute("""CREATE INDEX IF NOT EXISTS subject_judgement_individual_recent
            ON subject_judgement_index(scope,subject_ref,operation,kind,condition,at DESC,id DESC)""")
        db.execute("CREATE INDEX IF NOT EXISTS relationship_contact_recent ON records("
                   "target_type,json_extract(payload,'$.payload.route'),"
                   "json_extract(payload,'$.accepted_at') DESC,json_extract(payload,'$.sequence') DESC,id DESC) "
                   "WHERE " + _RELATIONSHIP_WHERE)
        db.execute("CREATE INDEX IF NOT EXISTS dialogue_claim_time_recent ON records("
                   "target_type,json_extract(payload,'$.route'),json_extract(payload,'$.attribute'),"
                   "json_extract(payload,'$.accepted_at') DESC,json_extract(payload,'$.sequence') DESC,id DESC) "
                   "WHERE " + DIALOGUE_WHERE)
        db.execute("CREATE INDEX IF NOT EXISTS dialogue_dream_pending ON records("
                   "json_extract(payload,'$.accepted_at'),json_extract(payload,'$.sequence'),id) WHERE "
                   + _RELATIONSHIP_WHERE)
        db.execute("""CREATE TABLE IF NOT EXISTS dialogue_dream_review(
            evidence TEXT PRIMARY KEY REFERENCES records(id), claim TEXT,
            generated INTEGER NOT NULL CHECK(generated IN (0,1)),
            generation INTEGER NOT NULL, session TEXT NOT NULL)""")
        db.execute("CREATE INDEX IF NOT EXISTS relationship_verified_actor ON records(json_extract(payload,'$.payload.relationship_actor'))"
                   " WHERE " + _RELATIONSHIP_WHERE)
        db.execute("CREATE INDEX IF NOT EXISTS display_names_target ON records(target_type)"
                   " WHERE kind='KNOWLEDGE' AND source='WorldBodyDisplay'")
        external.create_index(db)
        create_indexes(db)
        yield Memory(db, self_id)
