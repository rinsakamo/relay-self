"""Structured results for the ordinary shared THINK path."""

import json
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import TYPE_CHECKING

from .action_learning import ACTION_ALIASES, ActionPrediction, ActionProbe
from .budget import QuestionDepth
from .chat import SpeechBinding, valid_text
from .failure_review import FailureEvidence
from .imagine import IMAGINE_MAX_HYPOTHESES, IdleLandmark
from .long_goal import MAX_PLANS, LongGoalCondition, LongGoalProposal, valid_scope
from .look import LookInterest
from .observations import LIMITS, EnvironmentChange, EnvironmentFeature, InspectionAnchor
from .prerequisites import RequirementOption, item_name
from .route_construction import RouteObstruction, TerrainChoice
from .state import EPISTEMIC, LENSES, UnderstandingDelta, nonempty, valid_id
from .world_expectations import WorldMismatch

if TYPE_CHECKING:
    from .dream_experience import DreamExperience
    from .plugins import Ref

# A chat proposal carries a speaker claim, not a verified observation of its content.
CHAT_EPISTEMIC = tuple(status for status in EPISTEMIC if status != "OBSERVED")
QUESTION_EPISTEMIC = ("REMEMBERED", "INFERRED", "HYPOTHETICAL", "UNKNOWN")
MAX_OUTPUT_CHARS = 8192  # CPU fixture safety bound, not a measured inference budget.
NEXT_GOAL_ALIASES = ("req:1", "req:2", "req:3", "req:4")
LONG_GOAL_ALIASES = tuple(f"lg:{i}" for i in range(1, 33))
DREAM_EXPERIENCE_ALIASES = ("exp:1", "exp:2")
ReviewEvidence = WorldMismatch | FailureEvidence | RouteObstruction


@dataclass(frozen=True)
class ReplyInput:
    ref: "Ref"
    binding: SpeechBinding
    prompt: str
    revision: int
    presented_ids: frozenset[str]


@dataclass(frozen=True)
class ReplyResult:
    source: ReplyInput
    text: str
    changes: tuple[UnderstandingDelta, ...]
    delta_status: str


class NeedTargetType(StrEnum):
    FOOD = "Food"
    INVENTORY = "Inventory"


@dataclass(frozen=True)
class TargetNeed:
    goal_id: str
    target_type: NeedTargetType
    item: str | None = None
    minimum: int | None = None

    def __post_init__(self):
        if not nonempty(self.goal_id) or not isinstance(self.target_type, NeedTargetType):
            raise ValueError("invalid QUESTION target need")
        if self.target_type is NeedTargetType.FOOD:
            if self.item is not None or (self.minimum is not None and
                    (type(self.minimum) is not int or not 1 <= self.minimum <= 64)):
                raise ValueError("invalid QUESTION food need")
        elif (not item_name(self.item)
              or type(self.minimum) is not int or not 1 <= self.minimum <= LIMITS["Inventory"]):
            raise ValueError("invalid QUESTION inventory need")

    def view(self):
        result = dict(goal_id=self.goal_id, target_type=self.target_type)
        if self.target_type is NeedTargetType.INVENTORY:
            result.update(item=self.item, minimum=self.minimum)
        elif self.minimum is not None:
            result["minimum"] = self.minimum
        return result


@dataclass(frozen=True)
class MaterialEvidence:
    record_id: str
    subject: str
    product: str
    category: str = "Material"
    operation: str = "CRAFT"
    prior_id: str | None = None
    prior_fingerprint: str | None = None
    prior_category: str | None = None
    crop: str | None = None

    def view(self):
        result = dict(evidence_id=self.record_id, subject=self.subject, product=self.product,
                      category=self.category, condition={
                          "CRAFT": "observed_craft_input", "TABLE_CRAFT": "observed_craft_input", "PLACE": "observed_placement_input",
                          "EAT": "observed_consumption", "SOW": "observed_sowing_seed_consumed",
                      }[self.operation])
        if self.operation == "SOW":
            result.pop("product")
            result.update(target=self.product, crop=self.crop)
        if self.prior_id is not None:
            result.update(prior_id=self.prior_id, prior_category=self.prior_category)
        return result


@dataclass(frozen=True)
class QuestionInput:
    ref: "Ref"
    goal_id: str
    opening_sequence: int
    input_sequence: int
    prompt: str
    observed_nearby_kind: str | None = None
    observed_environment: EnvironmentFeature | None = None
    observed_change: EnvironmentChange | None = None
    depth: QuestionDepth = QuestionDepth.LOW
    missing_target: TargetNeed | None = None
    inspection_refs: tuple[tuple[str, InspectionAnchor], ...] = ()
    observed_look: LookInterest | None = None
    review: ReviewEvidence | None = None
    experience_refs: tuple[tuple[str, str], ...] = ()
    knowledge_refs: tuple[str, ...] = ()
    revision: int = 0
    presented_ids: frozenset[str] = frozenset()
    material_offer: MaterialEvidence | None = None
    inventory_subjects: tuple[str, ...] = ()
    observed_block: IdleLandmark | None = None
    next_goal_refs: tuple[tuple[str, RequirementOption | TerrainChoice], ...] = ()
    action_refs: tuple[tuple[str, ActionProbe], ...] = ()
    recalled_hypotheses: int = 0
    long_goal_options: tuple[tuple[str, LongGoalCondition], ...] = ()
    long_goal_plan_ids: tuple[str, ...] = ()
    long_goal_scope: tuple | None = None
    analogy_ref: tuple[str, ActionProbe] | None = None
    will_enabled: bool = False
    will_plan_ids: tuple[str, ...] = ()
    external_knowledge_refs: tuple[str, ...] = ()

    def __post_init__(self):
        # External hints are read-only provenance, not verification references.
        external = self.external_knowledge_refs
        if (type(external) is not tuple or len(external) > 2
                or not all(type(key) is str and nonempty(key) and len(key) <= 128 for key in external)
                or len(set(external)) != len(external) or set(external) & set(self.knowledge_refs)):
            raise ValueError("invalid bound external knowledge references")
        if external or '"external_knowledge":' in self.prompt:
            try:
                context = json.loads(self.prompt, object_pairs_hook=_object, parse_constant=_constant)
                rows = context["external_knowledge"]
                if type(rows) is not list or tuple(row["record_id"] for row in rows) != external:
                    raise ValueError("external knowledge not presented")
                # Supplemental links cannot add an alias to any intent's
                # authoritative catalogue. Prose relevance does not test advice.
                from .external_knowledge import matches_prediction
                menus = {"related_action_refs": dict(self.action_refs),
                         "related_next_refs": dict(self.next_goal_refs),
                         "related_long_refs": dict(self.long_goal_options)}
                fields = {"related_action_refs": "action_options", "related_next_refs": "next_goal_options",
                          "related_long_refs": "long_goal_options"}
                def offered(key, alias):
                    return (type(alias) is str and alias in menus[key]
                            and type(context.get(fields[key])) is dict and alias in context[fields[key]])
                for row in rows:
                    if "purpose_link" in row:
                        link = row["purpose_link"]
                        if (type(link) is not dict or link.get("purpose_ref") not in ("goal", "purpose_progress")
                                or link["purpose_ref"] not in context
                                or link.get("state") not in ("PRESENTED_REFERENCE", "REFERENCE_NOT_PRESENTED", "NO_CURRENT_REFERENCE")
                                or (link["state"] == "PRESENTED_REFERENCE") != any(link.get(key) for key in menus)
                                or any(
                                    type(refs := link.get(key, [])) is not list or len(refs) > 2
                                    or any(not offered(key, alias) for alias in refs)
                                    or len(set(refs)) != len(refs)
                                    for key in menus
                                )):
                            raise ValueError("external knowledge purpose link not presented")
                    if "matching_test_refs" in row:
                        refs = row["matching_test_refs"]
                        if type(refs) is not list or len(refs) > 2 or any(
                            not offered("related_action_refs", alias)
                            or not matches_prediction(row.get("prediction"), menus["related_action_refs"][alias])
                            for alias in refs
                        ):
                            raise ValueError("external knowledge matching test not presented")
            except (KeyError, ValueError, TypeError) as exc:
                raise ValueError("invalid presented external knowledge") from exc

        if self.analogy_ref is not None:
            pair = self.analogy_ref
            if (type(pair) is not tuple or len(pair) != 2 or pair[0] not in self.knowledge_refs
                    or type(pair[1]) is not ActionProbe or pair[1].predicate != "ACTION_OBSERVED_OUTCOME"
                    or pair[1].scope[:2] != (self.ref.self_id, self.ref.session_id)):
                raise ValueError("invalid bound QUESTION analogy")
            try:
                projected = json.loads(self.prompt)["retrieved_verification"]
                if (projected["record_id"] != pair[0]
                        or projected["evidence_scope"] != "HISTORICAL_ANALOGY_CURRENT_OUTCOME_UNVERIFIED"
                        or projected["related_cell"] != list(pair[1].cell)
                        or (projected["operation"], projected["subject"]) != (pair[1].operation, pair[1].subject)):
                    raise ValueError("analogy not presented")
            except (TypeError, KeyError, ValueError) as exc:
                raise ValueError("invalid presented QUESTION analogy") from exc
        if type(self.recalled_hypotheses) is not int or not 0 <= self.recalled_hypotheses <= 2:
            raise ValueError("invalid recalled QUESTION count")
        if not isinstance(self.depth, QuestionDepth):
            raise ValueError("invalid bound QUESTION depth")
        if self.missing_target is not None and (
            not isinstance(self.missing_target, TargetNeed) or self.missing_target.goal_id != self.goal_id
        ):
            raise ValueError("invalid bound QUESTION shortage")
        refs = self.inspection_refs
        if self.review is not None and (
            not isinstance(self.review, ReviewEvidence)
            or (refs and not isinstance(self.review, RouteObstruction)) or self.missing_target is not None
            or any(item is not None for item in (
                self.observed_nearby_kind, self.observed_environment, self.observed_change,
                self.observed_look, self.observed_block,
            ))
        ):
            raise ValueError("invalid bound QUESTION review")
        if (
            type(refs) is not tuple or len(refs) > 3
            or not all(
                type(pair) is tuple and len(pair) == 2 and pair[0] in ("obs:1", "obs:2", "obs:3")
                and type(pair[1]) is InspectionAnchor for pair in refs
            )
            or len(dict(refs)) != len(refs)
        ):
            raise ValueError("invalid bound QUESTION observation references")
        refs = self.next_goal_refs
        if type(refs) is not tuple or len(refs) > len(NEXT_GOAL_ALIASES):
            raise ValueError("invalid bound QUESTION next goal references")
        if refs:
            if not all(
                type(pair) is tuple and len(pair) == 2 and pair[0] in NEXT_GOAL_ALIASES
                and (type(pair[1]) is TerrainChoice if isinstance(self.review, RouteObstruction)
                     else type(pair[1]) is RequirementOption) for pair in refs
            ) or len(dict(refs)) != len(refs):
                raise ValueError("invalid bound QUESTION next goal references")
        refs = self.action_refs
        if (
            type(refs) is not tuple or len(refs) > len(ACTION_ALIASES)
            or not all(
                type(pair) is tuple and len(pair) == 2 and pair[0] in ACTION_ALIASES
                and type(pair[1]) is ActionProbe
                and pair[1].scope[:2] == (self.ref.self_id, self.ref.session_id)
                for pair in refs
            ) or len(dict(refs)) != len(refs)
        ):
            raise ValueError("invalid bound QUESTION action references")
        options, ids, scope = self.long_goal_options, self.long_goal_plan_ids, self.long_goal_scope
        if (
            type(options) is not tuple or len(options) > len(LONG_GOAL_ALIASES)
            or not all(type(pair) is tuple and len(pair) == 2
                       and pair[0] in LONG_GOAL_ALIASES and type(pair[1]) is LongGoalCondition
                       for pair in options)
            or len(dict(options)) != len(options)
            or type(ids) is not tuple or len(ids) > MAX_PLANS
            or not all(type(value) is str and nonempty(value) and len(value) <= 128 for value in ids)
            or len(set(ids)) != len(ids)
        ):
            raise ValueError("invalid bound QUESTION long-goal references")
        if (scope is not None and (not valid_scope(scope) or scope[0] != self.ref.session_id)
                or scope is None and (options or ids)):
            raise ValueError("invalid bound QUESTION long-goal scope")
        from .will import WILL_GOAL
        if (type(self.will_enabled) is not bool or type(self.will_plan_ids) is not tuple
                or not all(type(key) is str for key in self.will_plan_ids)
                or len(set(self.will_plan_ids)) != len(self.will_plan_ids)
                or not set(self.will_plan_ids) <= set(ids)
                or self.will_enabled and (self.goal_id != WILL_GOAL or scope is None)):
            raise ValueError("invalid Will QUESTION binding")
        if self.will_enabled or self.will_plan_ids:
            try:
                data = json.loads(self.prompt, object_pairs_hook=_object, parse_constant=_constant)
                if (self.will_enabled != (data.get("will_enabled") is True)
                        or tuple(data.get("will_plan_ids", ())) != self.will_plan_ids
                        or self.will_enabled and not data["goal"].get("will_evidence")
                        or {row["plan_id"] for row in data.get("long_goal_plans", ()) if "will_mode" in row}
                           != set(self.will_plan_ids)):
                    raise ValueError("Will binding not presented")
            except (TypeError, KeyError, ValueError, RecursionError) as exc:
                raise ValueError("invalid presented Will binding") from exc
        if options or ids:
            # Compact retries have their own fitted input and their own exact aliases.
            # A typed reference alone cannot establish that it was actually sent.
            try:
                prompt = json.loads(self.prompt, object_pairs_hook=_object, parse_constant=_constant)
                rendered = json.loads(json.dumps({alias: condition.view() for alias, condition in options}))
                if (type(prompt) is not dict or prompt.get("long_goal_options", {}) != rendered
                        or prompt.get("long_goal_plan_ids", []) != list(ids)):
                    raise ValueError("long-goal references not presented")
            except (TypeError, ValueError, RecursionError) as exc:
                raise ValueError("invalid presented QUESTION long-goal references") from exc


    @property
    def structured_output(self):
        # Only an actually presented typed Will branch changes the envelope.
        return self.will_enabled or bool(self.will_plan_ids)

    @property
    def will_complete_ids(self):
        # The current packet explicitly carries an already observed terminal
        # condition. Book still checks its authoritative scope and milestone.
        if not self.will_plan_ids:
            return ()
        return tuple(row["plan_id"] for row in json.loads(self.prompt).get("long_goal_plans", ())
                     if row["plan_id"] in self.will_plan_ids and row.get("will_mode") == "PLAN"
                     and row.get("state") == "REVIEW_REQUIRED" and row.get("total", 0) > 0
                     and row.get("index") == row.get("total")
                     and type(row.get("last_observed_sequence")) is int)


@dataclass(frozen=True)
class ImagineInput:
    ref: "Ref"
    goal_id: str
    opening_sequence: int
    input_sequence: int
    prompt: str
    landmark: IdleLandmark
    revision: int
    presented_ids: tuple[str, ...]
    experience_refs: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Hypothesis:
    claim: str
    prediction: str
    status: str = "UNTESTED"


@dataclass(frozen=True)
class BlockPrediction:
    """A canonical observation predicate, not an evaluation of free text."""
    hypothesis_index: int
    expected_kind: str
    expected_block: str | None = None


@dataclass(frozen=True)
class BodyPrediction:
    """A bounded prediction of this Self's accepted meter, not physical authority."""
    hypothesis_index: int
    meter: str
    expected_value: int
    subject: str = "self"


@dataclass(frozen=True)
class QuestionResult:
    source: QuestionInput | ImagineInput
    question: str
    hypotheses: tuple[Hypothesis, ...]
    check: InspectionAnchor | None = None
    block_prediction: BlockPrediction | None = None
    changes: tuple[UnderstandingDelta, ...] = ()
    delta_status: str = "NONE"
    knowledge_id: str | None = None
    body_prediction: BodyPrediction | None = None
    material_proposal: MaterialEvidence | None = None
    classification_status: str = "NONE"
    classification_mode: str = "ADD"
    next_goal: RequirementOption | TerrainChoice | None = None
    action_prediction: ActionPrediction | None = None
    long_goal: LongGoalProposal | None = None


@dataclass(frozen=True)
class DreamInput:
    ref: "Ref"
    opening_sequence: int
    input_sequence: int
    revision: int
    presented_ids: frozenset[str]
    prompt: str
    experience_refs: tuple[tuple[str, "DreamExperience"], ...] = ()

    def __post_init__(self):
        refs = self.experience_refs
        if type(refs) is not tuple or len(refs) > len(DREAM_EXPERIENCE_ALIASES):
            raise ValueError("invalid bound DREAM experience references")
        if refs:
            from .dream_experience import DreamExperience

            if (not all(type(pair) is tuple and len(pair) == 2
                        and pair[0] in DREAM_EXPERIENCE_ALIASES
                        and type(pair[1]) is DreamExperience
                        and pair[1].review_session == self.ref.session_id for pair in refs)
                    or len(dict(refs)) != len(refs)
                    or len({entry.record_id for _, entry in refs}) != len(refs)):
                raise ValueError("invalid bound DREAM experience references")


@dataclass(frozen=True)
class DreamResult:
    source: DreamInput
    evaluated_ids: tuple[str, ...]
    changes: tuple[UnderstandingDelta, ...]
    evaluated_experience_refs: tuple[str, ...] = ()


def _object(pairs):
    doc = dict(pairs)
    if len(doc) != len(pairs):
        raise ValueError("duplicate key")
    return doc


def _constant(value):
    raise ValueError("nonstandard JSON constant")


def _operation(raw, *, review=False):
    if not isinstance(raw, dict):
        raise ValueError("invalid understanding operation")
    kind, text, epistemic = raw.get("op"), raw.get("text"), raw.get("epistemic_status")
    if review and kind == "DELETE" and set(raw) == {"op", "id"} and valid_id(raw["id"]):
        return UnderstandingDelta(kind, entry_id=raw["id"])
    if not nonempty(text) or len(text) > 512 or epistemic not in EPISTEMIC:
        raise ValueError("invalid understanding content")
    if review and epistemic not in CHAT_EPISTEMIC:
        raise ValueError("DREAM cannot create an observation")
    if kind == "ADD" and set(raw) == {"op", "text", "lenses", "epistemic_status"}:
        lenses = raw["lenses"]
        if (
            isinstance(lenses, list)
            and 0 < len(lenses) <= len(LENSES)
            and all(lens in LENSES for lens in lenses)
            and len(set(lenses)) == len(lenses)
        ):
            return UnderstandingDelta(kind, text, epistemic, lenses=tuple(lenses))
    if kind == "MODIFY" and set(raw) == {"op", "id", "text", "epistemic_status"}:
        if isinstance(raw["id"], str) and valid_id(raw["id"]):
            return UnderstandingDelta(kind, text, epistemic, entry_id=raw["id"])
    raise ValueError("unsupported understanding operation")


def parse_reply(source, raw):
    if not isinstance(raw, str) or len(raw) > MAX_OUTPUT_CHARS:
        return None
    try:
        doc = json.loads(raw, object_pairs_hook=_object, parse_constant=_constant)
    except (ValueError, RecursionError):
        return None
    if not isinstance(doc, dict) or set(doc) - {"result", "understanding_delta"}:
        return None
    main = doc.get("result")
    if not isinstance(main, dict) or set(main) != {"reply"} or not valid_text(main["reply"]):
        return None
    delta = doc.get("understanding_delta")
    if delta is None or delta == []:
        return ReplyResult(source, main["reply"], (), "NONE")
    try:
        if not isinstance(delta, list) or len(delta) > 8:
            raise ValueError("invalid delta")
        changes = tuple(_operation(item) for item in delta)
    except (TypeError, ValueError, AttributeError):
        return ReplyResult(source, main["reply"], (), "INVALID")
    return ReplyResult(source, main["reply"], changes, "PROPOSED")


def parse_question(source, raw):
    return _parse_hypotheses(source, raw, source.depth.max_hypotheses, dict(source.inspection_refs))


def parse_imagine(source, raw):
    # Unlike QUESTION, IMAGINE cannot request an observation, even by alias.
    return _parse_hypotheses(source, raw, IMAGINE_MAX_HYPOTHESES, None)


def _parse_long_goal(source, raw):
    """Resolve only actual rendered condition aliases, not arbitrary skills or cells."""
    if not isinstance(source, QuestionInput) or source.long_goal_scope is None:
        raise ValueError("long goal is unavailable")
    required = {"purpose", "steps", "maintain"}
    meta = {"will_mode", "reason", "importance"}
    if type(raw) is not dict or not required <= set(raw) <= required | {"replace_id"} | meta:
        raise ValueError("invalid long goal")
    present_meta = set(raw) & meta
    if present_meta and present_meta != meta:
        raise ValueError("incomplete Will metadata")
    will_mode = raw.get("will_mode")
    if present_meta and will_mode not in ("PURPOSE", "PLAN", "WITHDRAW", "COMPLETE"):
        raise ValueError("invalid Will mode")
    purpose, steps, maintain = raw["purpose"], raw["steps"], raw["maintain"]
    replacement = raw.get("replace_id")
    if (
        not nonempty(purpose) or len(purpose) > 128
        or type(steps) is not list or len(steps) > 12
        or type(maintain) is not list or len(maintain) > 3
        or not all(nonempty(line) and len(line) <= 64 for line in maintain)
        or replacement is not None and (
            type(replacement) is not str or replacement not in source.long_goal_plan_ids)
        or not steps and replacement is None and will_mode != "PURPOSE"
        or will_mode is not None and (
            replacement is None and not source.will_enabled
            or replacement is not None and replacement not in source.will_plan_ids)
        or will_mode == "COMPLETE" and replacement not in source.will_complete_ids
        or will_mode is None and (replacement in source.will_plan_ids
                                  or replacement is None and source.will_enabled)
    ):
        raise ValueError("invalid long-goal purpose, steps or replacement")
    options = dict(source.long_goal_options)
    conditions = []
    for step in steps:
        if (
            type(step) is not dict or set(step) not in ({"ref"}, {"ref", "count"})
            or type(step["ref"]) is not str or step["ref"] not in options
        ):
            raise ValueError("unpresented long-goal condition")
        condition = options[step["ref"]]
        if "count" in step:
            count = step["count"]
            if condition.kind != "inventory" or type(count) is not int or not 1 <= count <= LIMITS["Inventory"]:
                raise ValueError("invalid long-goal inventory count")
            condition = replace(condition, minimum=count)
        conditions.append(condition)
    # An identical crop event may intentionally occur in a later cycle;
    # the Book must observe a distinct readback, never reuse one proof.
    state_conditions = [c for c in conditions if c.kind in ("inventory", "fixture", "terrain", "location")]
    if len(set(state_conditions)) != len(state_conditions):
        raise ValueError("duplicate long-goal state condition")
    return LongGoalProposal(purpose, tuple(conditions), tuple(maintain), replacement,
                            raw.get("reason"), raw.get("importance"), will_mode)


def _normalize_question_intent(result):
    """Normalize exactly one new explicit intent into the existing typed parser.

    Older replies remain readable but cannot combine with the new wire.
    """
    if "intent" not in result:
        return result
    if set(result) != {"question", "hypotheses", "intent"}:
        raise ValueError("mixed QUESTION wire")
    intent, hypotheses = result["intent"], result["hypotheses"]
    if (type(intent) is not dict or type(hypotheses) is not list
            or any(type(h) is not dict or set(h) != {"claim", "prediction"} for h in hypotheses)):
        raise ValueError("invalid explicit QUESTION intent")
    normalized = {"question": result["question"], "hypotheses": [dict(h) for h in hypotheses]}
    kind = intent.get("kind")
    if kind == "REFLECT" and set(intent) == {"kind"}:
        return normalized
    if kind == "NEXT_GOAL" and set(intent) == {"kind", "ref"} and type(intent["ref"]) is str:
        normalized["next_goal_ref"] = intent["ref"]
        return normalized
    if kind == "LONG_GOAL" and set(intent) == {"kind", "proposal"} and type(intent["proposal"]) is dict:
        normalized["long_goal"] = intent["proposal"]
        return normalized
    if kind == "TEST" and set(intent) == {"kind", "hypothesis_index", "check"}:
        index = intent["hypothesis_index"]
        if type(index) is int and 0 <= index < len(hypotheses) and type(intent["check"]) is dict:
            normalized["hypotheses"][index]["check"] = intent["check"]
            return normalized
    raise ValueError("invalid explicit QUESTION intent")


def _parse_hypotheses(source, raw, limit, inspection_refs):
    if not isinstance(raw, str) or len(raw) > MAX_OUTPUT_CHARS:
        return None
    try:
        doc = json.loads(raw, object_pairs_hook=_object, parse_constant=_constant)
        if not isinstance(doc, dict) or set(doc) - ({"result", "understanding_delta", "classification_delta"}
                if isinstance(source, QuestionInput) else {"result"}) or "result" not in doc:
            return None
        result = doc["result"]
        if isinstance(source, QuestionInput) and type(result) is dict:
            result = _normalize_question_intent(result)
        required = {"question", "hypotheses"}
        allowed = required | {"next_goal_ref", "long_goal"} if isinstance(source, QuestionInput) else required
        if not isinstance(result, dict) or not required <= set(result) <= allowed:
            return None
        next_goal = None
        next_ref = result.get("next_goal_ref")
        if next_ref is not None:
            # Only the exact typed option presented to this QUESTION may be
            # proposed. This is not an operation or a physical grant.
            if type(next_ref) is not str or next_ref not in dict(source.next_goal_refs):
                return None
            next_goal = dict(source.next_goal_refs)[next_ref]
        long_goal = None
        if (raw_goal := result.get("long_goal")) is not None:
            if next_goal is not None:
                return None
            long_goal = _parse_long_goal(source, raw_goal)
        question, hypotheses = result["question"], result["hypotheses"]
        if (
            not valid_text(question) or not isinstance(hypotheses, list)
            or len(hypotheses) > limit
        ):
            return None
        accepted, checks = [], []
        action = None
        for item in hypotheses:
            if (
                not isinstance(item, dict)
                or (set(item) != {"claim", "prediction"} and (
                    inspection_refs is None or set(item) != {"claim", "prediction", "check"}
                ))
                or not valid_text(item["claim"]) or not valid_text(item["prediction"])
            ):
                return None
            proposed = item.get("check")
            if proposed is not None and (long_goal is not None or next_goal is not None):
                return None  # One proposed current effect per response.
            if isinstance(proposed, dict) and proposed.get("kind") == "ACT_OBSERVE":
                # An action reference is not an instruction: resolve only an exact
                # already presented probe and bind one typed prediction to it.
                if (not isinstance(source, QuestionInput) or action is not None or next_goal is not None
                        or set(proposed) not in ({"kind", "action_ref", "expected_delta"},
                                                 {"kind", "action_ref", "expected_outcome"})
                        or type(proposed["action_ref"]) is not str):
                    return None
                probe = dict(source.action_refs).get(proposed["action_ref"])
                if probe is None:
                    return None
                if probe.predicate == "ACTION_OBSERVED_OUTCOME":
                    if proposed.get("expected_outcome") not in ("SUCCESS", "FAILED"):
                        return None
                    expected = int(proposed["expected_outcome"] == "SUCCESS")
                else:
                    if "expected_delta" not in proposed:
                        return None
                    expected = proposed["expected_delta"]
                action = ActionPrediction(len(accepted), probe, expected)
            elif proposed is not None:
                if (
                    not isinstance(proposed, dict)
                    or set(proposed) not in ({"kind", "observation_ref"},
                                             {"kind", "observation_ref", "expected_kind"},
                                             {"kind", "observation_ref", "expected_block"},
                                             {"kind", "observation_ref", "meter", "expected_value"},
                                             {"kind", "observation_ref", "meter", "subject", "expected_value"})
                    or proposed["kind"] != "INSPECT_NEAR" or not valid_text(proposed["observation_ref"])
                    or ("expected_kind" in proposed and not valid_text(proposed["expected_kind"]))
                    or ("expected_block" in proposed and not valid_text(proposed["expected_block"]))
                    or ("meter" in proposed and (
                        type(proposed["expected_value"]) is not int
                        or ("subject" in proposed and (
                            proposed["meter"] != "Inventory" or proposed["subject"] not in source.inventory_subjects
                            or not 0 <= proposed["expected_value"] <= LIMITS["Inventory"]
                        ))
                        or ("subject" not in proposed and (
                            proposed["meter"] not in ("BodyHealth", "BodyHunger")
                            or not 0 <= proposed["expected_value"] <= 20
                        ))
                    ))
                ):
                    return None
                anchor = inspection_refs.get(proposed["observation_ref"])
                typed = BlockPrediction(len(accepted), proposed["expected_kind"]) if (
                    anchor is not None and proposed.get("expected_kind") in ("trunk", "chest", anchor.block.kind)
                ) else None
                if "expected_kind" in proposed and typed is None:
                    anchor = None
                if "expected_block" in proposed:
                    # Exact named registry predicate is allowed only for the
                    # same offered observed block, never a guessed identifier.
                    if anchor is not None and proposed["expected_block"] == anchor.block.block:
                        typed = BlockPrediction(len(accepted), anchor.block.kind, anchor.block.block)
                    else:
                        anchor = None
                if anchor is not None and "meter" in proposed:
                    typed = BodyPrediction(len(accepted), proposed["meter"], proposed["expected_value"],
                                           proposed.get("subject", "self"))
                checks.append((anchor, typed))
            accepted.append(Hypothesis(item["claim"], item["prediction"]))
        if len(set(accepted)) != len(accepted):
            return None
        if action is not None:
            if checks:
                return None  # One experiment, never ACT_OBSERVE plus another check.
            probe = action.probe
            label = f"{probe.subject}の所持数"
            delta = action.expected_delta
            # The verified predicate is the run-specific observed before/after
            # difference, not the model's unrestricted prose or a general cause.
            if probe.predicate == "ACTION_OBSERVED_OUTCOME":
                expected = "SUCCESS" if delta else "FAILED"
                accepted[action.hypothesis_index] = Hypothesis(
                    f"提示された{probe.skill_id}({probe.subject})の同一実行の観測確定終端は{expected}になる。",
                    f"対応する実行の独立観測で{expected}が確定する。他の行動の結果は未検証。",
                )
            else:
                accepted[action.hypothesis_index] = Hypothesis(
                    f"提示された{probe.skill_id}を実行した場合、実行前後の{label}の差は{delta:+d}になる。",
                    f"対応する実行前後観測でInventory({probe.subject})の差が{delta:+d}になる。",
                )
        # A valid hypothesis is retained even when its optional reference is not offered.
        # No guessing or multiple investigations from one request.
        check, typed = checks[0] if len(checks) == 1 else (None, None)
        body = typed if isinstance(typed, BodyPrediction) else None
        if body is not None:
            label = {"BodyHealth": "体力", "BodyHunger": "満腹度"}.get(body.meter, f"{body.subject}の所持数")
            meter = body.meter if body.subject == "self" else f"{body.meter}({body.subject})"
            accepted[body.hypothesis_index] = Hypothesis(
                f"次の確認観測で、自分の{label}は{body.expected_value}である。",
                f"確認時に{meter}={body.expected_value}が観測される。",
            )
            typed = None
        if typed is not None:
            # The typed check deliberately replaces the optional prose with
            # the precise claim we can actually evaluate, not a judgment on
            # an arbitrary explanatory sentence supplied by the LLM.
            label = typed.expected_block or {"trunk": "木の幹", "chest": "箱"}.get(typed.expected_kind, typed.expected_kind)
            predicate = typed.expected_block or typed.expected_kind
            accepted[typed.hypothesis_index] = Hypothesis(
                f"次の確認観測で、指定された同じ座標には{label}がある。",
                f"確認時の同一座標の{'正確なブロック名' if typed.expected_block else 'ブロック種別'}が"
                f"{predicate}として観測される。",
            )
        if len(set(accepted)) != len(accepted):
            return None
        classification = doc.get("classification_delta")
        material = None
        classification_status = "NONE"
        classification_mode = "ADD"
        if classification is not None:
            offer = source.material_offer
            classification_status = "INVALID"
            if offer is not None:
                exact = {"evidence_id": offer.record_id, "subject": offer.subject, "category": offer.category}
                if classification == exact:
                    material, classification_status = offer, "PROPOSED"
                elif (offer.prior_category == "Unknown" and offer.prior_id is not None
                      and classification == dict(exact, op="CORRECT_UNKNOWN", prior_id=offer.prior_id)):
                    material, classification_status = offer, "PROPOSED"
                    classification_mode = "CORRECT_UNKNOWN"
        reply = QuestionResult(source, question, tuple(accepted), check, typed, body_prediction=body,
                               material_proposal=material, classification_status=classification_status,
                               classification_mode=classification_mode, next_goal=next_goal,
                               action_prediction=action, long_goal=long_goal)
        delta = doc.get("understanding_delta")
        if delta is None:
            return reply
        try:
            if (not isinstance(delta, dict) or set(delta) != {"knowledge_id", "changes"}
                    or delta["knowledge_id"] not in source.knowledge_refs
                    or not isinstance(delta["changes"], list) or len(delta["changes"]) > 4):
                raise ValueError("invalid verified delta")
            changes = tuple(_operation(op, review=True) for op in delta["changes"])
            if any(op.op not in {"ADD", "MODIFY"} or op.epistemic not in QUESTION_EPISTEMIC
                   or source.analogy_ref is not None and op.epistemic == "REMEMBERED"
                   or (op.op == "ADD" and op.lenses != ("WORLD",))
                   or (op.op == "MODIFY" and op.entry_id not in source.presented_ids)
                   for op in changes):
                raise ValueError("invalid verified operation")
        except (TypeError, ValueError, AttributeError):
            return replace(reply, delta_status="INVALID")
        return replace(reply, changes=changes, delta_status="PROPOSED" if changes else "NONE",
                       knowledge_id=delta["knowledge_id"])
    except (ValueError, RecursionError):
        return None


def parse_dream(source, raw):
    if not isinstance(raw, str) or len(raw) > MAX_OUTPUT_CHARS:
        return None
    try:
        doc = json.loads(raw, object_pairs_hook=_object, parse_constant=_constant)
        if not isinstance(doc, dict) or set(doc) != {"result"}:
            return None
        main = doc["result"]
        experience = dict(source.experience_refs)
        fields = {"evaluated_ids", "changes"}
        if experience:
            fields.add("evaluated_experience_refs")
        if not isinstance(main, dict) or set(main) != fields:
            return None
        ids, changes = main["evaluated_ids"], main["changes"]
        if (
            not isinstance(ids, list) or not (ids or experience) or len(ids) != len(source.presented_ids)
            or set(ids) != source.presented_ids
            or not isinstance(changes, list) or len(changes) > 4
        ):
            return None
        aliases = main.get("evaluated_experience_refs", [])
        if (not isinstance(aliases, list) or len(aliases) != len(experience)
                or not all(type(alias) is str and alias in experience for alias in aliases)
                or len(set(aliases)) != len(aliases)):
            return None
        operations = tuple(_operation(op, review=True) for op in changes)
        if experience and any(op.op != "ADD" and op.entry_id not in source.presented_ids for op in operations):
            return None
        return DreamResult(source, tuple(ids), operations, tuple(aliases))
    except (ValueError, TypeError, RecursionError):
        return None
