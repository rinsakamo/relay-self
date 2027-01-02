"""Schemas, registered Skills and bounded L1 context."""

import asyncio
import json
import logging
import sqlite3
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, replace
from enum import StrEnum
from hashlib import sha256
from itertools import chain
from math import floor
from string import ascii_uppercase
from uuid import uuid4

from . import dev_trace as trace
from .action_assessment import ActionAssessment, ResourceCost, ResourceRequirement, RiskFact
from .action_learning import (
    ACTION_ALIASES,
    ACTION_OPERATIONS,
    MENU_ACTION_OPERATIONS,
    ActionExperiment,
    ActionProbe,
    action_count,
)
from .agro import (
    AGRO_EFFECTS,
    AGRO_GOALS,
    AGRO_OPERATIONS,
    CROPS,
    HOES,
    agro_choice,
    agro_target,
    agro_targets,
    agro_views,
)
from .area_exploration import (
    AREA_GOAL,
    AREA_STRENGTH,
    IDLE_VIEW,
    AreaExploration,
    FrontierAttempt,
    IdleView,
    _local_evidence,
    local_material_changed,
    local_readback_changed,
)
from .budget import CognitionBudgets, QuestionDepth, RequestBudget, ThinkInputBudget
from .chat import (
    SpeechBinding,
    accepted_dialogue_input,
    correlated_dialogue_quote,
    current_speech_view,
    recent_dialogue,
)
from .classification_profiles import minecraft_building_profile, minecraft_materials_profile
from .creation import (
    CREATE_GOALS,
    FIXTURE_PRODUCTS,
    PLACE_PRODUCTS,
    RECIPES,
    creation_evidence_fields,
    creation_intent,
    creation_targets,
    creation_wanted,
    inventory_recipe,
    placement_product,
    recipe_product,
)
from .disclosure import grant_digest
from .equipment import (
    EQUIPMENT_GOALS,
    EQUIPMENT_OPERATIONS,
    EquipmentView,
    confirmed_equipment_basis,
    equipment_intent,
    equipment_targets,
    replacement_targets,
)
from .experience_confidence import OBSERVED_HALF_LIFE_MS, confidence_band, decayed_weight
from .external_knowledge import matches_prediction as external_prediction_matches
from .failure_review import EffectContext, FailureEvidence, FailureReview, Purpose, Strategy
from .home_knowledge import HomeMaintenance, placement_cell
from .imagine import IMAGINE_GOAL, IMAGINE_STRENGTH, IdleLandmark, idle_landmarks
from .long_goal import LongGoalBook, LongGoalCondition
from .look import LOOK_GOAL, LookEntity, LookInterest, focus_prompt, look_targets
from .memory import RETRIEVED_LIMIT, attributed_scope, experience_topic
from .menu import (
    FOOD_CARRY_RESERVE,
    MENU_GOALS,
    MENU_OPERATIONS,
    current_menu_targets,
    menu_amount,
    menu_item,
    menu_operation,
    menu_recipe_rule_id,
)
from .move_evaluation import PurposeAssessment, move_evaluation, purpose_measurements
from .observations import (
    LIMITS,
    OPTIONAL,
    REQUIRED,
    WATER_RETURN_STATUS,
    EnvironmentChange,
    EnvironmentFeature,
    InspectionAnchor,
    observed_entity_kind,
    operation_ready,
)
from .perception import State, gather_target, gather_targets, surface_water
from .plugins import ContextOverflow, PreDispatchContextOverflow, PreparationOutage
from .prerequisites import RequirementOption, requirements_for, sufficient_ingredients
from .recent import remember_recent
from .release import DROP_GOAL, drop_fields, drop_parts, drop_targets, valid_drop_slot
from .resume_motive import ResumeBook, ResumeTarget
from .route_construction import (
    PROMPT_TERRAIN_CHOICES,
    RouteObstruction,
    ShelterReview,
    TerrainChoice,
    diverse_shelter_choices,
)
from .shared_reply import (
    COMMENT_EXCERPT,
    LIVE_METERS,
    MAX_SHARED_OBSERVATIONS,
    SharedLiveActivity,
    SharedObservation,
    SharedRecallFact,
    TalkRecall,
    comment_stimulus,
    dialogue_scope,
    validate_chat_expressions,
)
from .sleep import SLEEP_FIELDS, SleepDreamScope, sleep_target
from .subject_appraisal import SubjectAppraisal, subject_ref
from .survival import (
    BREATHING_GOAL,
    COMBAT_GOAL,
    FOOD_RESERVE_GOAL,
    HUNGER_GOAL,
    RECOVERY_GOAL,
    REST_GOAL,
    SLEEP_GOAL,
    SURVIVAL_GOALS,
    THREAT_GOAL,
    FatigueResponse,
    breathing_pressure,
    meter_pressure,
)
from .talk import Audience, TalkTarget, Topic, talk_perspective, talk_view
from .talk_recall import RecallCandidate, RecallQuery, related_candidates, talk_search_terms
from .think import (
    DreamInput,
    ImagineInput,
    NeedTargetType,
    QuestionInput,
    ReplyInput,
    ReplyResult,
    ReviewEvidence,
    TargetNeed,
    parse_dream,
    parse_imagine,
    parse_question,
    parse_reply,
)
from .walk import (
    APPROACH_GOAL,
    APPROACH_OFFER_LIMIT,
    FRONTIER_DISTANCE,
    ROUTE_START_REFUSALS,
    SUBJECT_START_REFUSALS,
    WALK_STRENGTH,
    ApproachOpening,
    MoveIntentDirection,
    WalkDestination,
    frontier_target,
    frontier_views,
    retreat_gain,
    valid_route_key,
)
from .will import WILL_GOAL, WillEvidence, WillSchema
from .world_expectations import WorldMismatch

CHAT_GOAL = "communication:RESPOND:self"
THINK_REBUILD_DEADLINE = "THINK_REBUILD_DEADLINE"
THINK_PRE_DISPATCH_TIMEOUT = "THINK_PRE_DISPATCH_TIMEOUT"
CURIOSITY_GOAL = "exploration:KNOW_SURROUNDINGS:self"
CHANGE_GOAL = "causal:OBSERVED_CHANGE:self"
VERIFY_GOAL = "exploration:VERIFY:self"
EXPERIMENT_GOAL = "exploration:TEST_ACTION:self"
STEP_GOAL = "exploration:INSPECT:self"
HOME_GOAL = "route:RETURN_HOME:self"
RETREAT_MOTIVE = "RETREAT"
PREPARE_WORK_MOTIVE = "PREPARE_WORK"
PREPARE_FOOD_MOTIVE = "PREPARE_FOOD"
SEARCH_FOOD_MOTIVE = "SEARCH_FOOD"
SEARCH_REQUIREMENT_MOTIVE = "SEARCH_REQUIREMENT"
GATHER_GOAL = "materials:COLLECT:self"
# Body registry facts are used to interpret a current physical offer, not to
# select a preferred ore, wood, crop or food species.
_BUILDING_PROFILE = minecraft_building_profile()
_WALL_DIG_PRODUCTS = _BUILDING_PROFILE['dig']
_RECIPE_INPUTS = frozenset(rule["material"] for rule in RECIPES.values())
_SEED_PLANTS = minecraft_materials_profile()["seed_plants"]
_KNOWN_LOG_DROPS = frozenset(minecraft_materials_profile()["logs"])
_CROP_BLOCKS = frozenset(rule["block"] for rule in CROPS.values())


def observed_materials(frame):
    """Bounded current material vocabulary, not a desired inventory list."""
    if frame is None:
        return frozenset()
    offered = {kind for ref, kind in (frame.gather_kinds or ())
               if ref not in frame.terrain_dig_refs}
    ingredients = {item for rule in frame.production_rules for item, _ in rule.ingredients}
    return offered | ingredients | _RECIPE_INPUTS | PLACE_PRODUCTS | frozenset(_SEED_PLANTS.values())


def observed_resource(kind):
    """Current registered source/product mapping, not a guessed drop."""
    return _WALL_DIG_PRODUCTS.get(kind, _SEED_PLANTS.get(kind, kind))


def observed_dig_product(kind):
    """Known possible product of DIG, unlike the observed block's own name.

    The physical action still requires an independently observed real drop;
    for an unclassified ore/block it is not valid to promise the input name.
    """
    return _WALL_DIG_PRODUCTS.get(kind, _SEED_PLANTS.get(kind,
        kind if kind in _KNOWN_LOG_DROPS else None))


WORK_GOALS = (
    {GATHER_GOAL} | {row[0] for row in CREATE_GOALS.values()}
    | {row[0] for row in EQUIPMENT_GOALS.values()} | {row[0] for row in AGRO_GOALS.values()}
    | {row[0] for row in MENU_GOALS.values()}
)
GATHER_OPERATIONS = frozenset({"DIG", "ACQUIRE"})
REPRODUCTION_GOAL = "reproduction:INCREASE:self"
DESTRUCTION_GOAL = "destruction:REMOVE:self"
MISMATCH_GOAL = "understanding:RESOLVE_MISMATCH:self"
REVIEW_MOVE_GOAL = "execution:REVIEW_REPEATED_FAILURE:self"
RESUME_GOAL = "execution:RESUME_UNFINISHED:self"
ROUTE_REVIEW_GOAL = "execution:REVIEW_ROUTE_OBSTRUCTION:self"
CONSTRUCTION_GOAL = "creation:OPEN_PASSAGE:self"
LONG_GOAL_REVIEW = "execution:REVIEW_LONG_GOAL:self"
REVIEW_QUESTION_GOALS = (MISMATCH_GOAL, REVIEW_MOVE_GOAL, ROUTE_REVIEW_GOAL, LONG_GOAL_REVIEW)
INTRINSIC_QUESTION_GOALS = (CURIOSITY_GOAL, CHANGE_GOAL, WILL_GOAL, *REVIEW_QUESTION_GOALS)
_FEATURE_LABELS = {
    "height_change": "高低差", "water": "水", "chest": "チェスト",
    "tree_part": "木の幹や葉", "flower": "花",
}
_LOOK_FEATURES = {
    "rise": "height_change", "descent": "height_change", "water_edge": "water",
    "water": "water", "tree_part": "tree_part", "chest": "chest",
}


def _block_novelty(block):
    return "block:" + block


def _look_novelty(subject):
    if subject.kind in ("block", "unclassified_block"):
        return _block_novelty(subject.block)
    return _LOOK_FEATURES.get(subject.kind)


THREAT_SIGNALS = ("Threat", "HostileInReach", "HostileEntity", "HostileSeenSince")


_LEGACY_THREAT = ...

def calm_stationary(p, danger=_LEGACY_THREAT):
    threat = p.get("Threat")
    return (
        p.get("Stationary").state.value == 1
        and (danger == 0 if danger is not _LEGACY_THREAT
             else threat.frame is None or threat.state.value == 0)
    )


def rest_site_ready(p, danger=_LEGACY_THREAT):
    return calm_stationary(p, danger) and p.get("Resting").state.value != 1


def walk_grant(p):
    """Current Body invitation token, not necessarily a direct-step authority."""
    facts = tuple(p.get(k) for k in ("StepTarget", "StepOpen", "AtStep", "NearbyReady"))
    if not all(f.frame is not None and f.frame.sequence == p.body_sequence for f in facts):
        return None
    source, offered, arrived, nearby = (f.state.value for f in facts)
    if (
        p.operation_ready("MOVE") and offered == nearby == 1 and arrived == 0
        and source is not None and max(1, p.body_since) <= source <= p.body_sequence
    ):
        return source
    return None


def adjacent_target(p):
    """Direct-safe adjacent target only; routed openings belong to adaptive MOVE."""
    source = walk_grant(p)
    frame = p.body_frame
    if source is not None and (frame is None or frame.walk is None or not frame.walk.route_only):
        return f"step:{source}"
    return None


def walk_destination(p, target=None):
    frame = p.body_frame
    if frame is None or frame.walk is None or walk_grant(p) is None:
        return None
    if target is None:
        return frame.walk.destination
    return next((dest for dest in (*frame.walk.approaches, *frame.walk.fixed_destinations, frame.walk.destination)
                 if dest is not None and dest.target == target), None)


def fixed_places(p):
    frame=p.body_frame
    if frame is None or frame.walk is None or walk_grant(p) is None:
        return ()
    rows=(*frame.walk.fixed_destinations, frame.walk.destination)
    return tuple({row.target: row for row in rows if row is not None and row.subject is None}.values())


def home_destination(p):
    return next((row for row in fixed_places(p) if row.kind == "home"), None)


def fixed_place_interest(p, place):
    """Current exact observed inspection interest, not arbitrary solid ground."""
    frame = p.body_frame
    if frame is None or place.kind in ("home", "descent"):
        return False
    objects = frame.observed_objects
    if objects is not None:
        matches = tuple(block for block in objects.blocks
                        if block.key[:3] == place.cell and block.block == place.kind)
        if objects.gaze is not None and objects.gaze.block in matches:
            return True
        # Legacy typed alias may still arrive from an older peer.
        if any(block.key[:3] == place.cell and block.kind == place.kind
               and block.block != place.kind for block in objects.blocks):
            return True
        if not frame.walk.frontiers_checked and matches:
            return True  # Historical directly named fixed-grant projection.
    focus = frame.look_focus
    if place.source == "look" and focus is not None:
        return any(getattr(row, "block", None) == place.kind and
                   (row.x, row.y, row.z) == place.cell for row in focus.terrain)
    # A legacy fixed route without an object projection was already a
    # concrete observation. It may continue, but modern frontiers never infer
    # inspection interest from a bare destination grant.
    return not frame.walk.frontiers_checked and objects is None



def move_target(p):
    dest = walk_destination(p)
    # A HOME/subject site has its own motive. Its position as the Body's
    # primary bookkeeping route cannot hide independent fixed/short choices.
    if dest is not None and dest.subject is None and fixed_place_interest(p, dest):
        return dest.target
    other = next((place for place in fixed_places(p) if fixed_place_interest(p, place)), None)
    return other.target if other is not None else adjacent_target(p)


def _approach_opening(p, dest, danger=_LEGACY_THREAT):
    frame = p.body_frame
    if (
        dest is None or dest.subject is None or frame is None
        or not max(1, p.body_since) <= dest.seq <= p.body_sequence
        or (danger != 0 if danger is not _LEGACY_THREAT else
            p.get("Threat").frame is not frame or p.get("Threat").state.value != 0)
        or (p.get("BodyHealth").state.value or 0) <= 0
        or p.get("Resting").state.value == 1 or p.get("Sleeping").state.value == 1
    ):
        return None
    if dest.kind == "item" and (
        frame.observed_objects is None or not any(
            drop.key == (dest.subject.entity_id, dest.subject.born_seq)
            and drop.item is not None for drop in frame.observed_objects.drops
        )
    ):
        return None
    facts = tuple(p.get("Position" + axis) for axis in "XYZ")
    if any(fact.frame is not frame or type(fact.state.value) is not int for fact in facts):
        return None
    cell = tuple(fact.state.value for fact in facts)
    # Native has already qualified this observed subject and current route.
    # An initially different height does not make the intent impossible;
    # the WorldBody owns traversal and actual arrival validation.
    if dest.kind != "item" and (
        any(ref == f"{dest.subject.entity_id}:{dest.subject.born_seq}" for _, ref in frame.attack_offers)
        if dest.tracked_identity else dest.reached(cell)
    ):
        return None
    return ApproachOpening(p.body_epoch, dest)


def approach_openings(p, danger=_LEGACY_THREAT):
    frame = p.body_frame
    if walk_grant(p) is None or frame is None or frame.walk is None:
        return ()
    views = frame.walk.approaches
    dest = frame.walk.destination
    if dest is not None and not any(row.subject == dest.subject for row in views):
        views = (*views, dest)
    return tuple(opening for row in views if (opening := _approach_opening(p, row, danger)) is not None)


def approach_opening(p, target=None, danger=_LEGACY_THREAT):
    return next((opening for opening in approach_openings(p, danger)
                 if target is None or opening.place.target == target), None)


def subject_move_witness(capability, target):
    """Current same-incarnation route evidence; no counters in its material identity."""
    p = capability.perception
    if not target.startswith("subject:"):
        return None
    opening = approach_opening(p, target, capability.danger_override())
    grant = walk_grant(p)
    scope = capability.motive_scope()
    if opening is None or grant is None or not p.body_available:
        return None
    if scope is None:
        # A current Body can qualify an actual tracked incarnation even in
        # a region without an observed block/level label. Unknown is not a
        # claimed world identity; never merge incompatible known scopes.
        if capability._frame_scopes(p.body_frame):
            return None
        scope = p.self_id, p.session_id, p.body_epoch, (p.body_frame.subject_scope or (None, None))
    place = opening.place
    if not place.tracked_identity or place.target != target:
        return None
    cell = [p.get("Position" + axis).state.value for axis in "XYZ"]
    return {
        "grant": grant, "observed": place.seq,
        "observed_at": p.body_frame.observed_at,
        "subject_source": place.source,
        "subject_observation_epoch": capability.subject_observation_epoch(target),
        "route_observation_epoch": capability.subject_route_observation_epoch(target),
        "basis": [*scope[:3], *scope[3], target, place.kind, *cell, *place.cell],
        **({"route_key":place.route_key} if valid_route_key(place.route_key) else {}),
    }


def hostile_target(p):
    """Only the jointly observed NPC, never a bare ID or the sender of a chat."""
    facts = tuple(p.get(k) for k in THREAT_SIGNALS)
    if not all(f.frame is not None and f.frame.sequence == p.body_sequence for f in facts):
        return None
    threat, reach, entity, since = (f.state.value for f in facts)
    if (
        p.operation_ready("ATTACK")
        and threat == reach == 1
        and entity is not None
        and since is not None
        and p.body_since <= since <= p.body_sequence
    ):
        return f"{entity}:{since}"
    return None


@dataclass(frozen=True)
class Inspection:
    anchor: InspectionAnchor
    origin_goal: str
    opening_sequence: int
    missing_target: TargetNeed | None
    question_id: str


@dataclass(frozen=True)
class Goal:
    goal_id: str
    strength: float
    description: str
    sequence: int
    speech: SpeechBinding | None = None
    observed_kind: str | None = None
    observed_feature: EnvironmentFeature | None = None
    observed_change: EnvironmentChange | None = None
    inspection: Inspection | None = None
    advisory: bool = False  # A current motive without an admitted way to act.
    idle_landmark: IdleLandmark | None = None
    observed_look: LookInterest | None = None
    approach: ApproachOpening | None = None
    review: ReviewEvidence | None = None
    action_motive: str | None = None
    observed_block: IdleLandmark | None = None
    requirement: RequirementOption | None = None
    requirement_parent: TargetNeed | None = None
    experiment: ActionExperiment | None = None
    construction: TerrainChoice | None = None
    resource_need: ResourceRequirement | None = None
    resource_parent: str | None = None
    will_evidence: WillEvidence | None = None
    crisis: bool = False  # Current corroborated imminent danger, not a physical veto.

    def view(self):
        data = dict(
            goal_id=self.goal_id,
            strength=self.strength,
            description=self.description,
            sequence=self.sequence,
        )
        if self.will_evidence is not None:
            data["will_evidence"] = self.will_evidence.view()
        if self.resource_need is not None:
            data["desired_inventory"] = {"item": self.resource_need.resource, "at_least": self.resource_need.minimum}
            data["parent_goal_id"] = self.resource_parent
        if self.experiment is not None:
            data["action_test"] = dict(self.experiment.probe.view(), **(
                {"expected_outcome": "SUCCESS" if self.experiment.prediction.expected_delta else "FAILED"}
                if self.experiment.probe.predicate == "ACTION_OBSERVED_OUTCOME"
                else {"expected_delta": self.experiment.prediction.expected_delta}))
        if self.action_motive is not None:
            data["action_motive"] = self.action_motive
        if self.requirement is not None:
            data["desired_inventory"] = {"item": self.requirement.item, "at_least": self.requirement.minimum}
            data["requirement_basis"] = self.requirement.rule.rule_id
            data["parent_goal_id"] = self.requirement_parent.goal_id
        if self.observed_feature is not None:
            data["observed_environment"] = asdict(self.observed_feature)
        if self.observed_block is not None:
            data["observed_block"] = self.observed_block.view()
        if self.observed_change is not None:
            data["observed_change"] = asdict(self.observed_change)
        if self.observed_look is not None:
            data["observed_look"] = self.observed_look.view()
        if self.review is not None:
            data["review_evidence"] = self.review.view()
        if self.construction is not None:
            data["desired_terrain"] = self.construction.view()
        return data

    def interest_present(self, frame):
        if self.observed_look is not None:
            return self.observed_look.present(frame)
        if self.observed_block is not None:
            objects = frame.observed_objects
            return (objects is not None and objects.scope == self.observed_block.scope
                    and self.observed_block.block in objects.blocks)
        if self.observed_change is not None:
            return self.observed_change.after in frame.environment_cells
        if self.observed_feature is None:
            return self.observed_kind in frame.observed_entity_kinds
        return any(
            seen.kind == self.observed_feature.kind for seen in frame.environment_features or ()
        )


@dataclass
class RunningQuestion:
    """One selected observed QUESTION owns its original evidence-bearing Goal."""

    goal: Goal
    body_epoch: int
    world: tuple[str, int] | None
    revoked: bool = False
    opening_sequence: int | None = None
    missing_target: TargetNeed | None = None
    hard_revoked: bool = False
    historical_reason: str | None = None


class TargetMatch(StrEnum):
    AVAILABLE = "AVAILABLE"
    MISSING = "MISSING"
    UNKNOWN = "UNKNOWN"
    BUSY = "BUSY"


@dataclass(frozen=True)
class NeedEpisode:
    body_epoch: int
    opening_sequence: int
    strength: float
    attempted: bool = False


class Schema:
    rules = {
        "BodyHunger": (HUNGER_GOAL, "空腹を解消したい"),
        "BodyHealth": (RECOVERY_GOAL, "回復したい"),
        "ReturnMargin": ("route:RETURN:self", "帰路の余裕を確保したい"),
        "StepOpen": (STEP_GOAL, "目の前の足場に立って確かめたい"),
        "DropDirtSlot": (DROP_GOAL, "所持枠が満杯なので、不要な物を手放して枠を空けたい"),
        "DropPressure": (DROP_GOAL, "所持枠が満杯なので、不要な物を手放して枠を空けたい"),
    }

    def __init__(self, replace, *, frontier=False, danger_known=None, subject_judgement=None):
        self.replace = replace
        self.talk_enabled = False
        self.talk_strength = lambda _binding, base: base
        self._danger_known = danger_known or (lambda kind, hint: hint if kind is not None else None)
        self.danger_status = None
        self.danger_subjects = ()
        self.appraisal = SubjectAppraisal(self._danger_known, subject_judgement)
        self.appraisal_changed_on = None
        self.frontier = frontier
        self._frontier_interest = None
        # One bit per encountered type. False is seen but not retired as an
        # opening; True is presented or invalidated. Neither bit proves a fact now.
        self._entity_novelty: dict[str, bool] = {}
        self._feature_novelty: dict[str, bool] = {}
        # Keep only the single featured opening, never a queue of unseen
        # subjects. Future unfeatured opportunities come from current input.
        self._novelty: Goal | None = None
        self._pending_look_sample = None
        self._last_sampled_cell = None
        self._activity_advisories = {}  # One last observed cell per advisory.
        self._target_needs: dict[TargetNeed, NeedEpisode] = {}
        self._last_inspection_step = None
        self._work_opportunities = {}
        self._equipment_reviewed = {}
        self._equipment_scope = None
        self._agro_strength = None
        self._work_sites = {}
        self._gather_stock = {}
        self._food_reserve = False
        self._look_target = None
        self._look_sampled = set()
        self._look_pose = None
        self._look_reopened = False
        self._walk_offer = None
        self._home_offer = None
        self._home_binding = None
        self._home_anchor = None  # Positive current-session sleep-site witness, not route authority.
        self.home_maintenance = HomeMaintenance()
        self._approach = None
        self._approach_identities = frozenset()
        self._approach_epoch = None
        self._approached = {}
        self._idle_scope = None
        self._idle_seen = {}
        self._idle_landmark = None
        self.fatigue = FatigueResponse()
        self._survival_outputs = {}
        self._sleep_injury_opportunity = 0.0
        self.survival_changed_on = None

    @staticmethod
    def _work_position(frame):
        values = {s.type: s.value for s in frame.percepts
                  if s.subject == "self" and s.type in ("PositionX", "PositionY", "PositionZ")}
        spot = tuple(values.get(field) for field in ("PositionX", "PositionY", "PositionZ"))
        return spot if None not in spot else None

    def _local_work(self, operation, frame, witnessed, *, scope=None, finished=False):
        # The source cell is not an active target. A missing witness can retain
        # intent at this site; a known new site/body or observed outcome closes it.
        previous = self._work_sites.get(operation)
        if previous is None and not witnessed:
            return False
        position = self._work_position(frame)
        old_scope, old_position = previous if previous is not None else (None, None)
        moved = (
            (scope is not None and old_scope not in (None, scope))
            or (position is not None and old_position not in (None, position))
        )
        if witnessed:
            self._work_sites[operation] = (scope, position)
            return True
        if frame.body_change or moved or finished:
            self._work_sites.pop(operation, None)
            return False
        return previous is not None

    def _work_motive(self, operation, frame, goal_id, description, strength, intent, target):
        previous, previous_target = self._work_opportunities.get(operation, (False, None))
        self._work_opportunities[operation] = (intent, target)
        if intent != previous or intent and frame.body_change is not None:
            self.replace(Goal(goal_id, strength if intent else 0.0, description, frame.sequence))
        # Only a binding edge can open a routine decision here. A positive
        # unbound Goal stays readable, but doesn't send L1 an empty choice.
        return previous_target != target

    def observe_creation(self, perception, operations):
        frame = perception.body_frame
        stock = {s.subject: s.value for s in frame.percepts if s.type == "Inventory"}
        sites = tuple(s for s in frame.percepts if s.type == "PlaceCell")
        witnessed_place = any(s.value == 0 for s in sites)
        completed_place = any(s.value == 1 for s in sites)
        repair_changed = self.home_maintenance.observe(
            frame, perception.body_epoch, frame.current_home,
            frame.current_home.scope if frame.current_home else self._work_scope(frame),
            creation_targets(perception, "PLACE") if "PLACE" in operations else (),
        )
        changed = False
        for operation, (goal_id, description, _) in CREATE_GOALS.items():
            targets = creation_targets(perception, operation) if operation in operations else ()
            target = tuple(t for t in targets if operation != "CRAFT" or creation_wanted(frame, t)) or None
            previous = self._work_opportunities.get(operation, (False, None))[0]
            if operation == "CRAFT":
                intent = bool(target) or creation_intent(frame, stock, previous)
            else:
                planks = sum(q or 0 for name,q in stock.items() if name in PLACE_PRODUCTS)
                if not any(stock.get(name) is not None for name in PLACE_PRODUCTS):
                    planks = None
                local = self._local_work(
                    operation, frame, witnessed_place and bool(planks), scope=self._work_scope(frame),
                    finished=planks == 0 or completed_place,
                )
                intent = planks != 0 and local
            if self._work_motive(operation, frame, goal_id, description, 0.3,
                                 operation in operations and intent, target):
                changed = True
            if operation == "PLACE" and repair_changed and intent:
                repair = bool(self.home_maintenance.targets)
                self.replace(Goal(goal_id, 0.36 if repair else 0.3,
                                  "以前置いた拠点の部分を直したい" if repair else description,
                                  frame.sequence))
                changed = True
        return changed

    @staticmethod
    def _work_scope(frame):
        if frame.observed_objects is not None:
            return frame.observed_objects.scope
        if frame.environment_cells:
            return frame.environment_cells[0].key[:2]
        return None

    def equipment_motive_targets(self, perception, operation):
        targets = equipment_targets(perception, operation)
        view = perception.body_frame.equipment if perception.body_frame is not None else None
        if operation == "UNUSE" and view is not None and view.generalized:
            wanted = replacement_targets(view, self._equipment_reviewed)
            return tuple(t for t in targets if t in wanted)
        return targets

    def completed_equipment(self, perception, operations, skill, result):
        # The exact selected role and correlated terminal observation decide
        # that this set of alternatives has been considered. Slot reshuffling
        # and unrelated armor transfers cannot reopen the same replacement.
        if skill.operation != "USE" or not result.terminal_observed or result.outcome != "SUCCESS":
            return
        slots = (result.evidence or {}).get("equipment_slots")
        reviewed = confirmed_equipment_basis(skill.target, EquipmentView(tuple(slots))) if slots is not None else None
        if reviewed is not None:
            slot, basis = reviewed
            self._equipment_reviewed[slot] = basis
            self.observe_equipment(perception, operations)

    def observe_equipment(self, perception, operations):
        frame = perception.body_frame
        world = frame.subject_scope or self._work_scope(frame)
        scope = (perception.body_epoch, world)
        if (self._equipment_scope is None or scope[0] != self._equipment_scope[0]
                or world is not None and world != self._equipment_scope[1]):
            self._equipment_reviewed.clear()
            self._equipment_scope = scope
        changed = False
        for operation, (goal_id, _, description) in EQUIPMENT_GOALS.items():
            target = self.equipment_motive_targets(perception, operation) if operation in operations else ()
            view = frame.equipment
            if view is None:
                intent = not frame.body_change and self._work_opportunities.get(operation, (False, None))[0]
            elif operation == "UNUSE" and view.generalized:
                intent = bool(target)
            else:
                intent = equipment_intent(operation, view)
            if self._work_motive(operation, frame, goal_id, description, 0.25,
                                 operation in operations and intent, target):
                changed = True
        return changed

    def observe_menu(self, perception, operations, *, food_items=(), material_items=(), required_quantities=None):
        frame = perception.body_frame
        if frame is None:
            return False
        changed = False
        for operation, (goal_id, description, strength) in MENU_GOALS.items():
            targets = current_menu_targets(perception, operation, danger=self.danger_override(perception.body_frame), food_items=food_items, material_items=material_items, required_quantities=required_quantities) if operation in operations else ()
            if operation == "TABLE_CRAFT":
                food_targets = tuple(t for t in targets if menu_item(t) in food_items)
                previous = self._work_opportunities.get("FOOD_MENU_CRAFT", ())
                self._work_opportunities["FOOD_MENU_CRAFT"] = food_targets
                changed |= previous != food_targets
                targets = tuple(t for t in targets if t not in food_targets)
            # Each observed exact offer is selectable, without guessing any contents.
            # Open is exploration, closing is low-priority versus useful transfers.
            if self._work_motive(operation, frame, goal_id, description, strength, bool(targets), targets or None):
                changed = True
        return changed

    def observe_agro(self, perception, operations):
        frame = perception.body_frame
        view = frame.agro
        changed = False
        for operation, (goal_id, description, strength) in AGRO_GOALS.items():
            targets = agro_targets(perception, operation) if operation in operations else ()
            # The work motive is grounded in the current observed crop/soil,
            # not current hand/readiness permission to bind that operation.
            opportunities = (tuple(row for row in agro_views(view) if row.cell(operation) is not None)
                             if operation in operations else ())
            witnessed = bool(opportunities)
            finished = view is not None and (
                not witnessed or any(row.readback is not None and row.readback.effect == AGRO_EFFECTS[operation]
                                     for row in agro_views(view))
            )
            intent = self._local_work(
                operation, frame, witnessed,
                scope=view.scope if view is not None else self._work_scope(frame), finished=finished,
            )
            if operation == "HARVEST" and opportunities:
                if all(row.product_count > 0 for row in opportunities):
                    strength = min(strength, .1)
            if self._work_motive(operation, frame, goal_id, description, strength,
                                 operation in operations and intent, targets or None):
                changed = True
            if operation == "HARVEST":
                # Same physical targets can become more/less relevant as
                # inventory changes. Keep the goal's rank consistent.
                if opportunities and self._agro_strength is not None and self._agro_strength != strength:
                    self.replace(Goal(goal_id, strength, description, frame.sequence))
                    changed = True
                self._agro_strength = strength if opportunities else None
        return changed

    def available_looks(self, perception):
        return tuple(target for target in look_targets(perception) if target not in self._look_sampled)

    def observe_look(self, perception, operations):
        frame = perception.body_frame
        view = frame.look_focus if frame is not None and "LOOK" in operations else None
        if view is not None:
            pose = (perception.body_epoch, view.scope, view.target.rsplit(":", 1)[0])
            if pose != self._look_pose:
                self._look_pose = pose
                self._look_sampled.clear()
                self._look_reopened = False
            if view.witness is not None:
                self._look_sampled.add(view.target)
        targets = self.available_looks(perception) if view is not None else ()
        if targets == self._look_target:
            return False
        self._look_target = targets
        self.replace(Goal(LOOK_GOAL, 0.08 if targets else 0.0,
                          "まだ見ていない方向の少し遠くを確かめたい", perception.sequence))
        return True

    def reconsider_look(self, perception, operations):
        """One fresh viewpoint opportunity at a still unresolved motion pose.

        Normal observations/coverage remain intact. A read-only route refusal
        or a declined speculative page can motivate renewed observation, but
        neither is a grant, and repeated identical samples cannot reopen it.
        """
        if "LOOK" not in operations or not look_targets(perception):
            return False
        self.observe_look(perception, operations)
        if self.available_looks(perception) or self._look_reopened:
            return False
        self._look_reopened = True
        self._look_sampled.clear()
        return self.observe_look(perception, operations)

    def observe_unexamined_area(self, body_epoch, sequence, unexamined):
        interest = body_epoch, bool(unexamined)
        if not self.frontier or interest == self._frontier_interest:
            return
        self._frontier_interest = interest
        # An interest can survive without a single current LOOK or MOVE binding.
        self.replace(Goal(AREA_GOAL, AREA_STRENGTH if unexamined else 0.0,
                          "未知の場所を確かめたい", sequence))

    @staticmethod
    def _home_scope(frame):
        scopes = {item.scope for item in (frame.current_home, frame.observed_objects,
            frame.look_focus, frame.agro, frame.shelter_geometry, frame.route_obstruction)
                  if item is not None} | {cell.key[:2] for cell in frame.environment_cells}
        if frame.terrain_readback is not None:
            scopes.add(frame.terrain_readback.key[:2])
        return next(iter(scopes)) if len(scopes) == 1 else None

    def return_anchor(self, perception):
        """A remembered position in this body's World, never a MOVE grant."""
        frame, anchor = perception.body_frame, self._home_anchor
        if frame is None or anchor is None:
            return None
        scope = self._home_scope(frame)
        return anchor[2] if (perception.body_epoch, scope) == anchor[:2] else None

    def observe_walk(self, perception, operations):
        home = home_destination(perception) if "MOVE" in operations else None
        frame = perception.body_frame
        scope = None
        if frame is not None:
            current = frame.current_home
            scope = self._home_scope(frame)
            epoch = perception.body_epoch
            if self._home_anchor is not None and (self._home_anchor[0] != epoch
                    or scope is not None and self._home_anchor[1] != scope):
                self._home_anchor = None
            if scope is not None and (current is not None or home is not None):
                anchor = home.cell if home is not None else current.cell
                self._home_anchor = epoch, scope, anchor
        # A successful earlier sleep identifies a desirable destination, not
        # a currently usable bed or route. Unloaded/absent observations do
        # not erase the location, and they confer no physical authority.
        anchor = home.cell if home is not None else (
            self._home_anchor[2] if self._home_anchor is not None else None)
        position = self._work_position(frame) if frame is not None else None
        # The existing fixed HOME arrival requires the exact observed cell,
        # as WalkDestination.reached and the Native home arrival predicate do.
        wanted = (anchor is not None and anchor != position and "MOVE" in operations
                  and perception.get("Daylight").state.value == 0)
        selected = (perception.body_epoch, anchor) if wanted else None
        home_changed = selected != self._home_offer
        if home_changed:
            self._home_offer = selected
            self.replace(Goal(HOME_GOAL, 0.25 if wanted else 0.0,
                              "以前眠れた場所へ戻りたい" if wanted else "", perception.sequence))
        binding = home.cell if wanted and home is not None else None
        home_changed |= binding != self._home_binding
        self._home_binding = binding
        if self.frontier:
            return home_changed
        frame = perception.body_frame
        view = frame.walk if frame is not None and "MOVE" in operations else None
        source = move_target(perception) if view is not None else None
        offer = (perception.body_epoch, source, view) if source is not None else None
        if offer == self._walk_offer:
            return home_changed
        self._walk_offer = offer
        if view is None and "MOVE" in operations and adjacent_target(perception) is not None:
            # A current legacy grant still uses its old Schema, even if the
            # StepOpen meter did not change when the Body offer was retired.
            self.observe(perception.get("StepOpen"))
            return True
        described = view
        if view is not None and view.destination is not None and view.destination.target != source:
            # Describe the actual selected ordinary destination, never an
            # unrelated primary HOME/subject from the same Body grant.
            ordinary = walk_destination(perception, source)
            described = replace(view, observed_source=None, observed_kind=None, destination=ordinary)
        self.replace(Goal(
            STEP_GOAL, WALK_STRENGTH if offer else 0.0,
            described.description if offer else "", perception.sequence,
        ))
        return True

    def observe_food_reserve(self, perception, wanted):
        if wanted == self._food_reserve:
            return False
        self._food_reserve = wanted
        self.replace(Goal(
            FOOD_RESERVE_GOAL, 0.10 if wanted else 0.0,
            "後で食べられるものを備えたい" if wanted else "", perception.sequence,
        ))
        return wanted

    def usable_approach(self, perception, operations):
        if "MOVE" not in operations or self._approach_epoch != perception.body_epoch:
            return None
        return next(iter(self.usable_approaches(perception, operations)), None)

    def usable_approaches(self, perception, operations, *, current=None):
        if "MOVE" not in operations or self._approach_epoch != perception.body_epoch:
            return ()
        if current is None:
            current = approach_openings(perception, self.danger_override(perception.body_frame))
        return tuple(opening for opening in current
                     if opening.place.kind != "item" and opening.place.subject not in self._approached
                     and (opening.place.source != "look" or "LOOK" in operations))

    def observe_approach(self, perception, operations):
        if self._approach_epoch != perception.body_epoch:
            self._approach_epoch = perception.body_epoch
            self._approached.clear()
        current = approach_openings(perception, self.danger_override(perception.body_frame)) if "MOVE" in operations else ()
        for row in current:
            if row.place.subject in self._approached:
                remember_recent(self._approached, row.place.subject, None, 256)
        openings = self.usable_approaches(perception, operations, current=current)
        opening = next(iter(openings), None)
        # Live binding geometry is evidence for MOVE, not a new intention.
        # Compare all usable incarnations, not just the changing primary.
        identities = frozenset((row.body_epoch, row.place.subject, row.place.kind)
                               for row in openings)
        added = identities - self._approach_identities
        self._approach_identities = identities
        if opening != self._approach:
            self._approach = opening
            self.replace(Goal(
                APPROACH_GOAL, WALK_STRENGTH if opening else 0.0,
                f"観測した {opening.place.kind} のそばで、もう少し確かめたい" if opening else "",
                perception.sequence, approach=opening,
            ))
        return bool(added)

    def finish_approach(self, opening, perception, operations):
        if opening.body_epoch == self._approach_epoch == perception.body_epoch:
            remember_recent(self._approached, opening.place.subject, None, 256)
            self.observe_approach(perception, operations)

    def observe_idle(self, frame, body_epoch, operations, *, ready, busy=False):
        if not (frame.percepts or frame.body_change or frame.damage):
            return False
        scope = (body_epoch, frame.observed_objects.scope if frame.observed_objects is not None else
                 self._idle_scope[1] if self._idle_scope and self._idle_scope[0] == body_epoch else None)
        if scope != self._idle_scope:
            if (self._idle_scope is None or self._idle_scope[0] != body_epoch
                    or self._idle_scope[1] is not None):
                self._idle_seen.clear()
            self._idle_scope = scope
        landmarks = idle_landmarks(frame, operations, danger=self.danger_override(frame),
                                   body_epoch=body_epoch) if ready else ()
        # A selected body action temporarily excludes IMAGINE from Context;
        # it does not disprove the still-observed opening. Do not consume a
        # new kind while working, and still revoke genuine invalid evidence.
        novel = None if busy else next(
            (row for row in landmarks if row.kind not in self._idle_seen), None,
        )
        for kind in dict.fromkeys(row.kind for row in landmarks):
            if kind in self._idle_seen:
                remember_recent(self._idle_seen, kind, None, 256)
        if novel is not None:
            # One opening per real new view. Two kinds in the same snapshot
            # cannot create a second decision just by resampling that view.
            for kind in dict.fromkeys(row.kind for row in landmarks):
                remember_recent(self._idle_seen, kind, None, 256)
            self._idle_landmark = novel
            self.replace(Goal(
                IMAGINE_GOAL, IMAGINE_STRENGTH, f"観測した {novel.label} の別の可能性を想像したい",
                frame.sequence, idle_landmark=novel,
            ))
            return True
        if self._idle_landmark is not None and self._idle_landmark not in landmarks:
            self._idle_landmark = None
            self.replace(Goal(IMAGINE_GOAL, 0, "", frame.sequence))
        return False

    def offer_inspection(self, inspection, strength, sequence):
        # One proposal per native step grant; repeated samples cannot create a new one.
        step = inspection.anchor.target
        if self._last_inspection_step == step:
            return False
        self._last_inspection_step = step
        name = inspection.anchor.block.block
        self.replace(Goal(
            VERIFY_GOAL, strength, f"一歩進んで{name}の周辺を確かめたい",
            sequence, inspection=inspection,
        ))
        return True

    def offer_action_experiment(self, experiment, strength, sequence):
        if strength <= 0:
            return False
        self.replace(Goal(
            EXPERIMENT_GOAL, min(strength, 0.2), "実際の行動の観測で仮説を確かめたい",
            sequence, experiment=experiment,
        ))
        return True

    def offer_requirement(self, target, option, parent, sequence, prior=None):
        # A single purposeful next condition, not a scheduled chain. Every
        # admissible requirement uses the existing Goal store and ordinary L1.
        if target.goal_id != parent.goal_id or option.scope is None:
            return False
        if prior is not None and (prior.requirement, prior.requirement_parent) == (option, target):
            return False
        if prior is not None:
            self.replace(replace(prior, strength=0.0, sequence=sequence))
        tag = sha256(target.goal_id.encode()).hexdigest()[:10]
        self.replace(Goal(
            f"acquisition:REQUIRE:{option.item}:{option.minimum}:{tag}",
            parent.strength * 0.8,
            f"{option.rule.product}を得るために{option.item}を{option.minimum}個確保したい",
            sequence, requirement=option, requirement_parent=target,
        ))
        return True

    def reopen_target_need(self, target, body_epoch, sequence):
        # Completion of a witnessed ingredient is meaningful progress, not
        # a timer or replay of the old missing-target episode.
        episode = self.target_need(target)
        if episode is not None and episode.body_epoch == body_epoch and episode.strength:
            self._target_needs[target] = NeedEpisode(body_epoch, sequence, episode.strength)
            return True
        return False

    def observe_target_need(self, target, status, goal, body_epoch, sequence):
        episode = self.target_need(target)
        if episode is not None and episode.body_epoch != body_epoch:
            del self._target_needs[target]
            episode = None
        if goal is None or goal.goal_id != target.goal_id or status is TargetMatch.AVAILABLE:
            self._target_needs.pop(target, None)
            return False
        # One absolute strength update per Goal/target type, counting only confirmed shortage.
        # UNKNOWN / BUSY withdraws the offer but neither ends nor restarts the episode.
        strength = goal.strength if status is TargetMatch.MISSING else 0.0
        if episode is None:
            if strength:
                self._target_needs[target] = NeedEpisode(body_epoch, sequence, strength)
            return bool(strength)
        if strength != episode.strength:
            self._target_needs[target] = replace(episode, strength=strength)
        return bool(strength and not episode.strength and not episode.attempted)

    def target_need(self, target):
        return self._target_needs.get(target)

    def finish_target_need(self, target, body_epoch, opening):
        episode = self.target_need(target)
        if episode is not None and (episode.body_epoch, episode.opening_sequence) == (
            body_epoch, opening,
        ):
            self._target_needs[target] = replace(episode, attempted=True)

    def _observe_cell_change(self, frame):
        if frame.body_change is not None:
            self._last_sampled_cell = None
        previous = self._last_sampled_cell
        for cell in frame.environment_cells:
            if previous is not None and previous[0].key == cell.key and previous[0].kind != cell.kind:
                self._last_sampled_cell = None
                self.replace(Goal(
                    CHANGE_GOAL, 0.1, f"余裕があれば、観測した {_FEATURE_LABELS.get(previous[0].kind, previous[0].kind)} の変化を確かめたい",
                    frame.sequence, observed_change=EnvironmentChange(
                        previous[1], previous[0].kind, cell,
                    ),
                ))
            if cell.kind != "air":
                self._last_sampled_cell = (cell, frame.sequence)

    def observe_activity(self, frame):
        if not frame.percepts and frame.body_change is None:
            return
        # Advisory wants use actual local plant/material evidence. They do not
        # grant destructive or reproductive execution on an arbitrary block.
        objects, cells = frame.observed_objects, frame.environment_cells
        scope = objects.scope if objects is not None else cells[0].key[:2] if cells else None
        seen = {cell.key: {cell.kind} for cell in cells}
        # The legacy EnvironmentCell protocol explicitly attests the biological
        # feature category, not arbitrary non-air. Arbitrary crop kinds come
        # from exact current registry-backed object observations below.
        growing = {(cell.key, cell.kind) for cell in cells if cell.kind == "flower"}
        removable = set()
        if objects is not None:
            dig_refs = {ref for operation, ref in frame.gather_offers if operation == "DIG"}
            offered = {kind for ref, kind in (frame.gather_kinds or ())
                       if ref in dig_refs and ref not in frame.terrain_dig_refs}
            for block in objects.blocks:
                cell = (*objects.scope, *block.key[:3])
                seen.setdefault(cell, set()).add(block.block)
                if block.block in _SEED_PLANTS or block.block in _CROP_BLOCKS:
                    growing.add((cell, block.block))
                if block.block in offered or block.block in _RECIPE_INPUTS and block.block not in FIXTURE_PRODUCTS:
                    removable.add((cell, block.block))
        for goal_id, opportunities, strength, verb in (
            (REPRODUCTION_GOAL, growing, 0.1, "増やしたい"),
            (DESTRUCTION_GOAL, removable, 0.05, "取り除きたい"),
        ):
            previous = self._activity_advisories.get(goal_id)
            valid = {entry for entry in opportunities if seen[entry[0]] == {entry[1]}}
            if previous in valid and frame.body_change is None:
                continue
            if previous is not None:
                cell, kind = previous
                readback = seen.get(cell, ())
                replaced = len(readback) == 1 and kind not in readback
                lost_scope = frame.body_change is not None or scope not in (None, cell[:2])
                if replaced or lost_scope:
                    self._activity_advisories.pop(goal_id)
                    self.replace(Goal(goal_id, 0.0, "", frame.sequence, advisory=True))
                elif not any(item[1] == kind for item in valid):
                    # Unobserved is not a replacement. A new kind does not
                    # erase the original positive advisory basis.
                    continue
                else:
                    valid = {item for item in valid if item[1] == kind}
            present = min(valid, default=None)
            if present is not None:
                self._activity_advisories[goal_id] = present
                self.replace(Goal(goal_id, strength, f"観測した {present[1]} を{verb}", frame.sequence,
                                  advisory=True))

    @staticmethod
    def _novelty_key(goal):
        if goal is None:
            return None
        if goal.observed_kind is not None:
            return True, goal.observed_kind
        if goal.observed_block is not None:
            return False, goal.observed_block.block.kind
        if goal.observed_feature is not None:
            return False, goal.observed_feature.kind
        if goal.observed_look is not None:
            subject = goal.observed_look.subject
            if isinstance(subject, LookEntity):
                return True, subject.kind
            return False, _look_novelty(subject)
        return None

    def mark_novelty(self, goal):
        key = self._novelty_key(goal)
        if key is not None:
            entity, kind = key
            marks = self._entity_novelty if entity else self._feature_novelty
            if kind in marks:
                marks[kind] = True

    def finish_novelty(self, sequence, *, considered=True):
        current = self._novelty
        if current is not None and current.sequence == sequence:
            # Expired evidence closes only this opening. A new positive view
            # may feature its unconsidered type again; valid L1 answers or
            # actual QUESTION completion separately acknowledge novelty.
            if considered:
                self.mark_novelty(current)
            self._novelty = None

    def _publish_novelty(self, goal):
        self._novelty = goal
        self.replace(goal)

    def _novelty_present(self, frame):
        current = self._novelty
        if current is None:
            return False
        # Unrelated speech/damage is not a replacement of the body view.
        if frame.body_change is None and current.interest_present(frame):
            return True
        self.finish_novelty(current.sequence, considered=False)
        return False

    def observe_surroundings(self, frame):
        self._observe_cell_change(frame)
        sample = frame.look_focus
        if frame.body_change is not None:
            self._pending_look_sample = None
        elif (sample is not None and sample.witness is not None
                and frame.native_probe == sample.witness[:-7] + ":after:0"):
            self._pending_look_sample = frame
        if frame.percepts or frame.body_change:
            objects = frame.observed_objects
            quantities = {s.subject: s.value for s in frame.percepts if s.type == "Inventory"}
            materials = observed_materials(frame)
            stock = {name: amount for name, amount in quantities.items()
                     if name in materials and amount is not None}
            material = objects is not None and (
                any(observed_resource(row.block) in materials
                    and quantities.get(observed_resource(row.block)) in (None, 0)
                    and (row.block in _RECIPE_INPUTS or row.block in _SEED_PLANTS
                         or any(row.block == item for rule in frame.production_rules
                                for item, _ in rule.ingredients))
                    for row in objects.blocks)
                or any(row.item is not None and quantities.get(row.item) in (None, 0)
                       for row in objects.drops)
            )
            # A current positive Body offer can remain useful even if a
            # corresponding quantity is already carried. Self ranks the want.
            offered = any(ref not in frame.terrain_dig_refs for _, ref in frame.gather_offers)
            # An actual offered interaction remains authoritative when stock
            # was already held; an omitted offer proves neither loss nor gain.
            if frame.body_change:
                self._gather_stock = {}
            replenished = any(amount > 0 and amount > self._gather_stock.get(name, 0)
                              for name, amount in stock.items())
            self._gather_stock.update(stock)
            gathering = self._local_work(
                GATHER_GOAL, frame, material or offered,
                scope=self._work_scope(frame), finished=replenished,
            )
            # Gather binding changes already notify Context independently.
            self._work_motive(GATHER_GOAL, frame, GATHER_GOAL,
                              "使える材料を確保したい", 0.3, gathering, None)
        self._observe_survival(frame)
        # Act only on accepted body views. An ordinary transition of this
        # one opening, not a resample or DEFER, can expose another kind.
        if not frame.percepts and frame.body_change is None:
            return
        features = frame.environment_features or ()
        kinds, terrain = self._entity_novelty, self._feature_novelty
        first_kinds = tuple(kind for kind in frame.observed_entity_kinds if kind not in kinds)
        first_features = {row.kind for row in features} - terrain.keys()
        objects = frame.observed_objects
        blocks = tuple(row for row in objects.blocks if row.kind.startswith("block:") or row.kind == "seed_plant") if objects else ()
        new_blocks = tuple(row for row in blocks if row.kind not in terrain)
        # Keep current observed kinds together. An old retired key is uncertain
        # to this volatile novelty view, not forgotten durable knowledge.
        for kind in frame.observed_entity_kinds:
            remember_recent(kinds, kind, kinds.get(kind, False), 256)
        for kind in dict.fromkeys((*tuple(row.kind for row in features), *tuple(row.kind for row in blocks))):
            remember_recent(terrain, kind, terrain.get(kind, False), 256)
        pending = self._novelty_present(frame)
        fresh = next((
            kind for kind in (first_kinds if pending else frame.observed_entity_kinds)
            if kinds.get(kind) is False
        ), None)
        if fresh is not None:
            self._publish_novelty(Goal(
                CURIOSITY_GOAL, 0.1, f"余裕があれば、近くで観測した {fresh} を確かめたい",
                frame.sequence,
                observed_kind=fresh,
            ))
        else:
            feature = min(
                (row for row in features if not terrain[row.kind]
                 and (not pending or row.kind in first_features)),
                key=lambda row: row.distance, default=None,
            )
            if feature is not None:
                self._publish_novelty(Goal(
                    CURIOSITY_GOAL, 0.1,
                    f"余裕があれば、近くで観測した{_FEATURE_LABELS[feature.kind]}を確かめたい",
                    frame.sequence, observed_feature=feature,
                ))
            elif (block := next((row for row in (new_blocks if pending else blocks)
                                if terrain.get(row.kind) is False), None)) is not None:
                self._publish_novelty(Goal(
                    CURIOSITY_GOAL, 0.1, f"余裕があれば、観測した {block.block} を確かめたい",
                    frame.sequence, observed_block=IdleLandmark(objects.scope, block),
                ))

    def observe_completed_look(self, perception, ref, after, prior):
        frame, current = self._pending_look_sample, perception.body_frame
        if (frame is None or current is None or frame.sequence != after
                or frame.native_probe != f"{ref.request_id}:after:0"
                or frame.look_focus.witness != f"{ref.request_id}:before"):
            return
        self._pending_look_sample = None
        if ((frame.self_id, frame.session_id) != (ref.self_id, ref.session_id)
                or (ref.self_id, ref.session_id) != (perception.self_id, perception.session_id)
                or not perception.body_available or frame.sequence < perception.body_since
                or (self.danger_override(current) == 1 if current.nearby_subjects is not None
                    else perception.get("Threat").state.value == 1)
                or prior is not None and prior.sequence >= frame.sequence):
            return
        sample = frame.look_focus
        # Only feature a still-valid subject from this correlated LOOK.
        # Other sample members remain unknown-to-Schema until reobserved;
        # don't manufacture a new distant observation from an old sample.
        kinds, terrain = self._entity_novelty, self._feature_novelty
        normal = {f.kind for f in frame.environment_features or ()}
        if frame.observed_objects is not None:
            normal.update(_block_novelty(row.block) for row in frame.observed_objects.blocks)
        offered = (
            [(row, True, row.kind, row.kind) for row in sample.entities
             if not kinds.get(row.kind)]
            + [(row, False, key, _FEATURE_LABELS.get(key, row.block))
               for row in sample.terrain if (key := _look_novelty(row)) is not None
               and key not in normal and not terrain.get(key)]
        )
        current_key = self._novelty_key(self._novelty)
        for subject, entity, kind, label in offered:
            evidence = LookInterest(sample.scope, frame.sequence, subject, sample.origin)
            if (entity, kind) != current_key and evidence.present(current):
                marks = kinds if entity else terrain
                remember_recent(marks, kind, marks.get(kind, False), 256)
                self._publish_novelty(Goal(
                    CURIOSITY_GOAL, 0.1, f"余裕があれば、LOOKで観測した {label} を確かめたい",
                    frame.sequence, observed_look=evidence,
                ))
                return

    def _survival_goal(self, goal_id, strength, description, sequence, *, advisory=False, crisis=False):
        # Suppress repeated emission on identical samples; this is not the Goal store.
        previous = self._survival_outputs.get(goal_id)
        current = (strength, description, advisory, crisis) if strength else None
        if previous == current:
            return
        if current is None:
            self._survival_outputs.pop(goal_id)
        else:
            self._survival_outputs[goal_id] = current
        self.replace(Goal(goal_id, strength, description, sequence, advisory=advisory, crisis=crisis))
        self.survival_changed_on = sequence

    @property
    def observed_threat(self):
        return THREAT_GOAL in self._survival_outputs

    def danger_override(self, frame):
        return self.danger_status if frame is not None and frame.nearby_subjects is not None else _LEGACY_THREAT

    @staticmethod
    def _danger_strength(value, imminent):
        # One strongest band, preserving the relative comparison within it.
        return round(.9 + .1 * value, 3) if imminent else value

    def _assess_danger(self, frame, facts):
        """Shared current appraisal supplies evidence, not action authority."""
        update = self.appraisal.observe(frame, facts)
        self.danger_status, self.danger_subjects = update.danger_status, update.danger_subjects
        if update.changed and (frame.nearby_subjects is not None or frame.damage is not None
                               or frame.attack_cue is not None):
            self.appraisal_changed_on = frame.sequence
        if frame.damage is not None:
            self._survival_goal(THREAT_GOAL, self._danger_strength(.95, update.imminent),
                                "ダメージを受けた。危険を避けたい", frame.sequence, crisis=update.imminent)
        elif (frame.nearby_subjects is not None or (frame.attack_cue is not None
                and frame.attack_cue.signal == "INCOMING_OBJECT" and update.changed)):
            if update.danger_status == 1:
                self._survival_goal(THREAT_GOAL, self._danger_strength(update.pressure or 0, update.imminent),
                                    "切迫する危険源から距離を取りたい" if update.imminent else
                                    "観測した危険源から距離を取りたい", frame.sequence,
                                    crisis=update.imminent)
            elif update.danger_status == 0:
                self._survival_goal(THREAT_GOAL, 0, "", frame.sequence)
            elif (previous := self._survival_outputs.get(THREAT_GOAL)) is not None:
                # UNKNOWN isn't safety. Preserve the existing survival
                # concern, but not as a bound danger or ordinary Goal seat.
                self._survival_goal(THREAT_GOAL, previous[0], "危険の現在位置はまだ不明", frame.sequence,
                                    advisory=True)
        elif facts and self.danger_status in (0, 1):
            # Legacy Body without typed subject sample keeps the old contract.
            self._survival_goal(THREAT_GOAL, self._danger_strength(.95, update.imminent) if self.danger_status else 0,
                                "危険を避けたい", frame.sequence, crisis=update.imminent)
        self._update_combat_motive(update, frame, facts)

    def refresh_combat_motive(self, frame):
        """Reconsider the same current motive after separately verified exchange evidence."""
        if frame is not None and frame.percepts and frame.body_change != "DIED":
            self._update_combat_motive(
                self.appraisal.current_response(), frame,
                {row.type: row.value for row in frame.percepts if row.subject == "self"},
            )

    def _update_combat_motive(self, update, frame, facts):
        # Separate motives, not assessments: a witnessed danger supplies
        # both possible purposes. Soul remains ordinary L1 context.
        if self.appraisal.incoming_only():
            self._survival_goal(COMBAT_GOAL, 0, "", frame.sequence)
        elif update.danger_status == 1 and (frame.nearby_subjects is not None or frame.damage is not None or facts):
            pressure = update.pressure or .95
            rows = tuple(r for r in self.appraisal.view() if r.get("current") == "OBSERVED"
                         and r.get("danger") in ("OBSERVED_HARM", "KNOWN_DANGER"))
            health = facts.get("BodyHealth", next((r.get("current_hp") for r in rows
                                                   if r.get("current_hp") is not None), None))
            strength = pressure * (.65 + .35 * health / LIMITS["BodyHealth"]) if health is not None else pressure * .8
            # Relative exchange experience is evidence for competing desire,
            # never a physical veto; uncertain comparisons stay neutral.
            evidence = tuple(r["combat_confidence"] * (1 if r["combat"] == "FAVORABLE" else -1)
                             for r in rows if r.get("combat") in ("FAVORABLE", "UNFAVORABLE")
                             and r.get("combat_confidence", 0))
            comparison = min(evidence, default=0)  # a known adverse threat isn't neutralized by an unknown one
            strength = round(max(.1, min(1., strength * (1 + .12 * comparison))), 2)
            self._survival_goal(COMBAT_GOAL, self._danger_strength(strength, update.imminent),
                                "切迫する危険源に対峙し、危険を解消したい" if update.imminent else
                                "観測した危険源に対峙し、危険を解消したい",
                                frame.sequence, crisis=update.imminent)
        elif update.danger_status == 0:
            self._survival_goal(COMBAT_GOAL, 0, "", frame.sequence)
        elif update.danger_status is None and (previous := self._survival_outputs.get(COMBAT_GOAL)) is not None:
            self._survival_goal(COMBAT_GOAL, previous[0], "危険源の現在位置はまだ不明", frame.sequence,
                                advisory=True)

    def _observe_survival(self, frame):
        facts = {row.type: row.value for row in frame.percepts if row.subject == "self"}
        sequence = frame.sequence
        if frame.body_change is not None:
            self._sleep_injury_opportunity = 0.0
            self.danger_status = None
            self.danger_subjects = ()
            self.appraisal.reset()
            self.appraisal_changed_on = None
            for goal_id in SURVIVAL_GOALS:
                self._survival_goal(goal_id, 0, "", sequence)
            if frame.body_change == "DIED":
                self.fatigue.observe(frame, facts)
                return
        self._assess_danger(frame, facts)
        if frame.nearby_subjects is not None:
            facts["Threat"] = self.danger_status
        self.fatigue.observe(frame, facts)
        if not facts:
            return

        if facts.get("BodyInWater") == 0 or facts.get("BodySubmerged") == 0:
            self._survival_goal(BREATHING_GOAL, 0, "", sequence)
        elif facts.get("BodyInWater") == facts.get("BodySubmerged") == 1:
            pressure = breathing_pressure(facts.get("BodyOxygen"))
            if pressure is not None:
                self._survival_goal(
                    BREATHING_GOAL, pressure, "息を継げる場所に浮上したい",
                    sequence, crisis=pressure == 1.0,
                )

        rest, sleep = self.fatigue.pressure()
        self._survival_goal(REST_GOAL, rest, "動いて空腹も増した。少し休みたい", sequence)
        # Preserve the C DEV recovery-in-bed opportunity as a separate, observed
        # body cue. A reachable bed or clock by itself does not create a need.
        if "Sleeping" in facts:
            injury = meter_pressure("BodyHealth", facts.get("BodyHealth"))
            if facts["Sleeping"] == 1 or any(facts.get(f"Bed{axis}") is None for axis in "XYZ"):
                self._sleep_injury_opportunity = 0.0
            elif injury is not None:
                self._sleep_injury_opportunity = injury
        self._survival_goal(
            SLEEP_GOAL, max(sleep, self._sleep_injury_opportunity),
            "夜に使えるベッドで休みたい", sequence,
        )

    def observe(self, observation):
        state = observation.state
        if state.subject != "self":
            return
        key, description = self.rules[state.type]
        if state.type in ("DropDirtSlot", "DropPressure"):
            self.replace(Goal(
                key, 0.2 if (state.value == 1 if state.type == "DropPressure" else valid_drop_slot(state.value)) else 0.0,
                description, observation.frame.sequence,
            ))
            return
        if state.type == "StepOpen":
            if self.frontier or observation.frame.walk is not None:
                return  # The current Body offer drives ordinary exploration instead.
            strength = 0.2 if state.value == 1 else 0.0
            if state.value == 1 and any(
                item.type == "StepBack" and item.value == 1 for item in observation.frame.percepts
            ):
                description = "さっき通った隣の足場へ一歩出て確かめたい"
            self.replace(Goal(key, strength, description, observation.frame.sequence))
            return
        if state.value is None:
            return
        strength = (
            float(state.value < 5) if state.type == "ReturnMargin"
            else meter_pressure(state.type, state.value)
        )
        self.replace(Goal(key, strength, description, observation.frame.sequence))

    def observe_speech(self, frame, notify):
        for speech in frame.speech:
            if speech.speaker == frame.self_id or speech.route is None:
                continue
            # Minimal detector only: no text is interpreted as an instruction or identity.
            question = speech.text.rstrip().endswith(("?", "？"))
            label = "質問への応答を検討" if question else "発話への応答を検討"
            binding = SpeechBinding(frame.session_id, speech)
            key = CHAT_GOAL
            if self.talk_enabled and speech.speaker is not None:
                audience = Audience("INDIVIDUAL", (speech.speaker,),
                                    (speech.display_name,) if speech.display_name else ())
                target = TalkTarget(Topic.observed(speech.words), audience, speech.route)
                binding = SpeechBinding(frame.session_id, speech, target)
                key = target.key(speech.sequence)
            strength = 0.5 if question else 0.3
            if binding.talk is not None:
                strength = self.talk_strength(binding, strength)
            self.replace(Goal(key, strength, label, frame.sequence, binding))
            notify()


@dataclass(frozen=True)
class Skill:
    skill_id: str
    operation: str
    meter: str
    target: str
    version: int = 1
    profile: str = "DIRECT"

    def evidence_fields(self):
        """Result witnesses are independent of the Goal's selection premises."""
        if self.operation in CREATE_GOALS:
            return creation_evidence_fields(self.operation, self.target)
        if (self.operation, self.meter) in (("ATTACK", "Mob"), ("BRACE", "DefenseAvailable")):
            return ()
        if self.operation in ("DIG", "ACQUIRE", "LOOK", *EQUIPMENT_OPERATIONS, *AGRO_OPERATIONS, *MENU_OPERATIONS):
            return ()
        if self.operation == "SWIM":
            return (("BodySubmerged","self"),("BodyInWater","self"),("WaterGrounded","self"),("WaterEscape","self"),("BodyOxygen","self"))
        if self.operation == "MOVE" and self.meter == "StepOpen":
            return (("AtStep", "self"), ("StepTarget", "self"), ("StepOpen", "self"))
        return {
            "EAT": ((self.meter, "self"), ("Inventory", self.target)),
            "REST": ((self.meter, "self"), ("Stationary", "self")),
            "SLEEP": SLEEP_FIELDS,
            "DROP": drop_fields(self.target),
            "BRACE": (("Threat", "self"),),
            "MOVE": (("AtShelter", "self"),),
            "ATTACK": (
                ("HostileEntity", "self"),
                ("HostileSeenSince", "self"),
                ("HostileInReach", "self"),
            ),
        }[self.operation]


# A normal EAT binds an observed food name. Retain the historical exported
# singleton only for old direct callers; the ordinary candidate pipeline
# never selects that singleton as a default.
_EAT_TEMPLATE = Skill("EAT", "EAT", "BodyHunger", "Food")
EAT = replace(_EAT_TEMPLATE, target="bread")
FOOD = replace(_EAT_TEMPLATE, skill_id="EAT_FOOD", profile="ROUTINE")
FOOD_NEED = TargetNeed(Schema.rules["BodyHunger"][0], NeedTargetType.FOOD)
RESERVE_FOOD_NEED = TargetNeed(FOOD_RESERVE_GOAL, NeedTargetType.FOOD, minimum=FOOD_CARRY_RESERVE)
FOOD_NEEDS = (FOOD_NEED, RESERVE_FOOD_NEED)
FOOD_NEED_GOALS = frozenset(target.goal_id for target in FOOD_NEEDS)
BRACE = Skill("BRACE", "BRACE", "Threat", "self")  # Legacy abstract mock Body contract.
DEFENSE_BRACE = Skill("BRACE", "BRACE", "DefenseAvailable", "self")
SKILLS = (
    _EAT_TEMPLATE,
    Skill("REST", "REST", "BodyHealth", "self"),
    Skill("MOVE", "MOVE", "ReturnMargin", "shelter"),
)


def attack_skill(target, *, mob=False):
    return Skill("ATTACK", "ATTACK", "Mob" if mob else "HostileEntity", target)


def effect_context(frame, cell):
    objects = frame.observed_objects
    neighbors = tuple(sorted({(b.key[:3], b.block) for b in objects.current_blocks
                              if b.key[:3] != cell and sum(abs(a-c) for a,c in zip(b.key[:3], cell, strict=True)) <= 2})) if objects is not None else ()
    return EffectContext(Schema._work_position(frame),
                         frame.equipment.slots if frame.equipment is not None else None,
                         neighbors)


def terrain_effect_offer(frame, operation, target, scope, cell):
    """Positive typed before state for an already offered ordinary edit.

    DIG's opaque target does not reveal a coordinate. The caller supplies a
    cell from its exact independently correlated terminal or a previously
    correlated stable ref; current observed block and offer must still agree.
    """
    if frame is None or frame.body_change is not None:
        return None
    if operation == "DIG":
        kind = dict(frame.gather_kinds or ()).get(target)
        objects = frame.observed_objects
        if (kind is not None and (operation, target) in frame.gather_offers
                and objects is not None and objects.scope == scope
                and any(block.key[:3] == cell and block.block == kind for block in objects.current_blocks)):
            return kind, "air"
    if operation == "PLACE" and placement_cell(target) == (scope, cell):
        kind = placement_product(target)
        if kind is not None and State("PlaceCell", 0, target) in frame.percepts:
            return "air", kind
    return None


@dataclass(frozen=True)
class Candidate:
    skill: Skill
    goal_id: str
    score: float
    speech: SpeechBinding | None = None
    question_opening: int | None = None
    question_depth: QuestionDepth | None = None
    missing_target: TargetNeed | None = None
    inspection: Inspection | None = None
    approach: ApproachOpening | None = None
    frontier: FrontierAttempt | None = None
    frontier_revisit: bool = False
    interruption_target: ResumeTarget | None = None
    resuming: bool = False
    action_motive: str | None = None
    observed_target_kind: str | None = None
    hunt_scope: tuple | None = None
    historical_bed_match: bool = False
    retreat_heading: tuple[int, int] | None = None
    retreat_scope: tuple | None = None  # Internal current body/world and exact danger incarnation.
    retreat_vector: tuple[float, float] | None = None  # Exact admitted direction, not UI heading.
    frontier_reviewed: bool = False
    experiment: ActionExperiment | None = None
    look_direction: str | None = None
    descent: WalkDestination | None = None
    descent_scope: tuple | None = None
    assessment: ActionAssessment | None = None
    motive_refs: tuple[str, ...] = ()  # Other independently eligible motives for the same action.
    effect_reversal: bool = False  # Learned ranking, never an execution restriction.
    local_step: FrontierAttempt | None = None  # Exact current waypoint evidence, not a horizon.
    move_intent: MoveIntentDirection | None = None
    move_intent_scope: tuple | None = None
    move_intent_origin: tuple | None = None
    move_intent_danger: tuple | None = None  # admission-time danger identity, not a rendered rank

    @property
    def hunt_subject(self):
        if self.skill.profile != "AUTOMATIC" or self.goal_id not in {HUNGER_GOAL, FOOD_RESERVE_GOAL}:
            return None
        if self.approach is not None and self.approach.place.kind != "item":
            subject = self.approach.place.subject
            return f"{subject.entity_id}:{subject.born_seq}"
        if self.skill.operation == "ATTACK" and self.skill.meter == "Mob":
            return self.skill.target
        return None

    @property
    def optional_depth(self):
        return self.question_depth in (QuestionDepth.MID, QuestionDepth.HIGH)

    def same_retreat_direction(self, other):
        """A renewed cardinal lane must stay in the *selected* world-direction sector."""
        if self.retreat_heading is None or other.retreat_heading is None:
            return False
        x, z = self.retreat_heading
        dx, dz = other.retreat_heading
        # The four orthogonal Body lanes divide the compass into sectors.
        # Strict boundary avoids silently picking an orthogonal/ambiguous
        # replacement when Body yaw changes between selection and admission.
        return x * dx + z * dz > abs(x * dz - z * dx)

    def same_retry_target(self, stale):
        if self.move_intent is not None or stale.move_intent is not None:
            # The selected unknown direction is not a certified walking grant.
            return (self.move_intent is not None and self.move_intent == stale.move_intent
                    and self.move_intent_scope == stale.move_intent_scope
                    and self.move_intent_origin == stale.move_intent_origin
                    and self.move_intent_danger == stale.move_intent_danger
                    and self.retreat_scope == stale.retreat_scope)
        if self.descent is not None or stale.descent is not None:
            return (self.descent is not None and stale.descent is not None
                    and (self.descent.cell, self.descent.drop_height, self.descent_scope)
                    == (stale.descent.cell, stale.descent.drop_height, stale.descent_scope))
        if self.retreat_heading is not None and stale.retreat_heading is not None:
            return self.retreat_scope == stale.retreat_scope and self.same_retreat_direction(stale)
        # A new perception sequence alone must not retry the same animal or place.
        if self.hunt_subject is not None and stale.hunt_subject is not None:
            return self.hunt_subject == stale.hunt_subject and self.hunt_scope == stale.hunt_scope
        if ((self.approach is not None and self.approach.place.subject is not None)
                or (stale.approach is not None and stale.approach.place.subject is not None)):
            # A fixed coordinate is not an incarnation. In particular, do
            # not fall through to the legacy place-coordinate comparison
            # when another observed subject occupies the same cell.
            return (self.approach is not None and stale.approach is not None
                    and (self.approach.body_epoch, self.approach.place.subject, self.approach.place.kind)
                    == (stale.approach.body_epoch, stale.approach.place.subject, stale.approach.place.kind))
        if self.frontier is not None and stale.frontier is not None:
            a, b = self.frontier, stale.frontier
            if a == b:
                return True
            if (a.scope, a.cell, a.heading) == (b.scope, b.cell, b.heading) and (
                    len(a.evidence) == len(b.evidence) == 5
                    and not local_material_changed(b.evidence, a.evidence, "ENTITY_OCCUPIED")):
                # A local positive change can justify a new try. A bare
                # observation/count/sequence change is not a new direction.
                return True
        skill, previous = self.skill, stale.skill
        if (
            self.goal_id == stale.goal_id and self.goal_id in INTRINSIC_QUESTION_GOALS
            and self.question_opening is not None and stale.question_opening is not None
        ):
            # A later observed opening is a different question even when it
            # shares the candidate slot and the ordinary QUESTION label.
            return self.question_opening == stale.question_opening
        if skill.operation != previous.operation:
            return False
        if skill.operation == "MOVE" and (
            skill.target.startswith("place:") and previous.target.startswith("place:")
        ):
            return skill.target.split(":", 2)[2] == previous.target.split(":", 2)[2]
        return skill.target == previous.target

    def view(self, *, annotate_low=True, include_assessment=True, include_motives=True):
        result = dict(skill=asdict(self.skill), goal_id=self.goal_id, score=self.score)
        if self.move_intent is not None:
            result["exploration_move"] = dict(direction=self.move_intent.control,
                max_blocks=FRONTIER_DISTANCE, route_ahead="UNKNOWN",
                first_step="UNCONFIRMED", qualification_reason=self.move_intent.reason,
                requires_body_probe=True)
        if self.descent is not None:
            result["intentional_descent"] = {"drop_blocks": self.descent.drop_height, "landing": self.descent.cell, "damage": "UNKNOWN"}
        if include_assessment and self.assessment is not None:
            result.update({k:v for k,v in self.assessment.view().items() if k != "goal_id"})
        if self.look_direction is not None:
            result["look_direction"] = self.look_direction
        if self.experiment is not None:
            result["action_test"] = dict(self.experiment.probe.view(), **(
                {"expected_outcome": "SUCCESS" if self.experiment.prediction.expected_delta else "FAILED"}
                if self.experiment.probe.predicate == "ACTION_OBSERVED_OUTCOME"
                else {"expected_delta": self.experiment.prediction.expected_delta}))
        if self.frontier is not None:
            result["exploration_move"] = dict(direction=self.frontier.control,
                                               max_blocks=FRONTIER_DISTANCE, route_ahead="UNKNOWN")
            if self.frontier_revisit:
                result["exploration_move"]["known_direction"] = True
            if self.frontier_reviewed:
                result["exploration_move"]["previous_search_no_progress"] = True
        if self.local_step is not None:
            result["local_move"] = dict(destination=self.local_step.local_destination,
                                        known_direction=self.frontier_revisit, route_ahead="UNKNOWN")
        if self.effect_reversal:
            result["previous_effect_reversal"] = True
        if self.action_motive is not None:
            result["action_motive"] = self.action_motive
        if include_motives and self.motive_refs:
            result["motive_refs"] = list(self.motive_refs)
        if self.retreat_heading is not None:
            result["retreat_heading"] = list(self.retreat_heading)
        if self.observed_target_kind is not None:
            result["observed_target_kind"] = self.observed_target_kind
        if self.approach is not None and self.approach.place.tracked_identity:
            place = self.approach.place
            result["approach"] = dict(cell=place.cell, source=place.source, kind=place.kind)
        if self.question_depth is not None and (
            annotate_low or self.question_depth is not QuestionDepth.LOW
        ):
            result["question_depth"] = self.question_depth.value
            result["max_hypotheses"] = self.question_depth.max_hypotheses
        if self.resuming:
            result["resume_goal"] = RESUME_GOAL
        return result


def aggregate_candidates(candidates):
    """Keep the strongest eligible motive per identical execution binding."""
    grouped = {}
    for candidate in candidates:
        skill = candidate.skill
        # Thinking openings and scopes are not interchangeable even when their
        # visible Skill labels coincide. Nor are distinct physical executions.
        key = (
            skill, candidate.question_depth, candidate.question_opening,
            candidate.goal_id if skill.operation == "THINK" else None,
            candidate.speech, candidate.inspection, candidate.approach, candidate.missing_target,
            candidate.frontier, candidate.local_step, candidate.move_intent,
            candidate.move_intent_scope, candidate.move_intent_origin, candidate.retreat_heading, candidate.retreat_scope,
            candidate.retreat_vector, candidate.descent, candidate.descent_scope,
            candidate.hunt_scope, candidate.hunt_subject, candidate.look_direction,
            candidate.interruption_target, candidate.resuming, candidate.experiment,
            candidate.historical_bed_match,
            candidate.action_motive == RETREAT_MOTIVE,
            candidate.observed_target_kind if skill.operation in {"MOVE", "ATTACK"} else None,
        )
        old = grouped.get(key)
        if old is None:
            grouped[key] = candidate
            continue
        # A plan cannot displace a still-valid immediate survival motive.
        survival = SURVIVAL_GOALS | {HUNGER_GOAL}
        shared_exploration = {old.goal_id, candidate.goal_id} == {HUNGER_GOAL, AREA_GOAL}
        if shared_exploration:
            # An ordinary exploration motive does not erase a live hunger
            # search, including its outcome-based review score.
            selected, other = (old, candidate) if old.goal_id == HUNGER_GOAL else (candidate, old)
        elif old.goal_id in survival and candidate.goal_id.startswith("long_goal:"):
            selected, other = old, candidate
        elif candidate.goal_id in survival and old.goal_id.startswith("long_goal:"):
            selected, other = candidate, old
        else:
            selected, other = (candidate, old) if candidate.score > old.score else (old, candidate)
        refs = tuple(dict.fromkeys(
            ref for ref in (*selected.motive_refs, other.goal_id, *other.motive_refs)
            if ref != selected.goal_id
        ))
        grouped[key] = replace(selected, motive_refs=refs)
    return tuple(grouped.values())


def active_target(runs, skill, *, exclude_run_id=None):
    """Match an active target or a conflicting in-flight operation of the same family."""
    return any(
        (exclude_run_id is None or run.get("run_id") != exclude_run_id)
        and (
            run["operation"] in CREATE_GOALS and skill.operation in CREATE_GOALS
            or run["operation"] in EQUIPMENT_OPERATIONS and skill.operation in EQUIPMENT_OPERATIONS
            or run["operation"] == skill.operation == "MOVE"
            and (run["target"].startswith("intent:") or skill.target.startswith("intent:")
                 or run.get("automatic_escape_scope") is not None)
            or run["operation"] == skill.operation
            and skill.target in (run["target"], run.get("bound_target"))
            or run["operation"] in GATHER_OPERATIONS and skill.operation in GATHER_OPERATIONS
            or run["operation"] in AGRO_OPERATIONS and skill.operation in AGRO_OPERATIONS
            or run["operation"] in MENU_OPERATIONS and skill.operation in MENU_OPERATIONS
        )
        for run in runs
    )


class Capability:
    def __init__(self, perception, memory, *, explore_regions=False, idle_explore_seconds=None, idle_clock=None,
                 frontier_supported=False):
        self.frontier_supported = frontier_supported
        self.move_intent_supported = False
        self._intent_episode = None
        self._pending_move_intents = {}  # current direction -> unconfirmed observation meaning
        self.frontier = explore_regions and frontier_supported and idle_explore_seconds is None
        self.perception = perception
        self.memory = memory
        self.goals = {}
        self.operations = frozenset()
        self.talk_available = lambda _binding: False
        self.question_enabled = False
        self.imagine_enabled = False
        self.imagine_operations: frozenset[str] | None = None
        self.question_budget: RequestBudget | None = None
        self.exploration: Schema | None = None
        self.operation_blocked = lambda _operation: False
        self._interest_closed = {}
        self._experiment_probe_keys = frozenset()
        self._experiment_revision = None
        self._menu_completed = set()
        self._menu_body_epoch = perception.body_epoch
        self._menu_open_position = None
        self._menu_closed_stock = None
        self._menu_open_states = {}
        self.understanding = None
        self.long_goals = LongGoalBook()
        self.will = WillSchema()
        self._will_bases = {}
        self._long_goal_keys = set()
        self._long_goal_bindings = ()
        self._long_goal_review_basis = ()
        self.resume = ResumeBook()
        self.failure_review = FailureReview()
        self._route_episode = None
        self._route_reviews = {}
        self._route_review_opening = None
        self._motive_scope = None
        self._subject_presence = {}
        self._subject_presence_scope = None
        self._subject_route_presence = {}
        self._dig_presence = {}
        self._dig_scope = None
        self._reserve_need_scope = None
        self._reserve_need_count = None
        self.dream_enabled = False
        self.rest_opening = None
        self.sleep_review: SleepDreamScope | None = None
        self._historical_bed_cache = None
        self.idle_view = IdleView(idle_explore_seconds, idle_clock) if idle_explore_seconds is not None else None
        self.area = AreaExploration() if explore_regions or self.idle_view is not None else None
        self.idle_busy = lambda: False
        self.area_status = ("DISABLED", ())
        self._area_targets = ()
        # Runtime's Context supplies the ordinary selection screen.
        self.ordinary_work = lambda _basis, bound: next(bound, None) is not None
        self.question_presentable = lambda _: True
        perception.subscribe_frames(self._observe_menu_frame)
        perception.subscribe_frames(self._observe_move_intents)
        perception.subscribe_frames(self._note_dig_presence)
        if perception.body_frame is not None:
            self._observe_menu_frame(perception.body_frame)
            self._observe_move_intents(perception.body_frame)
            self._note_dig_presence(perception.body_frame)

    def replace(self, goal):
        if goal.speech is not None and goal.speech.talk is not None:
            # Bounded current offers; expiration never accumulates old authorities.
            for key, previous in tuple(self.goals.items()):
                if previous.speech is not None and previous.speech.talk is not None and not self.talk_available(previous.speech):
                    self.goals.pop(key, None)
        if goal.goal_id == REVIEW_MOVE_GOAL and isinstance(goal.review, FailureEvidence) and goal.strength:
            covered = self.will.cover_review(goal.review)
            current = self.goals.get(WILL_GOAL)
            evidence = current.will_evidence if current is not None else None
            if evidence is not None and evidence.kind == "ACTION" and (evidence.subject, evidence.sequence) in covered:
                # The exact same observation already opens ordinary tactical
                # review; do not spend a second QUESTION on those facts.
                self.goals.pop(WILL_GOAL, None)
        trace.emit("schema.goal", goal=goal, body_epoch=self.perception.body_epoch,
                   sequence=self.perception.sequence, sensitive=True)
        if goal.strength:
            self.goals[goal.goal_id] = goal
        else:
            self.goals.pop(goal.goal_id, None)

    def classified(self, category):
        # An unpopulated/absent Memory supplies no classification, not guessed knowledge.
        query = getattr(self.memory, "classified", None)
        return query(category) if callable(query) else ()

    def classify_entity(self, kind):
        # Item and entity names may collide (e.g. chicken). Production Memory
        # supplies a typed lookup; only legacy test doubles use the old API.
        classify = getattr(self.memory, "classify_entity", None)
        return classify(kind) if callable(classify) else self.memory.classify(kind)

    def current_material_items(self):
        """Current observed usable material facts plus learned classification."""
        frame = self.perception.body_frame
        known = set(self.classified("Material"))
        if frame is not None:
            observed = {row.subject for row in frame.percepts
                        if row.type in {"Inventory", "MenuStock"} and type(row.value) is int}
            observed |= {menu_item(row.subject) for row in frame.percepts
                         if row.type == "MenuOffer" and row.value == 1
                         and menu_operation(row.subject) in {"DEPOSIT", "WITHDRAW"}}
            known |= observed & observed_materials(frame)
        return tuple(sorted(known))

    def classified_entities(self, category):
        query = getattr(self.memory, "classified_entities", None)
        return query(category) if callable(query) else self.classified(category)

    def look_options(self):
        return self.exploration.available_looks(self.perception) if self.exploration is not None else look_targets(self.perception)

    def look_direction(self, target):
        frame = self.perception.body_frame
        view = frame.look_focus if frame is not None else None
        return view.direction_for(target) if view is not None and view.directional else None

    def current(self, *, include_episode=False, include_creation_offers=True):
        p = self.perception
        values = {key: p.get(*field).state.value for key, field in REQUIRED.items()}
        for key, field in OPTIONAL.items():
            observation = p.get(*field)
            if observation.frame is not None:
                values[key] = observation.state.value
        # The own oxygen meter remains in Perception. Only a current aquatic
        # situation or a positively reduced meter needs the ordinary model's
        # limited context; routine full-air ground activity is unchanged.
        frame = p.body_frame
        if frame is not None:
            aquatic = {row.type: row.value for row in frame.percepts if row.subject == "self"
                       and row.type in ("BodyOxygen", "BodySubmerged", "BodyInWater",
                                        "WaterReturnStatus", "WaterReturnDistance")}
            oxygen = aquatic.get("BodyOxygen")
            if (aquatic.get("BodySubmerged") == 1 or aquatic.get("BodyInWater") == 1
                    or type(oxygen) is int and oxygen < LIMITS["BodyOxygen"]):
                for key, kind in (("oxygen", "BodyOxygen"), ("submerged", "BodySubmerged"),
                                  ("in_water", "BodyInWater")):
                    if kind in aquatic:
                        values[key] = aquatic[kind]
                if aquatic.get("BodySubmerged") == 1:
                    # Historical distance is not a route certificate or breath-time
                    # estimate. Only the next short reverse segment can be attested.
                    status = next((k for k, v in WATER_RETURN_STATUS.items()
                                   if v == aquatic.get("WaterReturnStatus")), "UNKNOWN")
                    values["water_return"] = dict(
                        local_segment=status,
                        past_path_blocks_approx=aquatic.get("WaterReturnDistance"),
                    )
        if "threat" in values and self.danger_override() is not _LEGACY_THREAT:
            values["threat"] = self.danger_override()
        # During a current danger, the ordinary choice may account for the
        # observed defensive ability. This is neither permission nor a claim
        # that an attack has been blocked.
        if frame is not None and "BRACE" in self.operations and values.get("threat") == 1:
            values["defense_available"] = frame.defense_available
        if (include_episode and self.exploration is not None
                and self.exploration.fatigue.opening is not None):
            values["fatigue_opening"] = self.exploration.fatigue.opening
        if "CRAFT" in self.operations and p.body_frame is not None:
            craft_targets = creation_targets(p, "CRAFT")
            target = craft_targets[0] if len(craft_targets) == 1 else None
            if include_creation_offers:
                values["creation_recipes"] = {
                    item: [p.get("Inventory", name).state.value
                           for name in (*tuple(n for n,_ in inventory_recipe(item).ingredients), recipe_product(item))]
                    for item in craft_targets
                }
            if target in RECIPES:
                source = RECIPES[target]["material"]
                values["craft_recipe"] = [source, target, p.get("Inventory", source).state.value,
                                          p.get("Inventory", recipe_product(target)).state.value]
        if "PLACE" in self.operations:
            sites = creation_targets(p, "PLACE")
            values["place_site"] = sites[0] if len(sites) == 1 else None
            if include_creation_offers and p.body_frame is not None:
                values["creation_sites"] = {
                    site: p.get("Inventory", placement_product(site)).state.value for site in sites
                }
            site = values["place_site"]
            if site is not None and (item := placement_product(site)) is not None:
                values["place_material"] = [item, p.get("Inventory",item).state.value]
        if "DROP" in self.operations:
            values["drop_targets"] = drop_targets(p)
        if self.operations & EQUIPMENT_OPERATIONS:
            values["equipment_targets"] = [
                target for operation in EQUIPMENT_GOALS
                for target in equipment_targets(p, operation)
            ]
        if self.operations & MENU_OPERATIONS:
            values["menu_targets"] = {operation: list(self.menu_targets(operation))
                                      for operation in MENU_GOALS if operation in self.operations}
        if self.operations & AGRO_OPERATIONS:
            values["agro_targets"] = {
                operation: (targets[0] if len(targets) == 1 else list(targets)) for operation in AGRO_GOALS
                if operation in self.operations and (targets := agro_targets(p, operation))
            }
        if "LOOK" in self.operations:
            values["look_target"] = next(iter(self.look_options()), None)
            alternatives = self.look_options()
            if len(alternatives) > 1:
                values["look_targets"] = list(alternatives)
        if p.body_frame is not None:
            frame = p.body_frame
            refs = [ref for _, ref in (*frame.gather_offers, *frame.food_drop_offers)]
            if refs:
                values["gather_refs"] = refs
            if frame.dig_grants:
                values["dig_grants"] = dict(frame.dig_grants)
            if frame.food_drop_offers:
                values["food_drop_offers"] = [list(row) for row in frame.food_drop_offers]
            if frame.attack_offers:
                values["attack_offers"] = [list(row) for row in frame.attack_offers]
        extra = []
        for name in self.classified("Food"):
            # Historical flat projection aliases, when already present, do
            # not need another copy of the same quantity in the fitted prompt.
            if name in values:
                continue
            observed = p.get("Inventory", name)
            if observed.frame is not None:
                values[name] = observed.state.value
                extra.append([name, observed.state.value])
        if extra:
            values["food_inventory"] = extra
        return values

    def _food_stock(self):
        names = tuple(sorted(self.classified("Food"), reverse=True))
        return names, tuple(self.perception.get("Inventory", name).state.value for name in names)

    def _food_match(self):
        # Enumerate the complete supported food set, not only candidates that fit L1.
        p = self.perception
        names, quantities = self._food_stock()
        options = tuple(
            replace(_EAT_TEMPLATE, target=name)
            for name, quantity in zip(names, quantities, strict=True)
            if quantity
        )
        ready = p.operation_ready("EAT")
        options = options if ready else ()
        busy = p.get("BodyBusy", "EAT")
        if (
            self.operation_blocked("EAT") or p.get("HandReady").state.value == 0
            or busy.state.value == 1
        ):
            # BUSY does not attest that an executable alternative returned. Leave
            # physical candidate admission and readback with the existing owner.
            return options, TargetMatch.BUSY
        if busy.frame is not None and busy.state.value is None:
            return options, TargetMatch.UNKNOWN
        if options:
            return options, TargetMatch.AVAILABLE
        return (), TargetMatch.MISSING if ready and quantities and all(q == 0 for q in quantities) else TargetMatch.UNKNOWN

    def _carry_food_count(self):
        names, _ = self._food_stock()
        counts = tuple(self._current_inventory(name) for name in names)
        return sum(counts) if counts and all(type(x) is int and x >= 0 for x in counts) else None

    def production_bindings(self):
        """Same recipe/ingredient binding for carry- and table-crafting.

        A current Body offer is indispensable. Catalog knowledge alone is
        not a physical authorization. Legacy table receipts without a rule
        remain available through their dedicated compatibility boundary.
        """
        p, frame = self.perception, self.perception.body_frame
        if frame is None:
            return ()
        result = []
        if "CRAFT" in self.operations:
            for target in creation_targets(p, "CRAFT"):
                rule = inventory_recipe(target)
                if rule is not None:
                    # The inventory offer is validated by the pinned adapter
                    # recipe; never assume a different catalog recipe.
                    if sufficient_ingredients(rule, self._current_inventory):
                        result.append(("CRAFT", target, rule.product, "CraftReady", rule))
        if "TABLE_CRAFT" in self.operations:
            for target in self.menu_targets("TABLE_CRAFT"):
                rules = tuple(r for r in frame.production_rules
                              if r.operation == "TABLE_CRAFT" and r.rule_id == menu_recipe_rule_id(target)
                              and sufficient_ingredients(r, self._current_inventory))
                if len(rules) == 1:
                    result.append(("TABLE_CRAFT", target, rules[0].product, "MenuOffer", rules[0]))
        return tuple(result)

    def food_production(self, allowed):
        """Use exact current feasible Body recipes to fulfil a food desire.

        Production rules carry the known product/ingredients. An offer alone
        is not a plan and does not establish missing ingredient quantities.
        """
        p = self.perception
        frame = p.body_frame
        goal = self.goals.get(HUNGER_GOAL) if HUNGER_GOAL in allowed else None
        if goal is None and FOOD_RESERVE_GOAL in allowed:
            goal = self.goals.get(FOOD_RESERVE_GOAL)
        if goal is None or frame is None:
            return
        total = self._carry_food_count()
        if (not p.body_available or not self.danger_clear()
                or self.witnessed_danger() or p.get("Sleeping").state.value == 1
                or p.get("Resting").state.value == 1 or total is None
                or total >= (1 if goal.goal_id == HUNGER_GOAL else FOOD_CARRY_RESERVE)):
            return
        motive = SEARCH_FOOD_MOTIVE if goal.goal_id == HUNGER_GOAL else PREPARE_FOOD_MOTIVE
        for operation, target, item, meter, _rule in self.production_bindings():
            if item in self.classified("Food"):
                yield Candidate(Skill(operation, operation, meter, target), goal.goal_id,
                                goal.strength, action_motive=motive, observed_target_kind=item)

    def food_acquisition(self, allowed):
        p = self.perception
        frame = p.body_frame
        goal = self.goals.get(HUNGER_GOAL) if HUNGER_GOAL in allowed else None
        if goal is None and FOOD_RESERVE_GOAL in allowed:
            goal = self.goals.get(FOOD_RESERVE_GOAL)
        if (
            goal is None or frame is None or not p.body_available or "EAT" not in self.operations
            or not self.danger_clear()
            or self.witnessed_danger() or p.get("Sleeping").state.value == 1
            or p.get("Resting").state.value == 1
            or (self._food_match()[1] is not TargetMatch.MISSING if goal.goal_id == HUNGER_GOAL
                else self._carry_food_count() is None or self._carry_food_count() >= FOOD_CARRY_RESERVE
                or self._food_match()[1] not in (TargetMatch.MISSING, TargetMatch.AVAILABLE))
        ):
            return
        motive = SEARCH_FOOD_MOTIVE if goal.goal_id == HUNGER_GOAL else PREPARE_FOOD_MOTIVE
        hunt_scope = (p.self_id, p.session_id, p.body_epoch, self.motive_scope())
        if "ACQUIRE" in self.operations and p.operation_ready("ACQUIRE"):
            for item, ref in frame.food_drop_offers:
                if self.memory.classify(item) == "Food":
                    yield Candidate(Skill("PICKUP", "ACQUIRE", "GatherFood", ref), goal.goal_id,
                                    goal.strength, action_motive=motive, observed_target_kind=item)
        if "ATTACK" in self.operations and p.operation_ready("ATTACK"):
            for kind, ref in frame.attack_offers:
                if self.classify_entity(kind) == "FoodSource":
                    yield Candidate(replace(attack_skill(ref, mob=True), profile="AUTOMATIC"), goal.goal_id,
                                    goal.strength, action_motive=motive, observed_target_kind=kind,
                                    hunt_scope=hunt_scope)
        openings = approach_openings(p, self.danger_override()) if "MOVE" in self.operations else ()
        for opening in openings:
            yield from self._food_approach(goal, motive, hunt_scope, opening, frame)

    def _food_approach(self, goal, motive, hunt_scope, opening, frame):
        place = opening.place
        if place.kind == "item":
            item = next((
                drop.item for drop in frame.observed_objects.drops
                if drop.key == (place.subject.entity_id, place.subject.born_seq)
                and drop.item is not None and self.memory.classify(drop.item) == "Food"
            ), None) if frame.observed_objects is not None else None
            target_kind = item
            possible = item is not None and "ACQUIRE" in self.operations
        else:
            target_kind = place.kind
            possible = ("ATTACK" in self.operations and self.classify_entity(place.kind) == "FoodSource"
                        and not any(ref == f"{place.subject.entity_id}:{place.subject.born_seq}"
                                    for _, ref in frame.attack_offers))
        if possible:
            yield Candidate(Skill("MOVE", "MOVE", "StepOpen", place.target,
                                  profile="DIRECT" if place.kind == "item" else "AUTOMATIC"), goal.goal_id,
                            goal.strength, approach=opening, action_motive=motive, observed_target_kind=target_kind,
                            hunt_scope=hunt_scope if place.kind != "item" else None)

    def observe_food_reserve(self):
        if self.exploration is None or "EAT" not in self.operations:
            return False
        p = self.perception
        names = self.classified("Food")
        frame = p.body_frame
        # A reserve motive extends the normal food acquisition/production
        # contract, not an advisory Goal in observation/EAT-only profiles.
        # This checks supported paths, not the immediate presence of a target.
        can_supply = bool(
            ("ATTACK" in self.operations and self.classified_entities("FoodSource"))
            or ("ACQUIRE" in self.operations and names)
            or ("WITHDRAW" in self.operations and names)
            or (frame is not None and any(rule.operation in self.operations and rule.product in names
                                         for rule in frame.production_rules)))
        total = self._carry_food_count()
        wanted = (
            can_supply and p.body_available and p.get("BodyHunger").state.value == 20
            and (total < FOOD_CARRY_RESERVE if total is not None else FOOD_RESERVE_GOAL in self.goals)
        )
        return self.exploration is not None and self.exploration.observe_food_reserve(p, bool(wanted))

    def foods(self):
        return self._food_match()[0]

    def refresh_target_need(self):
        # Apply a witnessed binding result after observations or a Run terminal,
        # not while reading options. Search in a physical profile needs the
        # same fact even if there is no THINK implementation.
        if self.exploration is None or not (self.question_enabled or self.frontier):
            return False
        p = self.perception
        changed = False
        for target in FOOD_NEEDS:
            goal = self.goals.get(target.goal_id) if p.body_available and "EAT" in self.operations else None
            status = TargetMatch.UNKNOWN
            count_changed = False
            if goal is not None and p.get("BodyHunger").state.value is not None:
                if target == FOOD_NEED:
                    _, status = self._food_match()
                else:
                    total = self._carry_food_count()
                    scope = self.motive_scope()
                    # An actual new World scope starts a distinct need. Missing
                    # coverage or UNKNOWN stock does not create a retry.
                    if scope is not None and self._reserve_need_scope is not None and scope != self._reserve_need_scope:
                        self.exploration.observe_target_need(target, TargetMatch.AVAILABLE, goal,
                                                            p.body_epoch, p.body_sequence)
                        self._reserve_need_count = None
                    if scope is not None:
                        self._reserve_need_scope = scope
                    if total is not None:
                        status = TargetMatch.MISSING if total < target.minimum else TargetMatch.AVAILABLE
                        if (status is TargetMatch.MISSING and self._reserve_need_count is not None
                                and total != self._reserve_need_count):
                            count_changed = True
                        self._reserve_need_count = total
            elif target == RESERVE_FOOD_NEED:
                self._reserve_need_scope = None
                self._reserve_need_count = None
            changed |= self.exploration.observe_target_need(target, status, goal, p.body_epoch, p.body_sequence)
            if count_changed:
                changed |= self.exploration.reopen_target_need(target, p.body_epoch, p.body_sequence)
        requirement = self.refresh_requirement()
        return self.refresh_resource_needs() or requirement or changed

    def _confirmed_food_need(self, target=FOOD_NEED):
        # A missing target is not a blocked hand or an unread inventory.
        goal = self.goals.get(target.goal_id)
        p = self.perception
        need = self.exploration.target_need(target) if self.exploration is not None else None
        if target not in FOOD_NEEDS:
            return None, None
        if target == FOOD_NEED:
            missing = self._food_match()[1] is TargetMatch.MISSING
        else:
            total = self._carry_food_count()
            missing = type(total) is int and total < target.minimum
        if (
            goal is not None and need is not None and need.strength and p.body_available
            and need.body_epoch == p.body_epoch and p.body_since <= need.opening_sequence
            and "EAT" in self.operations and p.get("BodyHunger").state.value is not None and missing
        ):
            return goal, need
        return None, None

    def _requirement_goal(self):
        return next((g for g in self.goals.values() if g.requirement is not None), None)

    def _current_inventory(self, item):
        obs = self.perception.get("Inventory", item)
        frame = self.perception.body_frame
        value = obs.state.value if obs.frame is frame else None
        # A current independently witnessed open menu may be the only readable
        # carried-slot sample while ordinary HandReady is unavailable. Never
        # reuse stale close-only leases, or reconcile conflicting observations.
        marker = self.perception.get("MenuStock", "extended")
        menu = self.perception.get("MenuStock", item)
        if marker.frame is frame and marker.state.value == 1 and menu.frame is frame:
            known = menu.state.value
            if type(known) is int:
                return known if value is None or known == value else None
        if obs.frame is not frame and frame is not None and frame.carried_stock is not None:
            return frame.carried_stock.count(item)
        return value

    @staticmethod
    def _rule_present(frame, rule):
        return rule in frame.production_rules or (frame.production_catalog is not None
            and frame.production_catalog.contains(rule))

    def long_goal_scope(self):
        scope = self.motive_scope()
        if scope is None:
            return None
        _, session, body, (level, epoch) = scope
        return session, body, level, epoch

    def reviewed_goal(self, evidence):
        """A review can describe old evidence even after its original motive ends."""
        if (not isinstance(evidence, FailureEvidence) or evidence.strategy.recipe[0] != "purpose"
                or evidence.strategy.scope != self.motive_scope()):
            return None
        if self.threat_active() or self.witnessed_danger() or not self.purpose_review_current(evidence):
            return None
        return self.goals.get(evidence.strategy.goal_id)

    def long_goal_options(self, *, review_goal=None, wanted_subjects=(), relevant_cell=None):
        """Present bounded factual conditions, never inferred execution authority."""
        frame = self.perception.body_frame
        if frame is None or self.long_goal_scope() is None:
            return ()
        result = []
        # Prefer the current purpose's observed alternatives within the same
        # bounded vocabulary. This is neither a new recipe search nor a plan.
        wanted = set(wanted_subjects)
        if review_goal is not None:
            if review_goal.goal_id in FOOD_NEED_GOALS:
                wanted.update(self.classified("Food"))
            if review_goal.resource_need is not None:
                wanted.add(review_goal.resource_need.resource)
            if review_goal.requirement is not None:
                wanted.add(review_goal.requirement.item)
            wanted.update(row["current"]["subject"] for row in
                          self.long_goal_provenance(review_goal.goal_id))
        def add(kind, subject, minimum=None, cell=None):
            try:
                condition = LongGoalCondition(kind, subject, minimum, cell)
            except ValueError:
                return
            if condition not in result:
                result.append(condition)

        # A shelter/route is described by exact current edit choices, not an
        # invented layout. A crop cycle is available from its actual plot.
        for choice in self.terrain_bindings():
            add("terrain", "air" if choice.operation == "DIG" else choice.block, cell=choice.cell)
        for row in agro_views(frame.agro):
            for operation, kind in (("TILL", "tilled"), ("SOW", "sown"), ("HARVEST", "harvested")):
                cell = row.cell(operation)
                if cell is not None:
                    add(kind, row.crop, cell=cell)
                    if operation in ("TILL", "SOW"):
                        add("sown", row.crop, cell=cell)
                        add("harvested", row.crop, cell=cell)
            if row.prepare is not None and not row.prepare.generic and (row.prepare.item == CROPS[row.crop]["seed"] or row.prepare.item in HOES):
                # The current Body identifies the hand/tool and exact cell.
                kind = "sown" if row.prepare.item == CROPS[row.crop]["seed"] else "tilled"
                add(kind, row.crop, cell=row.prepare.cell)
                if kind == "tilled":
                    add("sown", row.crop, cell=row.prepare.cell)
                add("harvested", row.crop, cell=row.prepare.cell)

        # Current validated inventory and gather vocabulary seed a bounded
        # one-hop registry relevance query, not a fixed chain or planner.
        names = {r.subject for r in frame.percepts
                 if r.type == "Inventory" and type(r.value) is int and r.value > 0}
        if frame.carried_stock is not None:
            names.update(name for name, count in frame.carried_stock.rows if type(count) is int and count > 0)
        dig_refs = {target for op, target in frame.gather_offers if op == "DIG"}
        for target, kind in frame.gather_kinds or ():
            item = observed_dig_product(kind) if target in dig_refs else kind
            if item is not None:
                names.add(item)
        names.update(item for item, _ in frame.food_drop_offers)
        for row in frame.percepts:
            if (row.type == "MenuOffer" and row.value == 1 and menu_operation(row.subject) == "WITHDRAW"
                    and row.subject in current_menu_targets(self.perception, "WITHDRAW", danger=self.danger_override(),
                                                           required_item=menu_item(row.subject))):
                names.add(menu_item(row.subject))
        if frame.observed_objects is not None:
            names.update(row.item for row in frame.observed_objects.drops if row.item is not None)
            names.update(product for row in frame.observed_objects.blocks
                         if (product := observed_dig_product(row.block)) is not None)
        known = sorted((name for name in names if type(self._current_inventory(name)) is int),
                       key=lambda name: (name not in wanted, name))
        for name in known[:8]:
            n = self._current_inventory(name)
            if n < 36 * 64:
                add("inventory", name, 1)
        # Expand only factual connected vocabulary up to three small layers.
        # This is a bounded *offering* of possible end/ingredient references,
        # not a recipe sequence, execution plan, or assertion of current stock.
        # Locally supported rules take precedence over general registry facts.
        direct = frozenset(r for r in frame.production_rules if r.operation in self.operations)
        catalog = frame.production_catalog
        rules = tuple(dict.fromkeys((*frame.production_rules, *(catalog.rules if catalog is not None else ()))))
        reachable = set(names)
        selected = []
        for _ in range(3):
            next_rules = sorted(
                (r for r in rules if r not in selected and r.operation in self.operations
                 and all(item in reachable for item, _ in r.ingredients)),
                key=lambda r: (r.product not in wanted, r not in direct, -len(r.ingredients), r.produced != 1, r.product, r.rule_id),
            )
            if not next_rules:
                break
            # Keep distinct products, so multiple recipes for the same output
            # do not exhaust the bounded world-reference window.
            seen_products = set(r.product for r in selected)
            layer = []
            for rule in next_rules:
                if rule.product not in seen_products:
                    layer.append(rule)
                    seen_products.add(rule.product)
            selected.extend(layer[:32])
            reachable.update(r.product for r in layer[:32])
        # Also allow a directly evidenced output with a present material
        # shortage; known recipe references may describe prerequisites.
        selected.extend(r for r in frame.production_rules if r.product in names and r not in selected)
        rules = sorted(selected, key=lambda r: (r.product not in wanted, r not in direct,
                                                -len(r.ingredients), r.produced != 1, r.product, r.rule_id))
        for rule in rules:
            if rule.operation not in self.operations:
                continue
            for item, _ in rule.ingredients:
                if type(self._current_inventory(item)) is int:
                    add("inventory", item, 1)
            if type(self._current_inventory(rule.product)) is int:
                add("inventory", rule.product, 1)
            if rule.product in FIXTURE_PRODUCTS and "PLACE" in self.operations:
                add("fixture", rule.product)
            if len(result) >= 32:
                break
        for name in known:
            if name in FIXTURE_PRODUCTS and "PLACE" in self.operations:
                add("fixture", name)
        for condition in self.long_goals.active_conditions():
            if condition not in result and len(result) < 32:
                result.append(condition)
        # Only current physically qualified fixed destinations are offered.
        # This is a condition for L2 to choose, never a return reflex or a
        # claim that the place is currently safe. The native home kind itself
        # is a reobserved location associated with prior successful sleep.
        if "MOVE" in self.operations:
            for place in fixed_places(self.perception):
                if place.kind != "descent":
                    add("location", place.kind, cell=place.cell)
        if wanted or relevant_cell is not None:
            related = wanted | {
                item for rule in rules if rule.product in wanted for item, _ in rule.ingredients
            }
            def condition_rank(condition):
                if relevant_cell is not None and condition.cell == relevant_cell:
                    return (0, 0)
                if condition.subject in wanted:
                    return (1, 0)
                if relevant_cell is not None and condition.cell is not None:
                    distance = sum(abs(a-b) for a, b in zip(condition.cell, relevant_cell, strict=True))
                    return (2, distance)
                return (3 if condition.subject in related else 4, 0)
            result.sort(key=condition_rank)
        return tuple(result[:32])

    def offer_long_goal(self, result):
        source, proposal = result.source, result.long_goal
        if proposal is None or source.long_goal_scope is None or source.long_goal_scope != self.long_goal_scope():
            return False
        review = getattr(source, "review", None)
        if (isinstance(review, FailureEvidence) and review.strategy.recipe[0] == "purpose"
                and self.reviewed_goal(review) is None):
            return False  # Historical review is still memory; no new stimulus.
        allowed = {(c.kind, c.subject, c.cell) for _, c in source.long_goal_options}
        if (any((c.kind, c.subject, c.cell) not in allowed for c in proposal.conditions)
                or proposal.replace_id is not None and proposal.replace_id not in source.long_goal_plan_ids):
            return False
        # A thought can outlive the current grant; do not bind a stale
        # location until the model has a fresh currently offered condition.
        locations = {(p.kind, p.cell) for p in fixed_places(self.perception)}
        if any(c.kind == "location" and (c.subject, c.cell) not in locations
               for c in proposal.conditions):
            return False
        if (getattr(source, "will_enabled", False) and proposal.replace_id is None and proposal.will_mode is None
                or proposal.will_mode is not None and (
                    proposal.replace_id is None and (not getattr(source, "will_enabled", False)
                                                    or source.goal_id != WILL_GOAL)
                    or proposal.replace_id is not None and proposal.replace_id not in getattr(source, "will_plan_ids", ()))):
            return False
        key = self.long_goals.accept(proposal, source.long_goal_scope)
        if key is None:
            return False
        if proposal.will_mode == "PURPOSE":
            # Capture current positive observations as baseline, not fresh
            # evidence requiring an immediate second reflection.
            self.will.observe_possibilities(self.perception.body_frame)
            self._will_bases[key] = self.will.revision
        self.refresh_long_goals()
        if isinstance(source, QuestionInput):
            trace.emit("decision.question_plan_link", question_id=source.ref.request_id,
                       plan_id=key, goal_id=source.goal_id)
        return True

    @staticmethod
    def _long_goal_key(condition):
        view = condition if isinstance(condition, dict) else condition.view()
        digest = sha256(json.dumps(view, sort_keys=True).encode()).hexdigest()[:20]
        return f"long_goal:CONDITION:{digest}"

    def long_goal_provenance(self, goal_id):
        return tuple({key: row[key] for key in ("plan_id", "index", "state", "current")}
                     for row in self.long_goals.view() if row["current"] is not None
                     and self._long_goal_key(row["current"]) == goal_id)

    def refresh_long_goals(self):
        p = self.perception
        scope = self.long_goal_scope()
        changed = self.long_goals.observe(p.body_frame, scope) if p.body_frame is not None else False
        active_purpose_ids = {row["plan_id"] for row in self.long_goals.view()
                              if row.get("will_mode") and row["state"] in ("PURPOSE_ONLY", "REVIEW_REQUIRED")}
        self._will_bases = {key: value for key, value in self._will_bases.items() if key in active_purpose_ids}
        conditions = self.long_goals.pending_conditions(scope)
        keys = set()
        for condition in conditions:
            key = self._long_goal_key(condition)
            keys.add(key)
            strength = self.long_goals.condition_strength(condition, scope)
            if key not in self._long_goal_keys or self.goals.get(key) is None or self.goals[key].strength != strength:
                self.replace(Goal(key, strength, "長期目的の条件: "+json.dumps(condition.view(),ensure_ascii=False,separators=(",",":")), p.body_sequence))
                changed = True
        for key in self._long_goal_keys - keys:
            goal = self.goals.get(key)
            if goal is not None:
                self.replace(replace(goal, strength=0, sequence=p.body_sequence))
        changed |= keys != self._long_goal_keys
        self._long_goal_keys = keys
        # Compare actual capability bindings, not evolving sequence IDs or
        # every Perception tick. The ordinary Context still applies exclusions.
        def binding(c):
            if c.frontier is not None:
                attempt = c.frontier
                return repr((attempt.scope, attempt.cell, attempt.heading, attempt.evidence))
            if c.approach is not None:
                return f"{c.approach.place.subject.entity_id}:{c.approach.place.subject.born_seq}"
            if c.skill.operation == "MOVE" and c.skill.target.startswith("place:"):
                return ":".join(c.skill.target.split(":")[2:])
            return c.skill.target  # LOOK already binds a coarse world/cell/heading.
        bindings = tuple(sorted((c.goal_id, c.skill.operation, binding(c))
                                for c in self.long_goal_candidates()))
        changed |= bindings != self._long_goal_bindings
        self._long_goal_bindings = bindings
        review = self.long_goal_review_basis()
        if review != self._long_goal_review_basis:
            self._long_goal_review_basis = review
            self.replace(Goal(LONG_GOAL_REVIEW, .16 if review else 0,
                              "長期目的の現在条件や不足材料を見直したい", p.body_sequence))
            changed = True
        return self.refresh_resource_needs() or changed

    def long_goal_review_basis(self):
        """Only a material contradiction or a previously invalidated intention.
        Unknown/while-growing/ACTIVE body competition are not a failed plan.
        """
        p, frame = self.perception, self.perception.body_frame
        if frame is None or frame.body_change is not None or self.long_goal_scope() is None:
            return ()
        rows = []
        offered = {c.goal_id for c in self.long_goal_candidates()
                   if c.action_motive != SEARCH_REQUIREMENT_MOTIVE}
        for plan in self.long_goals.view():
            if plan["state"] == "PURPOSE_ONLY":
                key = plan["plan_id"]
                if self.will.revision != self._will_bases.get(key, self.will.revision):
                    rows.append((key, plan["index"], "NEW_WILL_EVIDENCE", self.will.revision))
                continue
            if plan["state"] == "REVIEW_REQUIRED":
                if plan.get("will_mode"):
                    if self.will.revision != self._will_bases.get(plan["plan_id"]):
                        rows.append((plan["plan_id"], plan["index"], "REVALIDATE_WILL", self.will.revision))
                else:
                    rows.append((plan["plan_id"],plan["index"],"REVALIDATE"))
                continue
            condition = plan["current"]
            if plan["state"] == "WAITING_OBSERVATION" and condition is not None:
                # Review an unreadable condition, not a contradiction. The
                # accepted plan/current condition stays in the intention book.
                rows.append((plan["plan_id"], plan["index"], "WAITING_OBSERVATION",
                             self._long_goal_key(condition)))
                continue
            if (plan["state"] != "ACTIVE" or condition is None
                    or condition["kind"] != "inventory" or self._long_goal_key(condition) in offered
                    or frame.carried_stock is None or not p.operation_ready("CRAFT")
                    or p.get("Stationary").state.value != 1):
                continue
            subject = condition["subject"]
            rules = (*frame.production_rules, *(frame.production_catalog.for_products((subject,))
                      if frame.production_catalog is not None else ()))
            rules = tuple(r for r in dict.fromkeys(rules) if r.product == subject and r.operation in self.operations)
            missing = []
            for rule in rules:
                counts = [(name,minimum,self._current_inventory(name)) for name,minimum in rule.ingredients]
                if any(type(value) is not int for _,_,value in counts):
                    missing = []
                    break
                deficit = tuple((name,minimum,value) for name,minimum,value in counts if value < minimum)
                if not deficit:  # Another known recipe is ready; no proved material shortage.
                    missing = []
                    break
                missing.append((rule.rule_id,deficit))
            if missing:
                rows.append((plan["plan_id"],plan["index"],"MISSING_MATERIAL",tuple(missing)[:4]))
        return tuple(rows)

    def completed_long_goal(self, candidate, result):
        # A settled physical failure is worth reconsidering; do not discard a
        # selected desire merely because it was deferred, stale or unavailable.
        if (candidate.goal_id.startswith("long_goal:CONDITION:")
                and candidate.action_motive != SEARCH_REQUIREMENT_MOTIVE
                and result.outcome == "FAILED" and result.terminal_observed):
            for row in self.long_goal_provenance(candidate.goal_id):
                self.long_goals.reconsider(row["plan_id"])
            self.refresh_long_goals()

    def long_goal_candidates(self):
        """Apply current long-goal stimulus to the very same physical work bindings."""
        p, frame = self.perception, self.perception.body_frame
        if (frame is None or self.long_goal_scope() is None or not p.body_available
                or p.get("Sleeping").state.value == 1 or p.get("Resting").state.value == 1):
            return ()
        rows = []
        scope = self.long_goal_scope()
        active = frozenset(self.long_goals.active_conditions(scope))
        for condition in self.long_goals.pending_conditions(scope):
            goal = self.goals.get(self._long_goal_key(condition))
            if goal is None:
                continue
            item, kind = condition.subject, condition.kind
            if not self.danger_clear() or self.witnessed_danger() or self.threat_active():
                # Accept only the ordinary current observations/travel choices,
                # not multi-step work or an experimental edit in danger.
                if condition in active:
                    rows.extend(self._observation_search(goal, focus_cell=condition.cell))
                    if kind == "inventory":
                        rows.extend(self._move_intent_offers(goal, motive=SEARCH_REQUIREMENT_MOTIVE))
                continue
            if condition not in active:
                # No old target, grant or edit survives an unreadable sample.
                # A known accepted location/fixture/terrain/plot may be
                # investigated using only current ordinary sensing and travel.
                # Missing stock is not a measured resource shortage.
                if kind != "inventory":
                    rows.extend(self._observation_search(goal, focus_cell=condition.cell))
                continue
            before = len(rows)
            if kind == "location":
                if "MOVE" in self.operations:
                    for place in fixed_places(p):
                        if place.kind == item and place.cell == condition.cell:
                            rows.append(Candidate(Skill("MOVE", "MOVE", "StepOpen", place.target),
                                                  goal.goal_id, goal.strength, observed_target_kind=place.kind))
            elif kind == "inventory":
                stock = self._current_inventory(item)
                if type(stock) is not int or stock >= condition.minimum:
                    continue
                rows.extend(self._inventory_candidates(item, goal))
                # Opening an observed workbench is a prerequisite, not a craft.
                if "OPEN" in self.operations and any(
                    r.operation == "TABLE_CRAFT" and r.product == item
                    and all(type(n := self._current_inventory(name)) is int and n >= need
                            for name, need in r.ingredients)
                    for r in (*frame.production_rules, *(frame.production_catalog.for_products((item,))
                                if frame.production_catalog is not None else ()))
                ):
                    rows.extend(replace(row, observed_target_kind=item)
                                for row in self._work_bindings("OPEN", goal)
                                if row.skill.target.startswith("open:table:"))
            elif kind == "fixture":
                for row in self._work_bindings("PLACE", goal):
                    if row.observed_target_kind != item:
                        continue
                    if condition.cell is not None:
                        cell = row.skill.target.split("#", 1)[0].rsplit(":", 3)[-3:]
                        if tuple(cell) != tuple(str(n) for n in condition.cell):
                            continue
                    rows.append(row)
            elif kind == "terrain":
                for choice in self.terrain_bindings():
                    if choice.cell == condition.cell and ("air" if choice.operation == "DIG" else choice.block) == item:
                        row = self._terrain_candidate(goal, choice)
                        if row is not None:
                            rows.append(row)
            elif kind in {"tilled", "sown", "harvested"}:
                operation = {"tilled":"TILL", "sown":"SOW", "harvested":"HARVEST"}[kind]
                for op in (operation, "PREPARE_HAND"):
                    for binding in self._work_bindings(op, goal):
                        row = agro_choice(frame.agro, op, binding.skill.target)
                        if row is None or row.crop != item or row.cell(op) != condition.cell:
                            continue
                        if op == "PREPARE_HAND":
                            if row.prepare.generic:
                                continue
                            seed = row.prepare.item == CROPS[row.crop]["seed"]
                            if not (kind == "sown" and seed or kind == "tilled" and row.prepare.item in HOES):
                                continue
                        rows.append(replace(binding, observed_target_kind=item))
            if len(rows) == before:
                # No local pickup/dig/craft or direct destination/edit is not
                # proof that the accepted purpose is impossible. Share the
                # same bounded observation/search mechanism as other Needs.
                rows.extend(self._observation_search(goal, focus_cell=condition.cell))
                if kind == "inventory":
                    rows.extend(self._move_intent_offers(goal, motive=SEARCH_REQUIREMENT_MOTIVE))
        return tuple(rows)

    def _outcome_probe_candidates(self):
        """Outcome experiments reuse current ordinary Body offerings."""
        scope = self.motive_scope()
        p = self.perception
        if (scope is None or not p.body_available or self.witnessed_danger()
                or self.threat_active() or p.get("Resting").state.value == 1
                or p.get("Sleeping").state.value == 1):
            return ()
        rows = []
        for choice in self.terrain_bindings():
            probe = ActionProbe(choice.operation, choice.target, choice.block, 0, scope,
                                predicate="ACTION_OBSERVED_OUTCOME", cell=choice.cell)
            rows.append((probe, choice))
        # If a normal independently qualified local MOVE exists, it is a
        # distinct test of travel, never evidence that an edit caused travel.
        if self.area is not None:
            for candidate in self._frontier_offers():
                attempt = candidate.frontier or candidate.local_step
                if candidate.skill.operation != "MOVE" or attempt is None:
                    continue
                if not self.perception.operation_ready("MOVE"):
                    continue
                # A confirmed adjacent arrival tests only that step, not the
                # whole direction. Its endpoint is an independent typed fact.
                local = attempt.local_destination is not None
                basis = (attempt.cell, attempt.local_destination, attempt.evidence) if local else attempt.evidence
                probe = ActionProbe("MOVE", candidate.skill.target, "route_step" if local else "route", 0, scope,
                                    predicate="ACTION_OBSERVED_OUTCOME", cell=attempt.local_destination if local else attempt.cell,
                                    basis=sha256(repr(basis).encode()).hexdigest(), heading=attempt.heading)
                rows.append((probe, candidate))
        unique = {}
        for probe, candidate in rows:
            unique.setdefault(probe, candidate)
        return tuple(unique.items())

    def current_outcome_probe(self, requested):
        """Same observed condition, a fresh ordinary binding, not old authority."""
        for probe, candidate in self._outcome_probe_candidates():
            if replace(probe, target=requested.target) == requested:
                return candidate
        return None

    def action_probes(self):
        p, frame, scope = self.perception, self.perception.body_frame, self.motive_scope()
        if (frame is None or scope is None or self.exploration is None
                or self.witnessed_danger() or self.threat_active()
                or p.get("Resting").state.value == 1 or p.get("Sleeping").state.value == 1):
            return ()
        offers = []
        if "ACQUIRE" in self.operations and p.operation_ready("ACQUIRE"):
            kinds = dict(frame.gather_kinds or ())
            offers.extend(("ACQUIRE", target, kinds.get(target)) for target in gather_targets(p, "ACQUIRE"))
            offers.extend(("ACQUIRE", target, item) for item, target in frame.food_drop_offers)
        if "CRAFT" in self.operations:
            offers.extend(("CRAFT", target, recipe_product(target)) for target in creation_targets(p, "CRAFT"))
        if "PLACE" in self.operations:
            offers.extend(("PLACE", target, placement_product(target)) for target in creation_targets(p, "PLACE"))
        for operation in sorted(MENU_ACTION_OPERATIONS & self.operations):
            offers.extend((operation, target, menu_item(target)) for target in self.menu_targets(operation))
        result = []
        for operation, target, subject in offers:
            count = action_count(frame, operation, subject) if subject else None
            if subject and observed_entity_kind(subject) and type(count) is int and 0 <= count <= 36 * 64:
                probe = ActionProbe(operation, target, subject, count, scope)
                if probe not in result:
                    result.append(probe)
        result.extend(probe for probe, _ in self._outcome_probe_candidates())
        return tuple(result)

    def action_recall_cells(self):
        frame = self.perception.body_frame
        scope = self.motive_scope()
        if frame is None or scope is None:
            return ()
        cells = []
        readback = frame.terrain_readback
        if readback is not None and readback.key[:2] == scope[3]:
            cells.append(readback.key[2:])
        route = frame.route_obstruction
        if route is not None and route.scope == scope[3]:
            cells.append(route.cell)
        cells.extend(c.key[2:] for c in frame.environment_cells if c.key[:2] == scope[3])
        objects = frame.observed_objects
        if objects is not None and objects.scope == scope[3]:
            cells.extend(block.key[:3] for block in objects.current_blocks)
        return tuple(dict.fromkeys(cells))[:16]

    def action_recall_subjects(self):
        pairs = [(probe.operation, probe.subject) for probe in self.action_probes()
                 if probe.predicate == "ACTION_INVENTORY_DELTA"]
        frame = self.perception.body_frame
        if frame is not None:
            # The successfully picked-up entity may now be gone. Current
            # positive stock is still a relevant subject, not a new grant.
            items = tuple(row.subject for row in frame.percepts if row.type in ("Inventory", "MenuStock")
                          and type(row.value) is int and row.value > 0
                          and row.subject not in {"extended", "generic_menu", "furnace_menu"}
                          and observed_entity_kind(row.subject))[:8]
            pairs.extend((operation, item) for operation in sorted(ACTION_OPERATIONS)
                         if operation in self.operations and operation not in {"MOVE", "DIG"} for item in items)
        return tuple(dict.fromkeys(pairs))[:16]

    def offer_action_experiment(self, reply):
        prediction, source = reply.action_prediction, reply.source
        if (prediction is None or self.exploration is None
                or prediction.probe not in dict(source.action_refs).values()
                or (self.current_outcome_probe(prediction.probe) is None
                    if prediction.probe.predicate == "ACTION_OBSERVED_OUTCOME"
                    else prediction.probe not in self.action_probes())
                or EXPERIMENT_GOAL in self.goals):
            return False
        origin = self.goals.get(source.goal_id)
        if origin is None:
            return False
        plan = ActionExperiment(source.ref.request_id, source.input_sequence, prediction)
        offered = self.exploration.offer_action_experiment(plan, origin.strength, self.perception.body_sequence)
        if offered:
            self._experiment_probe_keys = frozenset(
                self._experiment_key(probe) for probe in self.action_probes()
            )
            self._experiment_revision = getattr(self.memory, "pending_action_revision", None)
        return offered

    def action_experiment_candidate(self):
        goal = self.goals.get(EXPERIMENT_GOAL)
        if goal is None or goal.experiment is None:
            return None
        probe = goal.experiment.probe
        if probe.predicate == "ACTION_OBSERVED_OUTCOME":
            row = self.current_outcome_probe(probe)
            if isinstance(row, TerrainChoice):
                row = self._terrain_candidate(goal, row)
            return (replace(row, goal_id=goal.goal_id, score=goal.strength,
                            experiment=goal.experiment, motive_refs=())
                    if isinstance(row, Candidate) else None)
        if probe not in self.action_probes():
            return None
        meter = (CREATE_GOALS[probe.operation][2] if probe.operation in CREATE_GOALS else
                 "MenuOffer" if probe.operation in MENU_ACTION_OPERATIONS else
                 "GatherFood" if (probe.subject, probe.target) in self.perception.body_frame.food_drop_offers
                 else "GatherMaterial")
        return Candidate(Skill(probe.skill_id, probe.operation, meter, probe.target),
                         EXPERIMENT_GOAL, goal.strength, observed_target_kind=probe.subject,
                         experiment=goal.experiment)

    @staticmethod
    def _experiment_key(probe):
        # Compare actual typed facts, not a refreshed Body token. Identity,
        # count, location, route basis and scope remain part of the key.
        return (replace(probe, target="current")
                if probe.predicate == "ACTION_OBSERVED_OUTCOME" else probe)

    def refresh_action_experiment(self):
        goal = self.goals.get(EXPERIMENT_GOAL)
        p, scope = self.perception, self.motive_scope()
        if goal is not None:
            probe = goal.experiment.probe
            count = (0 if probe.predicate == "ACTION_OBSERVED_OUTCOME" else
                     action_count(p.body_frame, probe.operation, probe.subject))
            # Losing an execution binding never consumes a hypothesis.
            if (p.body_epoch != probe.scope[2] or scope is not None and scope != probe.scope
                    or type(count) is int and count != probe.before
                    or p.operation_ready(probe.operation) and scope == probe.scope
                    and p.body_frame is not None and not self.witnessed_danger() and not self.threat_active()
                    and p.get("Resting").state.value != 1 and p.get("Sleeping").state.value != 1
                    and type(count) is int and (self.current_outcome_probe(probe) is None
                        if probe.predicate == "ACTION_OBSERVED_OUTCOME" else probe not in self.action_probes())):
                self.finish_action_experiment(goal.experiment)
            else:
                return False

        # A pending typed prediction is an interest, not an issued operation.
        # On an unchanged available set, no SQLite query or new Goal is needed.
        # Preserve the prior positive set while the Body or threat is unknown,
        # busy, resting or unsafe; those transitions do not prove a new opportunity.
        if (self.exploration is None or scope is None or p.body_frame is None
                or not p.body_available or not self.danger_clear() or self.witnessed_danger()
                or self.threat_active() or p.get("Resting").state.value == 1
                or p.get("Sleeping").state.value == 1):
            return False
        revision = getattr(self.memory, "pending_action_revision", None)
        if not getattr(self.memory, "has_pending_action_experiments", False):
            self._experiment_probe_keys = frozenset()
            self._experiment_revision = revision
            return False
        probes = {self._experiment_key(probe): probe for probe in self.action_probes()
                  if p.operation_ready(probe.operation) and not self.operation_blocked(probe.operation)}
        keys = frozenset(probes)
        previous = self._experiment_probe_keys
        # Unknown readiness/authority cannot constitute newly opened evidence.
        retained = frozenset(key for key in previous
                             if key.scope == scope and (not p.operation_ready(key.operation)
                                                        or self.operation_blocked(key.operation)))
        changed = keys - previous if revision == self._experiment_revision else keys
        self._experiment_probe_keys = keys | retained
        self._experiment_revision = revision
        if not changed:
            return False
        pending = self.memory.pending_action_experiments
        for key, probe in probes.items():
            if key not in changed:
                continue
            for experiment in pending(probe):
                # Memory lookup returns a freshly rebound typed prediction;
                # the candidate path below still checks current physical offers.
                if experiment.probe != probe:
                    continue
                if self.exploration.offer_action_experiment(experiment, 0.12, p.body_sequence):
                    return True
        return False

    def finish_action_experiment(self, experiment):
        goal = self.goals.get(EXPERIMENT_GOAL)
        if experiment is not None and goal is not None and goal.experiment == experiment:
            self.goals.pop(EXPERIMENT_GOAL)

    def _desired_for_need(self, target):
        # This prototype emits proposals from the existing confirmed FOOD
        # episode. The same World relation enumerator also accepts a typed
        # inventory purpose, without a recipe-name or material-name rule.
        if target.target_type is NeedTargetType.FOOD:
            return lambda item: self.memory.classify(item) == "Food"
        if target.target_type is NeedTargetType.INVENTORY:
            return lambda item: item == target.item
        return lambda _: False

    def _need_current(self, target):
        p = self.perception
        if target is None or not p.body_available or target.goal_id not in self.goals:
            return False
        if target.target_type is NeedTargetType.FOOD:
            return target in FOOD_NEEDS and self._confirmed_food_need(target)[0] is not None
        value = self._current_inventory(target.item)
        return type(value) is int and value < target.minimum

    def requirement_options(self, target):
        p, scope = self.perception, self.motive_scope()
        if (
            target is None or scope is None or p.body_frame is None or not self._need_current(target)
            or self.witnessed_danger() or self.threat_active()
        ):
            return ()
        # Avoid scanning every recipe and repeating SQLite classification on
        # every candidate build. Existing Memory resolves the current purpose
        # once; the Body catalog is indexed by actual product.
        products = None
        if target.target_type is NeedTargetType.INVENTORY:
            products = frozenset((target.item,))
        elif target.target_type is NeedTargetType.FOOD and callable(getattr(self.memory, "classified", None)):
            products = frozenset(self.classified("Food"))
        desired = self._desired_for_need(target) if products is None else products.__contains__
        return requirements_for(
            p.body_frame.production_rules, desired,
            self._current_inventory, self.operations, scope, p.body_frame.production_catalog, products,
        )

    def terrain_bindings(self):
        """All current Body-qualified terrain choices, independent of rendering."""
        p, frame = self.perception, self.perception.body_frame
        if (frame is None or (frame.route_obstruction or frame.shelter_review) is None or not p.body_available
                or self.motive_scope() is None or self.witnessed_danger() or self.threat_active()
                or not self.danger_clear() or p.get("Resting").state.value == 1
                or p.get("Sleeping").state.value == 1):
            return ()
        options = tuple(c for c in frame.terrain_choices if c.operation in self.operations
                     and p.operation_ready(c.operation) and (
                         c.target in gather_targets(p, "DIG") if c.operation == "DIG"
                         else c.target in creation_targets(p, "PLACE")))
        return options

    def terrain_options(self):
        # Only this compact set is offered as one-step req:N aliases. A
        # previously accepted exact condition is rechecked against the full
        # live Body set, never a new grant inferred from the old prompt.
        return diverse_shelter_choices(self.terrain_bindings(), PROMPT_TERRAIN_CHOICES)

    @staticmethod
    def _route_same(a, b):
        if type(a) is RouteObstruction and type(b) is RouteObstruction:
            return a.meaning == b.meaning
        return a == b

    def _route_review_basis(self, route):
        frame, scope = self.perception.body_frame, self.motive_scope()
        if type(route) is not RouteObstruction or scope is None or frame is None:
            return None
        heading = route.heading or (0, 0)
        local = _local_evidence(frame, route.cell, heading, "forward", route.scope)
        choices = frozenset((row.operation, row.cell, row.block) for row in self.terrain_bindings())
        return (scope, route.meaning), local, choices

    def refresh_route_construction(self):
        p, frame = self.perception, self.perception.body_frame
        route = (frame.route_obstruction or frame.shelter_review) if frame is not None else None
        options = self.terrain_bindings()
        # A living-space question is grounded in a current ordinary need, not
        # a forced building program triggered by passing an open field.
        if isinstance(route, ShelterReview) and not any(
            self.goals.get(key) is not None and self.goals[key].strength > 0
            for key in (RECOVERY_GOAL, REST_GOAL, SLEEP_GOAL, HOME_GOAL)
        ):
            route = None
        old = self.goals.get(CONSTRUCTION_GOAL)
        if old is not None:
            choice = old.construction
            scope = self.motive_scope()
            objects = frame.observed_objects if frame is not None else None
            replaced_cell = objects is not None and objects.scope == choice.obstruction.scope and any(
                row.key[:3] == choice.cell and (choice.operation == "PLACE" or row.block != choice.block)
                for row in objects.current_blocks
            )
            placed = frame is not None and choice.operation == "PLACE" and (
                State("PlaceCell", 1, choice.target) in frame.percepts)
            if (not self._route_same(choice.obstruction, route) or scope is None or scope[3] != choice.obstruction.scope
                    or replaced_cell or placed):
                self.replace(replace(old, strength=0, sequence=p.body_sequence))
            # Omission or temporary unreadiness only suspends the candidate.
            # It does not consume a chosen desired terrain condition.
        if not self.question_enabled or "MOVE" not in self.operations:
            return False
        # Same blocked pose and previously offered targets are one episode.
        # A temporary missing hand/offer never nominates the same edit again.
        if route is None or self.motive_scope() is None:
            # A temporary unknown/active-operation observation does not
            # consume a reviewed obstruction. A real new route identity
            # (new pose/scope/evidence) opens its own bounded episode.
            goal = self.goals.get(ROUTE_REVIEW_GOAL)
            if (not p.body_available or (frame is not None and frame.walk is not None)
                    or (goal is not None and goal.strength > 0
                        and self._interest_closed.get(ROUTE_REVIEW_GOAL, -1) < goal.sequence)):
                self._route_episode = None  # An interrupted unreviewed goal may reopen.
            if goal is not None:
                self.replace(replace(goal, strength=0, sequence=p.body_sequence))
            return False
        basis = self._route_review_basis(route)
        changed = False
        if basis is not None:
            key, local, choices = basis
            previous = self._route_reviews.get(key)
            if previous is not None:
                old_local, old_choices = previous
                changed = local_material_changed(old_local, local, route.reason) or bool(
                    choices and not old_choices)
                if not changed:
                    return False
            goal = self.goals.get(ROUTE_REVIEW_GOAL)
            if (goal is not None and goal.strength > 0 and self._route_same(goal.review, route)
                    and self._interest_closed.get(ROUTE_REVIEW_GOAL, -1) < goal.sequence):
                opening = self._route_review_opening
                if opening is not None and opening[0] == goal.sequence:
                    _, (start_key, start_local, start_choices) = opening
                    changed = start_key != key or local_material_changed(start_local, local, route.reason) or bool(
                        choices and not start_choices)
                if not changed:
                    return False
        seen = self._route_episode[1] if (not changed and self._route_episode
                and self._route_same(self._route_episode[0], route)) else None
        new = frozenset(options)
        if isinstance(route, ShelterReview) and not new:
            return False
        if seen is not None and new <= seen:
            return False
        self._route_episode = (route, new | (seen or frozenset()))
        self._route_review_opening = (p.body_sequence, basis) if basis is not None else None
        self.replace(Goal(ROUTE_REVIEW_GOAL, 0.15,
            ("観測した空間を生活に適するよう整えたい。何を変更するとよいか考えたい"
             if isinstance(route, ShelterReview) else
             "移動経路が未確認なので、観測できた地形をどう確かめるか考えたい"
             if route.reason == "ROUTE_UNKNOWN" else
             "移動経路が見つからない場所で、観測できた地形の変更が役立つか考えたい"),
            p.body_sequence, review=route))
        return True

    def current_terrain_choice(self, option):
        """Rebind an old observation to a strictly current qualified offer."""
        if not isinstance(option, TerrainChoice):
            return None
        return next((row for row in self.terrain_bindings() if
                     self._route_same(row.obstruction, option.obstruction)
                     and (row.operation, row.target, row.cell, row.block)
                     == (option.operation, option.target, option.cell, option.block)), None)

    def offer_terrain(self, source, option):
        if (not isinstance(source.review, RouteObstruction) or source.goal_id != ROUTE_REVIEW_GOAL
                or option.obstruction != source.review or option not in dict(source.next_goal_refs).values()
                or CONSTRUCTION_GOAL in self.goals):
            return False
        option = self.current_terrain_choice(option)
        if option is None:
            return False
        self.replace(Goal(CONSTRUCTION_GOAL, 0.12,
            ("生活空間を整えるため観測済みの地形を一箇所変えたい"
             if isinstance(source.review, ShelterReview) else
             "移動のため、観測済みの地形を一箇所変えたい"), self.perception.body_sequence,
            construction=option))
        return True

    def _terrain_candidate(self, goal, choice):
        for row in self._work_bindings(choice.operation, goal):
            if row.skill.target == choice.target:
                return replace(row, observed_target_kind=choice.block)
        return None

    def passage_candidates(self, allowed):
        """A still-live travel/search purpose can choose a currently qualified edit.

        QUESTION may advise an edit, but is not a prerequisite for choosing
        an already observed physical option. A wall alone is not a motive.
        """
        frame = self.perception.body_frame
        if (frame is None or type(frame.route_obstruction) is not RouteObstruction
                or "MOVE" not in self.operations):
            return ()
        motives = []
        if self.frontier and AREA_GOAL in allowed and (goal := self.goals.get(AREA_GOAL)) is not None:
            motives.append(goal)
        for need in FOOD_NEEDS:
            if need.goal_id in allowed and (goal := self._confirmed_food_need(need)[0]) is not None:
                motives.append(goal)
        if not motives:
            return ()
        options = self.terrain_bindings()
        return tuple(replace(candidate, score=min(goal.strength, .12), action_motive="OPEN_PASSAGE")
                     for goal in motives for option in options
                     if type(option.obstruction) is RouteObstruction
                     and (candidate := self._terrain_candidate(goal, option)) is not None)

    def construction_candidate(self):
        goal = self.goals.get(CONSTRUCTION_GOAL)
        choice = self.current_terrain_choice(goal.construction) if goal is not None else None
        if choice is None:
            return None
        row = self._terrain_candidate(goal, choice)
        return (replace(row, action_motive="LIVING_SPACE" if isinstance(choice.obstruction, ShelterReview)
                        else "OPEN_PASSAGE") if row is not None else None)

    def completed_construction(self, candidate, result):
        if (CONSTRUCTION_GOAL not in (candidate.goal_id, *candidate.motive_refs) or result.issued_sequence < 0
                or result.outcome not in {"SUCCESS", "FAILED", "UNKNOWN"} or result.reason == "BUSY"):
            return
        goal = self.goals.get(CONSTRUCTION_GOAL)
        if goal is not None and goal.construction is not None and (
            goal.construction.operation, goal.construction.target
        ) == (candidate.skill.operation, candidate.skill.target):
            self.replace(replace(goal, strength=0, sequence=self.perception.body_sequence))
        # A verified edit changes the world even if the coarse shelter
        # geometry is unchanged. Previously presented *other* physical
        # options may now be worth reconsidering. No retry on failure,
        # unknown effect, DEFER, stale scope, or an unchanged target grant.
        p = self.perception
        frame = p.body_frame
        episode = self._route_episode
        if (
            result.outcome == "SUCCESS" and result.terminal_observed
            and (candidate.action_motive == "LIVING_SPACE" or (
                CONSTRUCTION_GOAL in candidate.motive_refs and (goal is None or
                    (goal.construction is not None and isinstance(goal.construction.obstruction, ShelterReview)))))
            and frame is not None and isinstance(frame.shelter_review, ShelterReview)
            and episode is not None and episode[0] == frame.shelter_review
            and self.motive_scope() is not None
            and result.ref.session_id == p.session_id
            and type((result.evidence or {}).get("after")) is int
            and result.issued_sequence < result.evidence["after"] <= p.body_sequence
        ):
            done = frozenset(c for c in episode[1] if
                (c.operation, c.target) == (candidate.skill.operation, candidate.skill.target))
            if done and not done.intersection(self.terrain_bindings()):
                self._route_episode = (episode[0], done)
                self.refresh_route_construction()

    def offer_requirement(self, result):
        source, option = result.source, result.next_goal
        if isinstance(option, TerrainChoice):
            return self.offer_terrain(source, option)
        if (
            option is None or self.exploration is None
            or option not in dict(source.next_goal_refs).values()
            or source.missing_target is None or option.scope != self.motive_scope()
            or source.goal_id != source.missing_target.goal_id
        ):
            return False
        # Same immutable rule and desired condition must still be supported.
        # A decreased or increased *known* stock can update the shortage; an
        # already fulfilled/unknown condition cannot be proposed as missing.
        count, parent = self._current_inventory(option.item), self.goals.get(source.goal_id)
        frame = self.perception.body_frame
        if (
            frame is None or parent is None or not self._need_current(source.missing_target)
            or self.witnessed_danger() or self.threat_active()
            or not self._rule_present(frame, option.rule)
            or option.rule.operation not in self.operations
            or not self._desired_for_need(source.missing_target)(option.rule.product)
            or any(type(self._current_inventory(item)) is not int for item, _ in option.rule.ingredients)
            or type(count) is not int or not 0 <= count < option.minimum
        ):
            return False
        current = replace(option, observed=count)
        return self.exploration.offer_requirement(
            source.missing_target, current, parent, self.perception.body_sequence,
            prior=self._requirement_goal(),
        )

    def refresh_requirement(self):
        goal = self._requirement_goal()
        if goal is None:
            return False
        target, option, p = goal.requirement_parent, goal.requirement, self.perception
        parent = self.goals.get(target.goal_id)
        count = self._current_inventory(option.item)
        fulfilled = (type(count) is int and count >= option.minimum and
                     option.scope == self.motive_scope())
        # If FOOD is freshly available, the original hunger-shortage tactic is
        # obsolete. Unknown or BUSY may suspend it, not assert fulfilment.
        superseded = (target == FOOD_NEED and self._food_match()[1] is TargetMatch.AVAILABLE
                      or target == RESERVE_FOOD_NEED and type(total := self._carry_food_count()) is int
                      and total >= target.minimum)
        contradicted = (p.body_frame is not None and (bool(p.body_frame.production_rules) or p.body_frame.production_catalog is not None)
                        and not self._rule_present(p.body_frame, option.rule))
        if (parent is None or not p.body_available or option.scope != self.motive_scope()
                or superseded or contradicted or fulfilled):
            self.replace(replace(goal, strength=0.0, sequence=p.body_sequence))
            if fulfilled and parent is not None and self.exploration is not None:
                self.exploration.reopen_target_need(target, p.body_epoch, p.body_sequence)
            return True
        score = parent.strength * 0.8
        if score != goal.strength:
            self.replace(replace(goal, strength=score, sequence=p.body_sequence))
            return True
        return False

    def refresh_resource_needs(self):
        p, frame = self.perception, self.perception.body_frame
        desired = {}
        if frame is not None and self.motive_scope() is not None:
            demands = []
            construction = self.goals.get(CONSTRUCTION_GOAL)
            if construction is not None and construction.construction.operation == "PLACE":
                demands.append((construction, construction.construction.block, 1))
            for condition in self.long_goals.active_conditions():
                parent = self.goals.get(self._long_goal_key(condition))
                if parent is None:
                    continue
                if condition.kind in {"fixture", "terrain"} and condition.subject in PLACE_PRODUCTS:
                    demands.append((parent, condition.subject, 1))
                elif condition.kind == "inventory":
                    rules = tuple(dict.fromkeys(r for r in (*frame.production_rules,
                        *(frame.production_catalog.for_products((condition.subject,)) if frame.production_catalog else ()))
                        if r.product == condition.subject and r.operation in self.operations))
                    # Only an input required by every known production alternative is a
                    # generic prerequisite. Ambiguous alternatives belong to the L2 review.
                    if rules:
                        shared = set(dict(rules[0].ingredients))
                        for rule in rules[1:]:
                            shared &= set(dict(rule.ingredients))
                        for item in sorted(shared):
                            minimum = min(dict(r.ingredients)[item] for r in rules)
                            demands.append((parent, item, minimum))
            for parent, item, minimum in demands:
                count = self._current_inventory(item)
                if type(count) is int and 0 <= count < minimum:
                    need = ResourceRequirement(item, minimum, count)
                    key = "acquisition:REQUIRE_RESOURCE:" + sha256((parent.goal_id+":"+item).encode()).hexdigest()[:16]
                    desired[key] = Goal(key, parent.strength*.8,
                        "今の目的に不足する物資を確保したい", p.body_sequence,
                        resource_need=need, resource_parent=parent.goal_id)
        old = {key:goal for key,goal in self.goals.items() if goal.resource_need is not None}
        changed = False
        for key, goal in old.items():
            if key not in desired:
                self.replace(replace(goal, strength=0, sequence=p.body_sequence))
                changed = True
        for key, goal in desired.items():
            if old.get(key) is None or replace(goal, sequence=old[key].sequence) != old[key]:
                self.replace(goal)
                changed = True
        return changed

    def resource_candidates(self, goal):
        p, frame = self.perception, self.perception.body_frame
        need = goal.resource_need
        if (frame is None or goal.resource_parent not in self.goals or self.motive_scope() is None
                or p.get("Resting").state.value == 1 or p.get("Sleeping").state.value == 1):
            return ()
        count = self._current_inventory(need.resource)
        if type(count) is not int or count >= need.minimum:
            return ()
        return self._resource_search(goal, need.resource)

    def requirement_candidates(self, goal):
        p, frame = self.perception, self.perception.body_frame
        option = goal.requirement
        if (option is None or frame is None or option.scope != self.motive_scope()
                or not self._need_current(goal.requirement_parent)
                or not self._rule_present(frame, option.rule)
                or p.get("Resting").state.value == 1 or p.get("Sleeping").state.value == 1):
            return ()
        stock = self._current_inventory(option.item)
        if type(stock) is not int or stock >= option.minimum:
            return ()
        return self._resource_search(goal, option.item)

    def _resource_search(self, goal, item):
        outcomes = list(self._inventory_candidates(item, goal))
        if self.witnessed_danger() or self.threat_active():
            outcomes = [c for c in outcomes if c.skill.operation == "ACQUIRE"]
        if outcomes:
            return tuple(outcomes)
        outcomes = self._observation_search(goal)
        return (*outcomes, *self._move_intent_offers(goal, motive=SEARCH_REQUIREMENT_MOTIVE))

    def _move_intent_episode(self):
        p, frame = self.perception, self.perception.body_frame
        if (frame is None or not p.body_available or frame.subject_origin is None
                or frame.subject_scope is None or self._frame_scopes(frame) - {frame.subject_scope}):
            return None
        scope = p.self_id, p.session_id, p.body_epoch, frame.subject_scope
        return scope, tuple(map(floor, frame.subject_origin))

    def _move_intent_danger(self):
        rows = self.exploration.danger_subjects if self.exploration is not None else ()
        return (self.threat_active(), self.witnessed_danger(),
                frozenset((r.entity_id, r.born_seq, r.kind) for r in rows))

    def _observe_move_intents(self, frame):
        """Retire a pending read only on a related current observation.

        No clock or accumulated failure confidence is involved. A missing
        direction in a partial sample is not contrary evidence. Its current
        material identity, an independently qualified grant, or a changed
        Body/location may reopen it.
        """
        p = self.perception
        if p.body_frame is not frame or not self._pending_move_intents:
            return
        if not p.body_available:
            self._intent_episode = None
            self._pending_move_intents.clear()
            return
        episode = self._move_intent_episode()
        if episode is None:
            return
        if episode != self._intent_episode:
            self._intent_episode = episode
            self._pending_move_intents.clear()
        for row in frame.move_intent_directions:
            if self._pending_move_intents.get(row.control) != row.meaning:
                self._pending_move_intents.pop(row.control, None)
        if walk_grant(p) is not None and frame.walk is not None:
            for view in frontier_views(frame.walk):
                self._pending_move_intents.pop(view.control, None)

    def _move_intent_suppressed(self, row):
        """The same unconfirmed read waits for changed evidence, not time."""
        return (self._move_intent_episode() == self._intent_episode
                and self._pending_move_intents.get(row.control) == row.meaning)

    def reconsider_movement_observation(self):
        p, frame = self.perception, self.perception.body_frame
        # Reuse the already-supported LOOK operation and its exact current
        # Body target. No history is discarded, no movement is admitted.
        if (self.exploration is None or not self.frontier or frame is None
                or not p.body_available or self.threat_active() or not self.danger_clear()
                or p.get("Stationary").state.value != 1
                or p.get("Resting").state.value == 1 or p.get("Sleeping").state.value == 1
                or walk_grant(p) is not None
                or not any(row.status == "UNKNOWN" for row in frame.move_intent_directions)):
            return False
        return self.exploration.reconsider_look(p, self.operations)

    def _move_intent_offers(self, goal, *, motive=None):
        """Current speculative directions; weak evidence permits a fresh read, never a grant."""
        p, frame = self.perception, self.perception.body_frame
        if (not self.move_intent_supported or not self.frontier or "MOVE" not in self.operations
                or not p.body_available or frame is None
                or p.get("Stationary").state.value != 1
                or p.get("Resting").state.value == 1 or p.get("Sleeping").state.value == 1):
            return ()
        episode = self._move_intent_episode()
        if episode is None:
            return ()
        scope, _ = episode
        # No mutation during candidate enumeration. Only selected read-only
        # attempts contribute evidence; old Body and cell keys cannot leak.
        granted_controls = ({view.control for view in frontier_views(frame.walk)}
                            if walk_grant(p) is not None and frame.walk is not None else set())
        return tuple(Candidate(Skill("MOVE", "MOVE", "StepOpen", row.target), goal.goal_id,
                                min(goal.strength, WALK_STRENGTH), action_motive=motive,
                                move_intent=row, move_intent_scope=scope,
                                move_intent_origin=tuple(frame.subject_origin),
                                move_intent_danger=self._move_intent_danger())
                     for row in frame.move_intent_directions
                     if row.status == "UNKNOWN" and not self._move_intent_suppressed(row)
                     and row.control not in granted_controls)

    def admit_move_intent(self, candidate):
        episode = self._move_intent_episode()
        if episode is None or not self.current_move_intent(candidate):
            return False
        if episode != self._intent_episode:
            self._intent_episode = episode
            self._pending_move_intents.clear()
        row = candidate.move_intent
        self._pending_move_intents[row.control] = row.meaning
        return True

    def current_move_intent(self, candidate):
        return any(c.move_intent is not None and c.goal_id == candidate.goal_id
                   and c.skill == candidate.skill and c.same_retry_target(candidate)
                   for c in self.candidates(goal_limit=None, all_motives=True))

    def move_intent_current_scope(self, candidate):
        episode = self._move_intent_episode()
        p = self.perception
        return (episode is not None and episode[0] == candidate.move_intent_scope
                and tuple(p.body_frame.subject_origin) == candidate.move_intent_origin
                and p.get("Stationary").state.value == 1
                and p.get("Resting").state.value != 1 and p.get("Sleeping").state.value != 1
                and self._move_intent_danger() == candidate.move_intent_danger
                and (candidate.action_motive != RETREAT_MOTIVE or self.retreat_still_current(candidate))
                and candidate.goal_id in self.goals)

    def finish_move_intent(self, candidate, reason):
        # A late read must not spend a new Body/location/goal's opportunity,
        # even when the same direction and material label reappear there.
        if (self._move_intent_episode() != self._intent_episode
                or not self.move_intent_current_scope(candidate)):
            return
        selected = candidate.move_intent
        # A refusal before a read is not terrain evidence or an attempted
        # direction. The ordinary owner gates still govern any next choice.
        if not reason.startswith("MOVE_INTENT_") or reason == "MOVE_INTENT_STALE":
            if self._pending_move_intents.get(selected.control) == selected.meaning:
                self._pending_move_intents.pop(selected.control)
            return
        frame = self.perception.body_frame
        row = next((r for r in frame.move_intent_directions
                    if r.control == selected.control and r.direction_xz == selected.direction_xz), None)
        if row is not None and row.status == "UNKNOWN" and reason == "MOVE_INTENT_" + row.reason:
            # The read itself may have changed the material identity. Mark
            # only the exact contemporary unconfirmed result, not another
            # direction and not an unrelated later observation.
            self._pending_move_intents[row.control] = row.meaning
        self.reconsider_movement_observation()

    def _local_step_candidates(self, goal, frame, *, motive=None, focus_cell=None):
        if self.area is None or frame is None or "MOVE" not in self.operations:
            return ()
        p = self.perception
        basis = next(iter(self._purpose_basis((goal.goal_id,))), None)
        options = []
        for place in fixed_places(p):
            if place.kind != "step":
                continue
            attempt = self.area.local_step_attempt(frame, place)
            if attempt is None or self.area.repeated_search(attempt, goal.goal_id, frame, basis=basis):
                continue
            # Existing footprints and previously successful edges are weaker
            # preferences, not physical impossibility or an anti-backtrack rule.
            familiar = self.area.visited(attempt)
            score = min(goal.strength, WALK_STRENGTH * (.5 if familiar else 1))
            if focus_cell is not None and sum((focus_cell[i]-attempt.cell[i])*v
                    for i,v in zip((0,2),attempt.heading,strict=True)) <= 0:
                score = min(score, WALK_STRENGTH*.5)
            options.append(Candidate(Skill("MOVE", "MOVE", "StepOpen", place.target), goal.goal_id, score,
                                     observed_target_kind=place.kind, local_step=attempt,
                                     frontier_revisit=familiar, action_motive=motive))
        return tuple(options)

    def _observation_search(self, goal, *, focus_cell=None):
        """Reuse current view/directional grants for unmet purposes; no forced route."""
        p, frame = self.perception, self.perception.body_frame
        outcomes = []
        # No matched object does not establish impossibility. Reuse ordinary
        # physically qualified view/frontier offers, never fabricate a target.
        for gaze in self.look_options() if "LOOK" in self.operations and LOOK_GOAL in self.goals else ():
            fresh = self.area is None or self.area.fresh_look(frame, gaze)
            if fresh:
                outcomes.append(Candidate(Skill("LOOK", "LOOK", "Gaze", gaze), goal.goal_id,
                                          min(goal.strength, WALK_STRENGTH),
                                          action_motive=SEARCH_REQUIREMENT_MOTIVE, look_direction=self.look_direction(gaze)))
        if self.frontier and self.area is not None and "MOVE" in self.operations and walk_grant(p) is not None:
            basis = next(iter(self._purpose_basis((goal.goal_id,))), None)
            for attempt in self.area.move_attempts(frame):
                if self.area.repeated_search(attempt, goal.goal_id, frame, basis=basis):
                    continue
                fresh = bool(self.area.expected_gain(attempt)) and not self.area.visited(attempt)
                target = frontier_target(walk_grant(p), attempt.control if frame.walk.frontiers else None)
                candidate = Candidate(Skill("MOVE", "MOVE", "StepOpen", target), goal.goal_id,
                                      min(goal.strength, WALK_STRENGTH),
                                      frontier=attempt, frontier_revisit=not fresh,
                                      action_motive=SEARCH_REQUIREMENT_MOTIVE)
                candidate = self._frontier_search_preference(candidate, basis=basis)
                if focus_cell is not None:
                    # A stored accepted cell provides direction preference
                    # only. Any offered alternate route may be chosen by L1;
                    # the actual destination is still this qualified segment.
                    dx = focus_cell[0] - attempt.cell[0]
                    dz = focus_cell[2] - attempt.cell[2]
                    if dx * attempt.heading[0] + dz * attempt.heading[1] <= 0:
                        candidate = replace(candidate, score=min(candidate.score, WALK_STRENGTH * .5))
                outcomes.append(candidate)
        outcomes.extend(self._local_step_candidates(goal, frame, motive=SEARCH_REQUIREMENT_MOTIVE, focus_cell=focus_cell))
        return tuple(outcomes)

    def _work_bindings(self, operation, goal, *, required_item=None, ordinary_only=False):
        """One normal Capability binding factory. Goals only supply motive/score.

        This describes available operations; it never grants a write authority.
        Each Skill still goes through Context, recheck and physical evidence.
        """
        p, frame = self.perception, self.perception.body_frame
        if frame is None or operation not in self.operations or not p.operation_ready(operation):
            return
        def bound(skill, **kw):
            return Candidate(skill, goal.goal_id, goal.strength, **kw)
        if operation in ("CRAFT", "TABLE_CRAFT"):
            menu = (self.menu_targets(operation, required_item=required_item, ordinary_only=ordinary_only)
                    if operation == "TABLE_CRAFT" else ())
            typed = tuple(row for row in self.production_bindings() if row[0] == operation)
            for op, target, item, meter, _ in typed:
                if operation != "TABLE_CRAFT" or target in menu:
                    yield bound(Skill(op, op, meter, target), observed_target_kind=item)
            if operation == "TABLE_CRAFT":
                # A legacy menu peer may not publish a production rule; its
                # already independently authorized offer remains compatible.
                # Never fall back around a current, insufficient recipe.
                products = {r.product for r in frame.production_rules if r.operation == operation}
                for target in menu:
                    if menu_item(target) not in products:
                        yield bound(Skill(operation, operation, "MenuOffer", target),
                                    observed_target_kind=menu_item(target))
        elif operation == "PLACE":
            for target in creation_targets(p, operation):
                yield bound(Skill(operation, operation, CREATE_GOALS[operation][2], target),
                            observed_target_kind=placement_product(target))
        elif operation in MENU_OPERATIONS:
            for target in self.menu_targets(operation, required_item=required_item, ordinary_only=ordinary_only):
                yield bound(Skill(operation, operation, "MenuOffer", target),
                            observed_target_kind=menu_item(target))
        elif operation in AGRO_OPERATIONS:
            for target in agro_targets(p, operation):
                yield bound(Skill("EQUIP" if operation == "PREPARE_HAND" else operation,
                                  operation, "AgroPlot", target))
        elif operation in ("ACQUIRE", "DIG"):
            kinds = dict(frame.gather_kinds or ())
            for target in gather_targets(p, operation):
                yield bound(Skill("PICKUP" if operation == "ACQUIRE" else operation,
                                  operation, "GatherMaterial", target),
                            observed_target_kind=kinds.get(target))
            if operation == "ACQUIRE" and not ordinary_only:
                for item, target in frame.food_drop_offers:
                    yield bound(Skill("PICKUP", "ACQUIRE", "GatherFood", target),
                                observed_target_kind=item)
        elif operation == "MOVE" and "ACQUIRE" in self.operations and frame.observed_objects is not None:
            for opening in approach_openings(p, self.danger_override()):
                place = opening.place
                if place.kind != "item":
                    continue
                item = next((drop.item for drop in frame.observed_objects.drops
                             if drop.key == (place.subject.entity_id, place.subject.born_seq)), None)
                if item is not None:
                    yield bound(Skill("MOVE", "MOVE", "StepOpen", place.target),
                                approach=opening, observed_target_kind=item)

    def _inventory_candidates(self, item, goal):
        frame = self.perception.body_frame
        for operation in ("ACQUIRE", "DIG", "HARVEST", "CRAFT", "WITHDRAW", "TABLE_CRAFT", "MOVE"):
            for row in self._work_bindings(operation, goal, required_item=item):
                product = row.observed_target_kind
                if operation == "DIG":
                    product = observed_dig_product(product)
                elif operation == "HARVEST":
                    plot = agro_choice(frame.agro, operation, row.skill.target)
                    product = CROPS[plot.crop]["product"] if plot is not None else None
                if product == item:
                    yield replace(row, observed_target_kind=(
                        row.observed_target_kind if operation == "DIG" else item))

    def question(self, target=None):
        if not self.question_enabled or self.exploration is None:
            return None
        for purpose in FOOD_NEEDS if target is None else (target,):
            if purpose not in FOOD_NEEDS:
                continue
            goal, need = self._confirmed_food_need(purpose)
            if (goal is not None and not need.attempted
                    and self.question_invalidation(self._question_binding(goal, need.opening_sequence, purpose)) is None):
                skill = Skill("QUESTION", "THINK", "BodyHunger", goal.goal_id, profile="THINK")
                return Candidate(
                    skill, goal.goal_id, min(need.strength, goal.strength),
                    question_opening=need.opening_sequence, question_depth=QuestionDepth.LOW,
                    missing_target=purpose,
                )
        return None

    def motive_scope(self):
        p = self.perception
        frame = p.body_frame
        if frame is None or not p.body_available:
            return None
        scopes = self._frame_scopes(frame)
        if len(scopes) != 1:
            return None
        return p.self_id, p.session_id, p.body_epoch, next(iter(scopes))

    @staticmethod
    def _frame_scopes(frame):
        return {
            item.scope for item in (frame.observed_objects, frame.look_focus, frame.agro, frame.shelter_geometry) if item is not None
        } | {cell.key[:2] for cell in frame.environment_cells} | (
            {frame.route_obstruction.scope} if frame.route_obstruction is not None else set()) | (
            {frame.terrain_readback.key[:2]} if getattr(frame, "terrain_readback", None) is not None else set())

    def subject_observation_epoch(self, target):
        row = self._subject_presence.get(target)
        return row[1] if row is not None and row[0] else None

    def _note_subject_presence(self, frame):
        # Positive reacquisition follows a qualified complete nearby sample
        # without the same birth. Unknown/partial omission is not absence.
        if frame.nearby_subjects is None or frame.subject_scope is None:
            return
        scope = frame.self_id, frame.session_id, self.perception.body_epoch, frame.subject_scope
        if scope != self._subject_presence_scope:
            self._subject_presence.clear()
            self._subject_presence_scope = scope
        unknown_ids = {r.entity_id for r in frame.nearby_subjects if r.born_seq is None}
        seen = {f"subject:{r.entity_id}:{r.born_seq}" for r in frame.nearby_subjects
                if r.born_seq is not None}
        if frame.nearby_subjects_complete:
            for key, (present, generation) in tuple(self._subject_presence.items()):
                if present and key not in seen and int(key.split(":")[1]) not in unknown_ids:
                    self._subject_presence[key] = (False, generation)
        for key in seen:
            old = self._subject_presence.get(key)
            generation = 0 if old is None else old[1] if old[0] else frame.sequence
            remember_recent(self._subject_presence, key, (True, generation), 256)

    def _note_dig_presence(self, frame):
        p = self.perception
        if p.body_frame is not frame:
            return
        scope = frame.self_id, frame.session_id, p.body_epoch
        if scope != self._dig_scope:
            self._dig_presence.clear()
            self._dig_scope = scope
        if not p.body_available or frame.native_probe is not None:
            return
        for target in frame.dig_denials:
            if target in self._dig_presence and self._dig_presence[target][0]:
                self._dig_presence[target] = False, self._dig_presence[target][1]
        for target, _ in frame.dig_grants:
            prior = self._dig_presence.get(target)
            renewal = 0 if prior is None else prior[1] if prior[0] else frame.sequence
            remember_recent(self._dig_presence, target, (True, renewal), 256)

    def dig_observation_epoch(self, target):
        row = self._dig_presence.get(target)
        return row[1] if row is not None and row[0] else None

    def subject_route_observation_epoch(self, target):
        row = self._subject_route_presence.get(target)
        return row[1] if row is not None and row[0] else None

    def _note_subject_route_presence(self, frame):
        """Current positive route projection, not its continuously renewed token.

        Missing from a partial/owned/capped projection cannot establish loss.
        A current complete, stationary Body assessment containing the same
        observed target but no route, followed by an independent positive
        offer, is a material requalification.
        """
        p = self.perception
        if (p.body_frame is not frame or not p.body_available or frame.native_probe is not None
                or walk_grant(p) is None or frame.walk is None):
            return
        walk = frame.walk
        projected = (*walk.approaches, walk.destination)
        offered = {row.target for row in projected if row is not None
                   and row.tracked_identity and valid_route_key(row.route_key)}
        if (walk.frontiers_checked and frame.nearby_subjects_complete is True
                and p.get("Stationary").state.value == 1
                and len(walk.approaches) < APPROACH_OFFER_LIMIT):
            observed = {f"subject:{r.entity_id}:{r.born_seq}" for r in frame.nearby_subjects or ()
                        if r.born_seq is not None}
            for target, (present, generation) in tuple(self._subject_route_presence.items()):
                if present and target in observed and target not in offered:
                    self._subject_route_presence[target] = (False, generation)
        for target in offered:
            prior = self._subject_route_presence.get(target)
            generation = 0 if prior is None else prior[1] if prior[0] else frame.sequence
            remember_recent(self._subject_route_presence, target, (True, generation), 256)

    def note_motive_frame(self, frame):
        p = self.perception
        scope = self.motive_scope()
        if frame.body_change is not None or (
            scope is not None and self._motive_scope is not None and scope != self._motive_scope
        ):
            self.resume.clear()
            self.failure_review.clear()
            self._subject_presence.clear()
            self._subject_route_presence.clear()
            self._route_reviews.clear()
            self._route_review_opening = None
            # A review opening belongs to the current scope. Its plan may
            # remain REVIEW_REQUIRED across a scope change, but the old
            # cached premise must not prevent a fresh review after rebinding.
            self._long_goal_review_basis = ()
            for key in (*REVIEW_QUESTION_GOALS, WILL_GOAL):
                if (goal := self.goals.get(key)) is not None:
                    self.replace(replace(goal, strength=0, sequence=p.sequence))
        if scope is not None or frame.body_change is not None:
            self._motive_scope = scope
        if self.question_enabled:
            self.will.observe(frame, self.long_goal_scope(), observe_possibilities=any(
                row.get("will_mode") and row["state"] in ("PURPOSE_ONLY", "REVIEW_REQUIRED")
                for row in self.long_goals.view()))
            current = self.goals.get(WILL_GOAL)
            if (current is None or self._interest_closed.get(WILL_GOAL, -1) >= current.sequence):
                evidence = self.will.take()
                if evidence is not None:
                    self.replace(Goal(WILL_GOAL, .18, "これからどうなりたいか考えたい",
                                      frame.sequence, will_evidence=evidence))
        self._note_subject_presence(frame)
        self._note_subject_route_presence(frame)
        readback = frame.terrain_readback
        if readback is not None and scope is not None and readback.key[:2] == scope[3]:
            changed = set()
            for key, (local, _) in tuple(self._route_reviews.items()):
                if key[0] == scope and local_readback_changed(local, readback):
                    self._route_reviews.pop(key)
                    changed.add(key[1])
            opening = self._route_review_opening
            if opening is not None:
                _, (key, local, _) = opening
                if key[0] == scope and local_readback_changed(local, readback):
                    self._route_review_opening = None
                    changed.add(key[1])
            if (self._route_episode is not None and type(self._route_episode[0]) is RouteObstruction
                    and self._route_episode[0].meaning in changed):
                self._route_episode = None
        self.refresh_action_experiment()
        self.refresh_route_construction()
        self.reconsider_resume(frame)
        if self.understanding is None:
            return
        mismatch = self.understanding.working_world.observe(frame, p.body_epoch)
        if mismatch is not None and scope is not None:
            self.replace(Goal(
                MISMATCH_GOAL, 0.12, "この場所について知っていたことと、今の観測の違いを確かめたい",
                mismatch.observation_sequence, review=mismatch,
            ))

    def danger_override(self):
        return (self.exploration.danger_override(self.perception.body_frame)
                if self.exploration is not None else _LEGACY_THREAT)

    def danger_clear(self):
        p = self.perception
        override = self.danger_override()
        if override is not _LEGACY_THREAT:
            return override == 0 and not self.threat_active()
        threat = p.get("Threat")
        return p.body_frame is not None and threat.frame is p.body_frame and threat.state.value == 0

    def threat_active(self):
        override = self.danger_override()
        if override is not _LEGACY_THREAT:
            return override == 1  # Unknown current danger is not a categorical physical veto.
        return THREAT_GOAL in self.goals or self.perception.get("Threat").state.value == 1

    def safe_for_resume(self):
        return self.danger_clear() and not self.threat_active()

    def interruption_target(self, candidate):
        if (candidate.skill.skill_id != "MOVE" or candidate.approach is not None
                or candidate.inspection is not None or not self.safe_for_resume()):
            return None
        p = self.perception
        frame, scope = p.body_frame, self.motive_scope()
        if scope is None or frame.observed_objects is None or frame.observed_objects.scope != scope[3]:
            return None
        place = walk_destination(p, candidate.skill.target)
        if (
            place is None or place.subject is not None or candidate.skill.target != place.target
            or not any(b.block == place.kind or b.kind == place.kind for b in frame.observed_objects.blocks)
        ):
            return None
        blocks = tuple(
            b for b in frame.observed_objects.blocks if (b.block == place.kind or b.kind == place.kind)
            and b.key[:3] == place.cell
        )
        if len(blocks) != 1:
            return None  # The walking plane can't identify a block above or below it.
        block, = blocks
        return ResumeTarget(*scope, candidate.goal_id, candidate.skill.skill_id, block.key[:3], block.block)

    def reconsider_resume(self, frame):
        target = self.resume.pending
        p = self.perception
        if target is None or p.body_frame is not frame or not p.body_available:
            return
        scope = self.motive_scope()
        if scope is None:
            return
        if target.scope != scope:
            self.resume.clear()
            return
        objects = frame.observed_objects
        cell = target.cell
        replaced = (objects is not None and objects.scope == scope[3] and any(
            row.key[:3] == cell and row.block != target.observed_block for row in objects.current_blocks))
        readback = frame.terrain_readback
        changed = (readback is not None and readback.key == (*scope[3], *cell)
                   and readback.kind != target.observed_block)
        air = any(row.key == (*scope[3], *cell) and row.kind == "air"
                  for row in frame.environment_cells)
        if replaced or changed or air:
            self.resume.consume()
            return
        # During danger, ordinary Goals may be temporarily suppressed.
        # Only a safe, currently offered exact site with a retired Goal is
        # positive evidence that this interruption no longer has its purpose.
        if (self.safe_for_resume() and target.goal_id not in self.goals
                and walk_grant(p) is not None and any(
                    row.cell == cell and row.kind == target.observed_block for row in fixed_places(p))):
            self.resume.consume()

    def pause_before_dispatch(self, candidate):
        target = candidate.interruption_target
        if target is None or not self.threat_active():
            return False
        if target.scope == self.motive_scope():
            self.resume.pause(target, self.perception.sequence)
        return True  # No MOVE authority, even if the old scope cannot be preserved.

    def frontier_strategy(self, candidate):
        attempt, scope = candidate.frontier, self.motive_scope()
        if attempt is None or scope is None or self.area is None or candidate.action_motive == RETREAT_MOTIVE:
            return None
        if attempt.scope != (*scope[:3], *scope[3]):
            return None
        purpose = next((target for target in FOOD_NEEDS if target.goal_id == candidate.goal_id), None)
        need = self._confirmed_food_need(purpose)[1] if purpose is not None else None
        if purpose is not None and need is None:
            return None
        # Bind a search tactic to the actual goal episode and observed
        # material premise, never to a regranted source sequence or clock.
        episode = need.opening_sequence if need is not None else 0
        premise = attempt.search_evidence if attempt.search_evidence is not None else attempt.evidence
        digest = sha256(repr((premise, episode)).encode()).hexdigest()[:32]
        marker = self.area.coverage_marker
        return Strategy(*scope, candidate.goal_id, candidate.skill.skill_id,
                        ("frontier", *attempt.cell, *attempt.heading, digest,
                         -1 if marker is None else marker))

    def frontier_search_exhausted(self, candidate):
        """Scoped evidence of unproductive success, never route infeasibility."""
        if not candidate.frontier_revisit:
            return False
        strategy = self.frontier_strategy(candidate)
        return strategy is not None and self.failure_review.search_exhausted(strategy)

    def _frontier_search_preference(self, candidate, *, basis=None):
        if candidate.action_motive == RETREAT_MOTIVE or candidate.frontier is None or self.area is None:
            return candidate
        weight = self.area.local_search_weight(candidate.frontier, candidate.goal_id, basis=basis)
        if confidence_band(0., weight)[1]:
            candidate = replace(candidate, score=candidate.score / (1 + weight), frontier_reviewed=True)
        if self.frontier_search_exhausted(candidate):
            candidate = replace(candidate, score=min(candidate.score, WALK_STRENGTH * .5),
                                frontier_reviewed=True)
        return candidate

    def _move_purposes(self, candidate):
        """Bind explicit candidate motives to current, measured shortages."""
        if candidate.action_motive == RETREAT_MOTIVE or self.threat_active() or self.witnessed_danger():
            return ()
        return self._purpose_basis((candidate.goal_id, *candidate.motive_refs))

    def _purpose_basis(self, goal_ids):
        frame = self.perception.body_frame
        if frame is None:
            return ()
        equipment = frame.equipment.slots if frame.equipment is not None else ()
        carried = (tuple(sorted(item for item, n in frame.carried_stock.rows if type(n) is int and n > 0))
                   if frame.carried_stock is not None else
                   tuple(sorted(state.subject for state in frame.percepts
                                if state.type == "Inventory" and type(state.value) is int and state.value > 0)))
        method = sha256(repr((equipment, carried, tuple(sorted(self.operations)))).encode()).hexdigest()[:32]
        result = []
        scope = self.long_goal_scope()
        long_stock = {self._long_goal_key(condition): condition
                      for condition in self.long_goals.active_conditions(scope)
                      if condition.kind == "inventory"} if scope is not None else {}
        for goal_id in dict.fromkeys(goal_ids):
            goal = self.goals.get(goal_id)
            if goal is None:
                continue
            food = next((n for n in FOOD_NEEDS if n.goal_id == goal_id), None)
            if food is not None:
                _, need = self._confirmed_food_need(food)
                if need is None:
                    continue
                items, _ = self._food_stock()
                minimum, episode = food.minimum or 1, need.opening_sequence
            elif (condition := long_stock.get(goal_id)) is not None:
                items = (condition.subject,)
                minimum, episode = condition.minimum, goal.sequence
            elif goal.resource_need is not None and goal.resource_parent in self.goals:
                items = (goal.resource_need.resource,)
                minimum, episode = goal.resource_need.minimum, goal.sequence
            elif goal.requirement is not None and self._need_current(goal.requirement_parent):
                items = (goal.requirement.item,)
                minimum, episode = goal.requirement.minimum, goal.sequence
            else:
                continue
            counts = tuple(self._current_inventory(item) for item in items)
            if counts and all(type(n) is int and n >= 0 for n in counts) and sum(counts) < minimum:
                result.append(Purpose(goal_id, episode, tuple(items), minimum, sum(counts), method))
        return tuple(result)

    @staticmethod
    def _purpose_strategy(strategy, purpose):
        material = sha256(repr((purpose.items, purpose.minimum, purpose.before_count,
                               purpose.method)).encode()).hexdigest()[:32]
        return Strategy(*strategy.scope, purpose.goal_id, strategy.skill,
                        ("purpose", purpose.episode, material))

    def purpose_review_current(self, evidence):
        strategy = evidence.strategy
        return strategy.scope == self.motive_scope() and any(
            self._purpose_strategy(strategy, purpose) == strategy
            for purpose in self._purpose_basis((strategy.goal_id,))
        )

    def purpose_progress(self, strategy, result, *, candidate=None):
        return self.purpose_assessment(strategy, result, candidate=candidate).progress

    def purpose_assessment(self, strategy, result, *, candidate=None):
        """Read-only stages; actual terminal outcome and counts stay separate."""
        if (strategy is None or strategy.scope != self.motive_scope() or not result.terminal_observed):
            return PurposeAssessment()
        evidence = result.evidence or {}
        terminal = self.frontier_terminal(result)
        scope_confirmed = terminal is not None and self._frame_scopes(terminal) == {strategy.world_scope}
        coverage = None
        if (scope_confirmed and candidate is not None and strategy.recipe[0] == "frontier"
                and evidence.get("frontier") == candidate.skill.target and evidence.get("segments") == 1
                and self.area is not None and strategy.recipe[-1] >= 0):
            marker = self.area.coverage_at(terminal)
            if marker is not None and marker >= strategy.recipe[-1]:
                coverage = marker - strategy.recipe[-1]
        measurements = purpose_measurements(strategy, result, terminal,
            world_scope=strategy.world_scope if scope_confirmed else None)
        if candidate is None or not measurements or self.threat_active() or self.witnessed_danger():
            return PurposeAssessment(measurements, coverage_revision_gain=coverage)
        # A positively observed resource can still be useful after a
        # non-arrival. Absence during an incomplete search is not a negative
        # finding. Never turn a partial traversal into physical success.
        arrived = move_evaluation(result)["arrival"]
        partial = not arrived and bool(evidence.get("stopped_route"))
        if (terminal is None or not evidence.get("native_session")
                or not scope_confirmed
                or evidence.get("move_stop_reason") == "POSE_UNCONFIRMED"
                or type(evidence.get("after")) is not int
                or not result.issued_sequence < terminal.sequence <= self.perception.body_sequence
                or not (arrived or partial)):
            return PurposeAssessment(measurements, coverage_revision_gain=coverage)
        if strategy.recipe[0] == "frontier" and (
                evidence.get("frontier") != candidate.skill.target or evidence.get("segments") != 1):
            return PurposeAssessment(measurements, coverage_revision_gain=coverage)
        if (State("NearbyReady", 1) not in terminal.percepts
                or State("Threat", 1) in terminal.percepts):
            return PurposeAssessment(measurements, coverage_revision_gain=coverage)
        fresh = self._move_purposes(candidate)
        rows = []
        for measurement in measurements:
            purpose = measurement.purpose
            # Collection is an independently confirmed effect, not an
            # arrival or a failed approach. No stock count is invented.
            if partial and measurement.collection is not None:
                continue  # The collection has its own proven effect.
            after_count = measurement.after_count
            if after_count is None:
                continue
            if after_count > purpose.before_count:
                stage = "GOAL_MET" if after_count >= purpose.minimum else "ACQUIRED"
            elif after_count != purpose.before_count or purpose not in fresh:
                continue  # Different, lost or unknown shortage/method: not comparable.
            else:
                drops = terminal.observed_objects.drops if terminal.observed_objects is not None else ()
                known_food = purpose.goal_id in FOOD_NEED_GOALS
                recognized = any(drop.item in purpose.items for drop in drops) or (
                    known_food and any(self.classify_entity(kind) == "FoodSource"
                                       for kind in terminal.observed_entity_kinds))
                if not known_food and terminal.observed_objects is not None:
                    recognized |= any(observed_dig_product(block.block) in purpose.items
                                      for block in terminal.observed_objects.current_blocks)
                if strategy.recipe[0] == "subject":
                    stage = "APPROACH_UNFINISHED" if partial else "APPROACH_REACHED"
                elif arrived and strategy.recipe[0] == "place" and candidate.local_step is None:
                    stage = "APPROACH_REACHED"
                elif recognized:
                    stage = "RESOURCE_RECOGNIZED"
                elif partial:
                    continue
                else:
                    stage = "RESOURCE_NOT_OBSERVED"
            row = dict(goal_id=purpose.goal_id, stage=stage,
                       before_count=purpose.before_count, after_count=after_count,
                       outcome=result.outcome, reason=result.reason)
            if strategy.recipe[0] == "subject" and candidate.approach is not None:
                row["subject_kind"] = candidate.approach.place.kind
            rows.append(row)
        return PurposeAssessment(measurements, tuple(rows), coverage)

    def move_strategy(self, candidate):
        p = self.perception
        scope = self.motive_scope()
        if scope is None or candidate.skill.skill_id != "MOVE" or candidate.skill.meter != "StepOpen":
            return None
        if candidate.frontier is not None:
            strategy = self.frontier_strategy(candidate)
            return replace(strategy, purposes=self._move_purposes(candidate)) if strategy is not None else None
        place = walk_destination(p, candidate.skill.target)
        if place is not None and candidate.skill.target == place.target:
            recipe = (("subject", place.subject.entity_id, place.subject.born_seq)
                      if place.tracked_identity else ("place", *place.cell, place.kind))
        elif candidate.skill.target == adjacent_target(p) and p.body_frame.walk is not None:
            walk = p.body_frame.walk
            facts = tuple(p.get("Position" + axis) for axis in "XYZ")
            if walk.direction_xz is None or any(
                f.frame is not p.body_frame or type(f.state.value) is not int for f in facts
            ):
                return None
            # "Forward" in the opposite heading is a different approach.
            direction = tuple(round(v * 1_000_000) for v in walk.direction_xz)
            recipe = ("short", *(f.state.value for f in facts), walk.control, *direction)
        else:
            return None
        return Strategy(*scope, candidate.goal_id, candidate.skill.skill_id, recipe,
                        self._move_purposes(candidate))

    def effect_motive(self, candidate):
        """Stable direction-specific purpose, not an evolving Goal.sequence."""
        goal = self.goals.get(candidate.goal_id)
        if goal is None:
            return (candidate.goal_id, candidate.action_motive)
        explicit = None
        if goal.resource_need is not None:
            explicit = (goal.resource_parent, goal.resource_need.resource, goal.resource_need.minimum)
        elif goal.requirement is not None:
            explicit = (goal.requirement_parent.goal_id if goal.requirement_parent is not None else None,
                        goal.requirement.item, goal.requirement.minimum)
        elif goal.construction is not None:
            c = goal.construction
            explicit = (c.operation, c.cell, c.block)
        if candidate.experiment is not None:
            explicit = (candidate.experiment.question_id, candidate.experiment.prediction.hypothesis_index)
        conditions = tuple((row["plan_id"], row["index"], repr(row["current"]))
                           for row in self.long_goal_provenance(candidate.goal_id))
        return (candidate.goal_id, goal.description, candidate.action_motive, explicit, conditions)

    def effect_reversal_candidate(self, candidate):
        frame, scope = self.perception.body_frame, self.motive_scope()
        if (scope is None or frame is None or self.witnessed_danger() or self.threat_active()
                or candidate.skill.operation not in {"DIG", "PLACE"}):
            return candidate
        operation, target = candidate.skill.operation, candidate.skill.target
        if operation == "PLACE":
            decoded = placement_cell(target)
            cells = (decoded[1],) if decoded is not None and decoded[0] == scope[3] else ()
        else:
            # The Native DIG ref is stable for one Self/body/scoped cell. A
            # previous exact measured transition supplies its location; the
            # current positively observed block and ref must still match.
            cells = self.failure_review.reversal_cells(scope, target)
        motive = self.effect_motive(candidate)
        for cell in cells:
            transition = terrain_effect_offer(frame, operation, target, scope[3], cell)
            if transition is None:
                continue
            weight = self.failure_review.reversal_weight(scope, cell, *transition, motive,
                                                          effect_context(frame, cell), frame.observed_at)
            if weight:
                return replace(candidate, score=candidate.score / (1 + 8 * weight), effect_reversal=True)
        return candidate

    def completed_effect(self, candidate, result, motive):
        effect = result.state_effect
        if (effect is None or not result.terminal_observed or result.outcome != "SUCCESS"
                or effect.scope != self.motive_scope()
                or (effect.operation, effect.target) != (candidate.skill.operation, candidate.skill.target)):
            return None
        pattern = self.failure_review.complete_effect(effect, candidate.goal_id, motive)
        if pattern is not None:
            self._refresh_purpose_review(effect.after_sequence)
        return pattern

    def _effect_review_current(self, evidence):
        if evidence.reversal is None:
            return False
        frame, scope = self.perception.body_frame, self.motive_scope()
        last = evidence.reversal[-1].effect
        if scope != last.scope or frame is None or not last.context.agrees(effect_context(frame, last.cell)):
            return False
        # An explicit different positive state invalidates this particular
        # cycle. Mere missing/limited current observation is not a denial.
        objects = frame.observed_objects
        if objects is not None and any(b.key[:3] == last.cell and b.block not in {last.before, last.after}
                                       for b in objects.current_blocks):
            return False
        readback = frame.terrain_readback
        if readback is not None and readback.key == (*scope[3], *last.cell) and readback.kind not in {last.before, last.after}:
            return False
        return True

    def frontier_terminal(self, result):
        """Only a matching, settled read can establish search/landing facts."""
        p = self.perception
        evidence = result.evidence or {}
        if evidence.get("pose_confirmed") is False:
            return None  # Released authority alone does not attest a stopped location.
        after = evidence.get("after")
        frame = getattr(result, "settled_frame", None)
        if frame is None and p.body_frame is not None and p.body_frame.sequence == after:
            frame = p.body_frame
        return frame if frame is not None and (
            (frame.self_id, frame.session_id) == (p.self_id, p.session_id)
            and frame.sequence == after and frame.body_change is None
            and frame.native_probe is not None and frame.native_probe.endswith(":next")
        ) else None

    def completed_move(self, strategy, result, *, candidate=None, assessment=None):
        if strategy is None:
            return
        if strategy.scope != self.motive_scope():
            self.failure_review.interrupt(strategy)
            return
        evidence = result.evidence or {}
        after = evidence.get("after")
        if assessment is None:
            assessment = self.purpose_assessment(strategy, result, candidate=candidate) if strategy.purposes else PurposeAssessment()
        if trace.active() and assessment.measurements:
            trace.emit("world.move_purpose_evaluation", ref=result.ref, outcome=result.outcome,
                       reason=result.reason, observations=tuple(m.diagnostic() for m in assessment.measurements))
        if (
            type(after) is not int or not result.issued_sequence < after <= self.perception.body_sequence
            or not evidence.get("native_session")
            or (strategy.recipe[0] == "frontier" and (
                candidate is None or candidate.frontier is None
                or evidence.get("frontier") != candidate.skill.target
                or evidence.get("segments") != 1
            ))
            or (strategy.recipe[0] == "place" and (
                type(evidence.get("segments")) is not int or evidence["segments"] < 1
            ))
            or (strategy.recipe[0] == "short" and (
                not all(type(evidence.get(k)) is int for k in ("before", "ack", "stop"))
                or not evidence["before"] < evidence["ack"] < evidence["stop"] < after
            ))
        ):
            self.failure_review.interrupt(strategy)
            return
        search_stalled = (
            strategy.recipe[0] == "frontier" and candidate.frontier_revisit
            and (result.outcome, result.reason) == ("SUCCESS", "DESTINATION_ARRIVED")
            and strategy.recipe[-1] >= 0 and self.frontier_strategy(candidate) == strategy
            and candidate.goal_id in self.goals and self.frontier_terminal(result) is not None
            and not assessment.coverage_revision_gain
        )
        if search_stalled and candidate.goal_id in FOOD_NEED_GOALS:
            # A newly observed food source/drop is genuine progress even
            # before acquisition. Use the matched final read, not a later
            # omission; a still-current positive source also defeats review.
            def seen_food(frame):
                return frame is not None and (
                    any(self.classify_entity(kind) == "FoodSource" for kind in frame.observed_entity_kinds)
                    or frame.observed_objects is not None and any(
                        drop.item is not None and self.memory.classify(drop.item) == "Food"
                        for drop in frame.observed_objects.drops
                    )
                )

            terminal = self.frontier_terminal(result)
            search_stalled = (
                State("NearbyReady", 1) in terminal.percepts
                and not seen_food(terminal) and not seen_food(self.perception.body_frame)
            )
        pattern = self.failure_review.complete(
            strategy, after, result.ref.run_id, True, result.outcome, result.reason,
            search_stalled=search_stalled,
            physical_failure=move_evaluation(result)["physical_failure"],
        )
        rows = assessment.progress
        acquired = {m.purpose.goal_id for m in assessment.measurements if m.collection is not None}
        for purpose in strategy.purposes:
            if purpose.goal_id in acquired:
                self.failure_review.interrupt(self._purpose_strategy(strategy, purpose))
        for row in rows:
            purpose = next(p for p in strategy.purposes if p.goal_id == row["goal_id"])
            if result.outcome == "UNKNOWN" and purpose.goal_id in acquired:
                continue
            aggregate = self.failure_review.complete_purpose(
                self._purpose_strategy(strategy, purpose), after, result.ref.run_id,
                stage=row["stage"], outcome=row["outcome"], reason=row["reason"],
            )
            pattern = pattern or aggregate
        if strategy.purposes:
            current = self.goals.get(REVIEW_MOVE_GOAL)
            if (current is not None and current.strength > 0
                    and self._interest_closed.get(REVIEW_MOVE_GOAL, -1) < current.sequence
                    and self._interest_present(current, self.perception.body_frame)):
                return  # Keep the already offered, still-valid question.
            if pattern is None:
                self._refresh_purpose_review(after)
        if pattern is not None:
            self.replace(Goal(
                REVIEW_MOVE_GOAL, self._purpose_review_strength(pattern) if pattern.strategy.recipe[0] == "purpose" else .14,
                ("目的の不足が続いているので、ほかの手段を考えたい"
                 if pattern.strategy.recipe[0] == "purpose" else
                 "同じ経路を歩けたが目的に進展がないので、ほかの調べ方を考えたい"
                 if pattern.search_stalled else "同じやり方の移動が続けて失敗したので、理由を見直したい"),
                after, review=pattern,
            ))

    def _purpose_review_strength(self, evidence):
        # Review competes at the current unresolved motive's urgency. It is
        # another ordinary option, not a command to select QUESTION.
        parent = self.goals.get(evidence.strategy.goal_id)
        return max(.14, parent.strength) if parent is not None else .14

    def _refresh_purpose_review(self, sequence):
        if self.threat_active() or self.witnessed_danger():
            return False
        current = self.goals.get(REVIEW_MOVE_GOAL)
        if (current is not None and current.strength > 0
                and self._interest_closed.get(REVIEW_MOVE_GOAL, -1) < current.sequence
                and self._interest_present(current, self.perception.body_frame)):
            return False
        for evidence in self.failure_review.pending_effects():
            frame = self.perception.body_frame
            if (self._effect_review_current(evidence) and self.failure_review.matches(
                    evidence, sequence, self.motive_scope(), observed_at=frame.observed_at)):
                self.replace(Goal(REVIEW_MOVE_GOAL, self._purpose_review_strength(evidence),
                                  "配置や状態変更の効果を互いに取り消しているので、目的と手段を見直したい",
                                  sequence, review=evidence))
                return True
        for evidence in self.failure_review.pending_purposes():
            if self.purpose_review_current(evidence):
                self.replace(Goal(REVIEW_MOVE_GOAL, self._purpose_review_strength(evidence), "目的の不足が続いているので、ほかの手段を考えたい",
                                  sequence, review=evidence))
                return True
        return False

    def _interest_present(self, goal, frame):
        p = self.perception
        if goal.goal_id == LONG_GOAL_REVIEW:
            return bool(self.long_goal_review_basis()) and self.goals.get(LONG_GOAL_REVIEW) == goal
        if goal.goal_id == WILL_GOAL:
            return (self.long_goal_scope() is not None and goal.will_evidence is not None
                    and self.goals.get(WILL_GOAL) == goal)
        if isinstance(goal.review, WorldMismatch):
            return (
                self.understanding is not None and self.motive_scope() is not None
                and self.understanding.working_world.matches(goal.review, frame, p.body_epoch, p.sequence)
            )
        if isinstance(goal.review, FailureEvidence):
            return (self.failure_review.matches(goal.review, p.sequence, self.motive_scope(),
                        observed_at=frame.observed_at if frame is not None else None)
                    and (goal.review.reversal is None or self._effect_review_current(goal.review))
                    and (goal.review.strategy.recipe[0] != "purpose" or self.purpose_review_current(goal.review)))
        if isinstance(goal.review, RouteObstruction):
            return self._route_same(frame.route_obstruction or frame.shelter_review, goal.review) and self.motive_scope() is not None
        return goal.interest_present(frame)

    def observe_curiosity(self, frame):
        if frame is not self.perception.body_frame:
            return set()
        opened = set()
        for key in INTRINSIC_QUESTION_GOALS:
            goal = self.goals.get(key)
            if goal is None:
                continue
            if not self._interest_present(goal, frame):
                # Loss of sight revokes this opening, not the earlier observation.
                self._close_interest(key, goal.sequence, considered=False)
            elif goal.sequence == frame.sequence and self.curiosity_question(key) is not None:
                opened.add(key)
        if self._refresh_purpose_review(frame.sequence) and self.curiosity_question(REVIEW_MOVE_GOAL) is not None:
            opened.add(REVIEW_MOVE_GOAL)
        return opened

    def acknowledge_novelty(self, goal):
        self.exploration.mark_novelty(goal)
        current = self.goals.get(CURIOSITY_GOAL)
        if (current is not None and current.sequence > goal.sequence
                and self.exploration._novelty_key(current) == self.exploration._novelty_key(goal)):
            # A valid in-flight L1 acknowledgement may arrive after a
            # visibility gap reopened the same novelty type. It still counts
            # as considered; do not schedule a duplicate decision. Never
            # acknowledge a different type or revive the old opening.
            self._close_interest(CURIOSITY_GOAL, current.sequence, considered=False)

    def _close_interest(self, key, sequence, *, considered=True):
        self._interest_closed[key] = max(self._interest_closed.get(key, -1), sequence)
        if key == CURIOSITY_GOAL and self.exploration is not None:
            self.exploration.finish_novelty(sequence, considered=considered)

    def curiosity_question(self, key=CURIOSITY_GOAL):
        goal, p = self.goals.get(key), self.perception
        if (
            self.question_enabled and goal is not None and p.body_available
            and self._interest_closed.get(key, -1) < goal.sequence and p.body_since <= goal.sequence
            and self.question_invalidation(self._question_binding(goal, goal.sequence)) is None
        ):
            meter = (
                "CognitiveReview" if goal.review is not None or key in (LONG_GOAL_REVIEW, WILL_GOAL) else
                "LookInterest" if goal.observed_look is not None else
                "EnvironmentChange" if goal.observed_change is not None else
                "ObservedBlock" if goal.observed_block is not None else
                "EnvironmentFeature" if goal.observed_feature is not None else "NearbyKind"
            )
            skill = Skill("QUESTION", "THINK", meter, goal.goal_id, profile="THINK")
            return Candidate(
                skill, goal.goal_id, goal.strength, question_opening=goal.sequence,
                question_depth=QuestionDepth.LOW,
            )
        return None

    def _extra_question_depth(self, strength):
        if self.question_budget is not None:
            for depth, minimum in ((QuestionDepth.HIGH, 0.8), (QuestionDepth.MID, 0.5)):
                if strength >= minimum and self.question_budget.max_output_tokens >= depth.limits[1]:
                    return depth
        return None

    def current_question(self, candidate):
        # The chosen preset is fixed. A score change does not remap a valid opening.
        depth = candidate.question_depth
        if not isinstance(depth, QuestionDepth) or (
            depth is not QuestionDepth.LOW and depth is not self._extra_question_depth(candidate.score)
        ):
            return None
        current = (
            self.curiosity_question(candidate.goal_id)
            if candidate.goal_id in INTRINSIC_QUESTION_GOALS else self.question(candidate.missing_target)
        )
        if (
            current is not None and candidate.skill == current.skill
            and candidate.goal_id == current.goal_id
            and candidate.question_opening == current.question_opening
            and candidate.missing_target == current.missing_target
        ):
            return current
        return None

    def _question_binding(self, goal, opening, missing_target=None):
        """One typed premise used by SELECT offers and the live THINK gate."""
        scope = self.motive_scope()
        world = goal.observed_look.scope if goal.observed_look is not None else (
            scope[3] if scope is not None else None
        )
        return RunningQuestion(goal, self.perception.body_epoch, world,
                               opening_sequence=opening, missing_target=missing_target)

    def bind_question(self, candidate):
        if candidate.skill.skill_id != "QUESTION" or self.current_question(candidate) is None:
            return None
        binding = self._question_binding(self.goals[candidate.goal_id],
                                         candidate.question_opening, candidate.missing_target)
        return binding if self.question_invalidation(binding) is None else None

    def question_invalidation(self, binding):
        """Distinguish a retired current opportunity from hard evidence loss."""
        p = self.perception
        frame = p.body_frame
        opening = binding.opening_sequence if binding.opening_sequence is not None else binding.goal.sequence
        if (not self.question_enabled or not p.body_available
                or p.body_epoch != binding.body_epoch or p.body_since > opening
                or frame is None or frame.body_change is not None or frame.damage is not None
                or self.threat_active()
                or binding.world is not None and self._frame_scopes(frame) - {binding.world}):
            return "HARD_CONTEXT_CHANGED"
        goal = binding.goal
        if isinstance(goal.review, RouteObstruction):
            if (not self._route_same(frame.route_obstruction or frame.shelter_review, goal.review) or self.goals.get(ROUTE_REVIEW_GOAL) != goal):
                return "ROUTE_CHANGED"
            return None
        if binding.missing_target is not None:
            current, need = self._confirmed_food_need(binding.missing_target)
            if (current is None or need is None or need.attempted
                    or current.goal_id != goal.goal_id or need.opening_sequence != opening):
                return "NEED_CHANGED"
            return None
        if goal.observed_look is not None:
            look = goal.observed_look
            if look.contradicted(frame):
                return "HARD_OBSERVATION_CONTRADICTION"
            if not look.present(frame):
                return "OBSERVATION_UNSAMPLED"
        # Explicit replacement at the same independently observed cell is
        # not equivalent to a bounded view that omitted the old subject.
        cell = None
        if goal.observed_block is not None:
            block = goal.observed_block.block
            cell = (*goal.observed_block.scope, *block.key[:3])
            expected = block.block
        elif goal.observed_change is not None:
            after = goal.observed_change.after
            cell, expected = after.key, after.kind
        if cell is not None:
            objects, view = frame.observed_objects, frame.look_focus
            if (any(c.key == cell and (c.kind == "air" and expected != "air"
                        or c.kind == "flower" and expected == "air") for c in frame.environment_cells)
                    or objects is not None and objects.scope == cell[:2]
                    and any(b.key[:3] == cell[2:] and b.block != expected for b in objects.blocks)
                    or view is not None and view.scope == cell[:2]
                    and (any(t.cell == cell[2:] and t.block != expected for t in view.terrain)
                         or view.front_surface is not None
                         and (view.front_surface.x, view.front_surface.y, view.front_surface.z) == cell[2:]
                         and view.front_surface.block != expected)):
                return "HARD_OBSERVATION_CONTRADICTION"
        if not self._interest_present(goal, frame):
            # Existing typed review evidence has its own current predicate;
            # do not loosen a positive mismatch/failure review authority here.
            return "HARD_REVIEW_CHANGED" if goal.review is not None else "OBSERVATION_UNSAMPLED"
        return None

    def running_question_valid(self, binding):
        return not binding.revoked and self.question_invalidation(binding) is None

    def bound_question_goal(self, candidate, binding=None):
        if binding is None:
            return self.goals[candidate.goal_id] if self.current_question(candidate) is not None else None
        if (candidate.goal_id == binding.goal.goal_id
                and candidate.question_opening == binding.opening_sequence
                and self.running_question_valid(binding)):
            return binding.goal
        return None

    def acknowledge_will_review(self, source):
        if isinstance(source.review, FailureEvidence):
            self.will.note_reviewed(source.review, self.long_goal_scope())
        if source.goal_id != LONG_GOAL_REVIEW:
            return
        # A fitted QUESTION can consider only the exact presented Will IDs.
        # Do not retire an unpresented purpose or one merely omitted by budget.
        for row in self.long_goals.view():
            if row["state"] in ("PURPOSE_ONLY", "REVIEW_REQUIRED") and row["plan_id"] in source.will_plan_ids:
                self._will_bases[row["plan_id"]] = self.will.revision

    def finish_question(self, candidate, binding=None):
        opening = candidate.question_opening
        if opening is None:
            return
        if candidate.goal_id in INTRINSIC_QUESTION_GOALS:
            self._close_interest(candidate.goal_id, opening)
            goal = binding.goal if binding is not None else self.goals.get(candidate.goal_id)
            if goal is not None and goal.sequence == opening and isinstance(goal.review, RouteObstruction):
                reviewed = self._route_review_opening
                if reviewed is not None and reviewed[0] == opening:
                    key, local, choices = reviewed[1]
                    if key[0] == self.motive_scope():
                        remember_recent(self._route_reviews, key, (local, choices), 64)
            if goal is not None and goal.sequence == opening and isinstance(goal.review, FailureEvidence):
                self.failure_review.consume(goal.review)
        elif candidate.missing_target is not None and self.exploration is not None:
            self.exploration.finish_target_need(
                candidate.missing_target, self.perception.body_epoch, opening,
            )

    def _anchors(self):
        p = self.perception
        frame = p.body_frame
        objects = frame.observed_objects if frame is not None else None
        if (objects is None or frame.adjacent_direction is None
                or "MOVE" not in self.operations or self.immediate_threat()):
            return ()
        step = adjacent_target(p)
        positions = tuple(p.get(axis) for axis in ("PositionX", "PositionY", "PositionZ"))
        if step is None or any(o.frame is not frame or o.state.value is None for o in positions):
            return ()
        x, y, z = (o.state.value for o in positions)
        dx, dz = frame.adjacent_direction
        return tuple(
            InspectionAnchor(step, objects.scope, p.body_epoch, block)
            for block in objects.blocks
            # The one step gets closer to a current local anchor without aiming at the block.
            if 2 <= (block.x - x) * dx + (block.z - z) * dz <= 4
            and abs((block.x - x) * dz - (block.z - z) * dx) <= 1
            and abs(block.y - y) <= 1
        )

    def question_observations(self):
        frame = self.perception.body_frame
        if frame is None:
            return (), ()
        objects = frame.observed_objects
        anchors = {a.block: a for a in self._anchors()}
        rows, refs = [], []
        for i, block in enumerate(objects.blocks if objects else (), 1):
            row = {"observed_block": block.block}
            if block in anchors:
                alias = f"obs:{i}"
                row["ref"] = alias
                refs.append((alias, anchors[block]))
            rows.append(row)
        # Registry presence, not visual coverage or access to an item.
        rows.extend({"tracked_drop": drop.item} for drop in (objects.drops[:2] if objects else ()))
        # Nearby presence, not target access, identity, or a physical inspection.
        rows.extend({"nearby_kind": kind} for kind in frame.observed_entity_kinds[:2])
        return tuple(rows), tuple(refs)

    def _inspection_origin(self, plan):
        origin = self.goals.get(plan.origin_goal)
        if origin is None or plan.anchor not in self._anchors():
            return None
        if plan.missing_target is not None:
            need = self.exploration.target_need(plan.missing_target)
            if (
                need is None or need.body_epoch != self.perception.body_epoch
                or need.opening_sequence != plan.opening_sequence or not need.strength
                or self.perception.get("BodyHunger").state.value is None
                or self._confirmed_food_need(plan.missing_target)[0] is None
            ):
                return None
        elif (
            plan.origin_goal not in INTRINSIC_QUESTION_GOALS
            or origin.sequence != plan.opening_sequence
            or not origin.interest_present(self.perception.body_frame)
        ):
            return None
        return origin

    def offer_inspection(self, result):
        source = result.source
        anchor = result.check
        if (
            anchor is None or self.exploration is None
            or anchor not in dict(source.inspection_refs).values()
        ):
            return False
        plan = Inspection(
            anchor, source.goal_id, source.opening_sequence, source.missing_target,
            source.ref.request_id,
        )
        origin = self._inspection_origin(plan)
        return origin is not None and self.exploration.offer_inspection(
            plan, min(origin.strength, 0.2), self.perception.body_sequence,
        )

    def inspection_candidate(self, *, rank_step=True):
        goal = self.goals.get(VERIFY_GOAL)
        if goal is None or goal.inspection is None:
            return None
        plan = goal.inspection
        origin = self._inspection_origin(plan)
        if origin is None:
            return None
        skill = Skill("MOVE", "MOVE", "StepOpen", plan.anchor.target)
        interest = min(goal.strength, origin.strength)
        # Keep the ordinary physical option's priority; do not inflate the inspection Goal.
        ordinary = self.goals.get(STEP_GOAL) if rank_step else None
        score = max(interest, ordinary.strength) if ordinary is not None else interest
        return Candidate(skill, VERIFY_GOAL, score, inspection=plan)

    def refresh_inspection(self):
        goal = self.goals.get(VERIFY_GOAL)
        if goal is not None and self.inspection_candidate() is None:
            self.finish_inspection(goal.inspection)

    def finish_inspection(self, plan):
        goal = self.goals.get(VERIFY_GOAL)
        if plan is not None and goal is not None and goal.inspection == plan:
            self.goals.pop(VERIFY_GOAL)

    def imagine(self):
        p, goal = self.perception, self.goals.get(IMAGINE_GOAL)
        if (
            not self.imagine_enabled or self.imagine_operations is None or goal is None
            or not p.body_available or self.threat_active() or goal.sequence < p.body_since
            or goal.idle_landmark not in idle_landmarks(
                p.body_frame, self.imagine_operations, danger=self.danger_override(), body_epoch=p.body_epoch)
        ):
            return None
        curiosity = self.curiosity_question()
        if curiosity is not None and self.question_presentable(curiosity):
            observed = self.goals[CURIOSITY_GOAL].observed_feature
            landmark = goal.idle_landmark
            # Historical coarse observation feature tokens ("trunk" is
            # represented as "tree_part") carry no target authority.
            coarse_kind = landmark.kind
            if coarse_kind == "trunk":
                coarse_kind = "tree_part"
            curiosity_goal = self.goals[CURIOSITY_GOAL]
            if ((observed is not None and observed.kind == coarse_kind)
                    or curiosity_goal.observed_block == landmark
                    or (landmark.entity is not None and curiosity_goal.observed_kind == landmark.entity[2])):
                return None  # Checking this scene already has its normal QUESTION option.
        return Candidate(
            Skill("IMAGINE", "THINK", "IdleLandmark", f"idle:{goal.sequence}", profile="THINK"),
            goal.goal_id, goal.strength,
        )

    def finish_imagine(self, candidate):
        goal = self.goals.get(IMAGINE_GOAL)
        if goal is not None and candidate.skill.target == f"idle:{goal.sequence}":
            self.goals.pop(IMAGINE_GOAL)

    def observe_dream_opening(self):
        p = self.perception
        resting = p.get("Resting")
        # Unknown blocks dispatch, but is not evidence that the same rest ended.
        if not self.dream_enabled or not p.body_available or resting.state.value == 0:
            self.rest_opening = None
        elif self.rest_opening is None and resting.state.value == 1:
            self.rest_opening = resting.frame.sequence

    def completed_home_placement(self, skill, result):
        p = self.perception
        frame = p.body_frame
        evidence = result.evidence or {}
        if (self.exploration is None or frame is None or skill.operation != "PLACE"
                or not result.terminal_observed
                or (result.outcome, result.reason) != ("SUCCESS", "OBSERVED_PLACEMENT")
                or evidence.get("after") != frame.sequence
                or (frame.self_id, frame.session_id) != (result.ref.self_id, result.ref.session_id)
                or not frame.native_probe or not frame.native_probe.startswith(result.ref.request_id + ":after:")):
            return
        self.exploration.home_maintenance.completed(
            frame, p.body_epoch, frame.current_home,
            frame.current_home.scope if frame.current_home else self.exploration._work_scope(frame), skill.target,
        )

    def matches_historical_bed(self, target):
        p = self.perception
        frame = p.body_frame
        scope = attributed_scope(p, self.motive_scope())
        read = getattr(self.memory, "historical_beds", None)
        safe = p.get("SleepSafe")
        if (scope is None or not callable(read) or target != sleep_target(p)
                or frame is None or safe.frame is not frame or safe.state.value != 1):
            return False
        key = scope.key
        if self._historical_bed_cache is None or self._historical_bed_cache[0] != key:
            # Previous-session experiences are stable for this Runtime. Read
            # once for each current owner/level scope, not once per frame.
            self._historical_bed_cache = (key, tuple(item.cell for item in read(scope)))
        cell = tuple(p.get("Bed"+axis).state.value for axis in "XYZ")
        return cell in self._historical_bed_cache[1]

    def begin_sleep_review(self, ref, bed):
        goal = self.goals.get(SLEEP_GOAL)
        p = self.perception
        health = p.get("BodyHealth").state.value
        if self.dream_enabled and goal is not None and health is not None and self.sleep_review is None:
            self.sleep_review = SleepDreamScope(ref, p.body_epoch, bed, goal, health)

    def finish_sleep_review(self, ref, *, observed_wake):
        scope = self.sleep_review
        if scope is not None and scope.ref == ref:
            self.sleep_review = None
            if not (scope.awoke and observed_wake):
                scope.invalid = True
            return True
        return False

    def current_sleep_review(self):
        scope, p = self.sleep_review, self.perception
        if (
            scope is not None and scope.can_start and "SLEEP" in self.operations
            and p.body_available and scope.body_epoch == p.body_epoch
        ):
            return scope
        return None

    def _rest_goals(self):
        # Same bodily action, distinct motives. The stronger valid one is
        # presented, but a weaker motive must survive another's repeat screen.
        return sorted(
            (self.goals[key] for key in (RECOVERY_GOAL, REST_GOAL) if key in self.goals),
            key=lambda goal: -goal.strength,
        )

    def _rest_goal(self):
        return next(iter(self._rest_goals()), None)

    def dream(self):
        if (scope := self.current_sleep_review()) is not None:
            skill = Skill("DREAM", "THINK", "Sleeping", f"sleep:{scope.opening_sequence}", profile="THINK")
            return Candidate(skill, scope.goal.goal_id, scope.goal.strength)
        p = self.perception
        goal = self._rest_goal()
        if (
            self.rest_opening is not None and "REST" in self.operations and goal is not None
            and p.body_available and p.get("BodyHealth").state.value is not None
            and p.get("Resting").state.value == 1 and p.get("Sleeping").state.value != 1
            and calm_stationary(p, self.danger_override())
        ):
            skill = Skill("DREAM", "THINK", "Resting", f"rest:{self.rest_opening}", profile="THINK")
            return Candidate(skill, goal.goal_id, goal.strength)
        return None

    def immediate_threat(self):
        override = self.danger_override()
        return (override == 1 if override is not _LEGACY_THREAT
                else self.perception.get("Threat").state.value == 1)

    def witnessed_danger(self):
        override = self.danger_override()
        if override is not _LEGACY_THREAT:
            return override == 1
        return self.perception.get("Threat").state.value == 1 or (
            self.exploration is not None and self.exploration.observed_threat
        )

    def retreat_candidate(self):
        return next(iter(self.retreat_candidates()), None)

    def retreat_scope(self):
        rows = self.exploration.danger_subjects if self.exploration is not None else ()
        p = self.perception
        frame = p.body_frame
        if frame is None or not p.body_available or not rows:
            return None
        # A nearby subject's current level is itself positive scope evidence.
        # An optional LOOK/terrain view disappearing is not a new World.
        scopes = self._frame_scopes(frame)
        if frame.subject_scope is not None:
            scopes.add(frame.subject_scope)
        nearest = min(rows, key=lambda row: (row.distance, row.entity_id))
        if len(scopes) > 1:
            return None
        # Missing birth does not erase the observed ID/kind. It is a
        # provisional anchor for this exact grant only, not an incarnation
        # that can authorize a renewed physical token.
        scope = p.self_id, p.session_id, p.body_epoch, next(iter(scopes), None)
        return scope, (nearest.entity_id, nearest.born_seq, nearest.kind)

    def _retreat_gain(self, vector):
        rows = self.exploration.danger_subjects if self.exploration is not None else ()
        if vector is None or not rows:
            return None
        # A tangent can improve distance from the nearest actual danger.
        # A more distant observed enemy is not a veto on every escape lane.
        nearest = min(rows, key=lambda row: (row.distance, row.entity_id))
        x, _, z = nearest.relative_position
        return retreat_gain((x, z), vector)

    def retreat_still_current(self, candidate):
        # The Body owns the exact current physical grant and before/START
        # checks; its reserved probe may withhold ordinary menu offers. This
        # callback checks only the original Self intention, not new admission.
        p = self.perception
        if (candidate.retreat_vector is None or not self.threat_active() or not p.body_available
                or p.get("AtShelter").state.value == 1):
            return False
        if candidate.retreat_scope is not None:
            (self_id, session, epoch, world), subject = candidate.retreat_scope
            rows = self.exploration.danger_subjects
            closest = min(rows, key=lambda row: (row.distance, row.entity_id), default=None)
            original = next((row for row in rows
                             if (row.entity_id, row.born_seq, row.kind) == subject), None)
            if ((self_id, session, epoch) != (p.self_id, p.session_id, p.body_epoch)
                    or closest is None or original is None
                    or subject[1] is None and closest != original
                    or subject[1] is not None and closest.born_seq is None):
                # An unconfirmed birth anchors only the current observed
                # ID/kind; don't carry it across a replacement danger.
                return False
            # The selected subject is still the same observed danger. A
            # newly nearer danger need not cancel a lane which is still
            # non-inward relative to both; a conflicting one does.
            x, _, z = original.relative_position
            if retreat_gain((x, z), candidate.retreat_vector) is None:
                return False
            scopes = self._frame_scopes(p.body_frame) if p.body_frame is not None else set()
            if p.body_frame is not None and p.body_frame.subject_scope is not None:
                scopes.add(p.body_frame.subject_scope)
            # Absence of an optional scope-bearing object isn't a change;
            # the physical owner still validates exact route/world at START.
            if scopes and scopes != {world}:
                return False
        return self._retreat_gain(candidate.retreat_vector) is not None

    def retreat_candidates(self, *, selected=None):
        p = self.perception
        frame = p.body_frame
        goal = self.goals.get(THREAT_GOAL)
        if (goal is None or "MOVE" not in self.operations or frame is None
                or p.get("AtShelter").state.value == 1):
            return
        walk = frame.walk
        target = adjacent_target(p)
        if self.danger_override() is _LEGACY_THREAT:
            if (walk is not None and target is not None and walk.retreat_clearance and p.get("Threat").frame is frame
                    and p.get("Threat").state.value == 1):
                yield Candidate(Skill("MOVE", "MOVE", "StepOpen", target), THREAT_GOAL,
                                goal.strength, action_motive=RETREAT_MOTIVE)
            return
        scope = self.retreat_scope()
        if not self.witnessed_danger() or scope is None:
            return
        def escape_profile(choice):
            # Only the scoped observed incarnation may own a continuing
            # escape. A legacy/reflex step and a deliberate drop stay DIRECT.
            chosen_scope = choice.retreat_scope
            if (chosen_scope is not None and chosen_scope[1][1] is not None
                    and chosen_scope[0][3] is not None and frame.subject_scope == chosen_scope[0][3]
                    and choice.descent is None and p.get("BodyInWater").state.value != 1):
                return replace(choice, skill=replace(choice.skill, profile="AUTOMATIC"))
            return choice

        source = walk_grant(p)
        routed = set()
        choices = []
        if source is not None and self.frontier_supported and walk is not None and walk.frontiers:
            attempts = self.area.move_attempts(frame) if self.frontier and self.area is not None else None
            for view in frontier_views(walk):
                gain = self._retreat_gain(view.direction_xz)
                if gain is None:
                    continue
                heading = tuple(round(v * 1000) for v in view.direction_xz)
                attempt = next((row for row in attempts or () if row.heading == heading), None)
                if attempts is not None and (attempt is None or self.area.repeated_search(
                        attempt, goal.goal_id, frame)):
                    continue
                routed.add(heading)
                choices.append((gain, Candidate(
                    Skill("MOVE", "MOVE", "StepOpen", frontier_target(source, view.control)),
                    THREAT_GOAL, goal.strength, frontier=attempt,
                    action_motive=RETREAT_MOTIVE, retreat_heading=heading, retreat_scope=scope,
                    retreat_vector=view.direction_xz)))
        gain = self._retreat_gain(walk.direction_xz) if walk is not None else None
        if target is not None and walk is not None and walk.retreat_clearance and gain is not None:
            heading = tuple(round(v * 1000) for v in walk.direction_xz)
            if heading not in routed:
                choices.append((gain, Candidate(Skill("MOVE", "MOVE", "StepOpen", target), THREAT_GOAL,
                                goal.strength, action_motive=RETREAT_MOTIVE, retreat_heading=heading,
                                retreat_scope=scope, retreat_vector=walk.direction_xz)))
        origin = tuple(p.get("Position" + axis).state.value for axis in "XZ")
        if all(type(v) is int for v in origin):
            for place in fixed_places(p):
                if place.kind != "descent":
                    continue
                vector = (place.x - origin[0], place.z - origin[1])
                length = (vector[0]**2 + vector[1]**2)**.5
                if not length:
                    continue
                direction = tuple(v / length for v in vector)
                gain = self._retreat_gain(direction)
                if gain is not None:
                    heading = tuple(round(v*1000) for v in direction)
                    choices.append((gain, Candidate(
                        Skill("MOVE", "MOVE", "StepOpen", place.target), THREAT_GOAL, goal.strength,
                        action_motive=RETREAT_MOTIVE, retreat_heading=heading, retreat_scope=scope,
                        retreat_vector=direction, observed_target_kind=place.kind,
                        descent=place, descent_scope=(self.motive_scope() or (p.self_id, p.session_id, p.body_epoch, None)))))
        # Offer strictly outward openings first; a tangent is a real
        # alternative when every outward route is physically unavailable.
        outward = any(gain > 1e-8 for gain, candidate in choices if candidate.descent is None)
        for gain, choice in sorted(choices, key=lambda row: (row[1].descent is not None, -row[0])):
            if selected is not None and selected.retreat_scope is not None and scope is not None:
                # Rebind the same observed danger, not the new nearest ID.
                # Current geometry is judged against it AND the current
                # nearest danger. Fresh admission requires actual scope.
                if scope[0] != selected.retreat_scope[0]:
                    continue
                choice = replace(choice, retreat_scope=selected.retreat_scope)
                if not self.retreat_still_current(choice):
                    continue
            if (choice.descent is not None or not outward or gain > 1e-8
                    or selected is not None and selected.same_retreat_direction(choice)):
                # Ranking a newly available outward lane cannot revoke the
                # already chosen tangential intent. Its current Body grant
                # and non-inward geometry must nevertheless both be positive.
                yield escape_profile(choice)

        # A read-only probe may discover a physically qualified escape even
        # when no walking grant exists. Geometry expresses the chosen desire,
        # never safety or route authority. Proven candidates precede these.
        # A physical dispatch recheck cannot treat these offers as grants.
        # Ordinary escape admission can separately retain a selected
        # direction via a currently offered read-only intent.
        if selected is not None:
            return
        for intent in self._move_intent_offers(goal, motive=RETREAT_MOTIVE):
            vector = intent.move_intent.direction_xz
            gain = self._retreat_gain(vector)
            if gain is None:
                continue
            original_scope = selected.retreat_scope if selected is not None else scope
            choice = replace(intent, score=intent.score if choices else goal.strength,
                             retreat_heading=tuple(round(v*1000) for v in vector),
                             retreat_scope=original_scope, retreat_vector=vector)
            if self.retreat_still_current(choice):
                yield escape_profile(choice)

    def defensive_attacks(self):
        p = self.perception
        frame = p.body_frame
        if "ATTACK" not in self.operations or frame is None or not p.operation_ready("ATTACK"):
            return ()
        if self.danger_override() is _LEGACY_THREAT:
            target = hostile_target(p)
            return () if target is None else (attack_skill(target),)
        rows = self.exploration.danger_subjects
        offers = set(frame.attack_offers)
        matched = sorted(rows, key=lambda row: (row.distance, row.entity_id))
        result = []
        legacy = hostile_target(p)
        for row in matched:
            ref = subject_ref(row)
            if ref is not None and (row.kind, ref) in offers:
                result.append(attack_skill(ref, mob=True))
            elif (ref is None and legacy is not None and legacy.split(":")[0] == str(row.entity_id)
                  and (row.kind, legacy) in offers):
                # Older adapters supplied the exact co-observed legacy
                # target epoch even when the optional row birth was absent.
                # Do not manufacture a generic attack from a bare entity ID.
                result.append(attack_skill(legacy))
        return tuple(result)

    def action_motive(self, goal):
        """Explain a currently executable action under its existing Goal slot."""
        p = self.perception
        frame = p.body_frame
        if frame is None:
            return goal
        if goal.goal_id == THREAT_GOAL and self.retreat_candidate() is not None:
            return replace(goal, action_motive=RETREAT_MOTIVE,
                           description="目の前の脅威から、安全に通れる短い一歩で距離を取りたい")
        clear = (self.danger_clear() if getattr(frame, "nearby_subjects", None) is not None
                 else State("Threat", 0) in frame.percepts)
        if not clear or self.witnessed_danger():
            return goal
        stock = {s.subject: s.value for s in frame.percepts if s.type == "Inventory"}
        if (
            goal.goal_id == GATHER_GOAL and "CRAFT" in self.operations
            and any(stock.get(rule["material"]) == stock.get(recipe_product(target)) == 0
                    and (not (sources := getattr(frame, "gather_kinds", None))
                         or rule["material"] in {observed_resource(kind) for _, kind in sources})
                    for target, rule in RECIPES.items())
            and any(op in self.operations and gather_target(p, op) is not None for op in GATHER_OPERATIONS)
        ):
            return replace(goal, action_motive=PREPARE_WORK_MOTIVE,
                           description="作りたい品の不足している材料を、観測できた対象から確保したい")
        if (
            goal.goal_id == AGRO_GOALS["HARVEST"][0] and "HARVEST" in self.operations
            and meter_pressure("BodyHunger", next((s.value for s in frame.percepts
                                                   if s.type == "BodyHunger" and s.subject == "self"), None)) == 0
            and meter_pressure("BodyHealth", next((s.value for s in frame.percepts
                                                   if s.type == "BodyHealth" and s.subject == "self"), None)) == 0
            and self._food_stock()[1] and all(q == 0 for q in self._food_stock()[1])
            and agro_target(p, "HARVEST") is not None
        ):
            return replace(goal, action_motive=PREPARE_FOOD_MOTIVE,
                           description="今は空腹でないが、後の食料作りに備えて成熟した作物を収穫したい")
        return goal

    def _survival_can_compete(self, goal):
        p = self.perception
        key = goal.goal_id
        if key == BREATHING_GOAL:
            return self._breathing_candidate(goal) is not None
        if key == THREAT_GOAL:
            return self.retreat_candidate() is not None
        if key == COMBAT_GOAL:
            return bool(self.defensive_attacks())
        if key == SLEEP_GOAL:
            return "SLEEP" in self.operations and (
                self.current_sleep_review() is not None or sleep_target(p) is not None
            )
        if key in (REST_GOAL, RECOVERY_GOAL):
            # REST can serve either need; screen them independently before
            # the duplicate action spends one actual selection slot.
            if key == REST_GOAL:
                return (
                    "REST" in self.operations and p.operation_ready("REST")
                    and p.get("BodyHealth").state.value is not None
                    and p.get("Sleeping").state.value != 1
                    and (rest_site_ready(p, self.danger_override()) or self.dream() is not None)
                )
        return True

    def approach_candidate(self):
        goal = self.goals.get(APPROACH_GOAL)
        if (goal is None or goal.approach is None or self.exploration is None
                or self.threat_active()):
            return None
        return next(iter(self.approach_candidates()), None)

    def approach_candidates(self):
        goal = self.goals.get(APPROACH_GOAL)
        if goal is None or goal.approach is None or self.exploration is None or self.threat_active():
            return
        for opening in self.exploration.usable_approaches(self.perception, self.operations):
            yield Candidate(
                Skill("MOVE", "MOVE", "StepOpen", opening.place.target),
                goal.goal_id, goal.strength, approach=opening,
                observed_target_kind=opening.place.kind if opening.place.tracked_identity else None,
            )

    def completed_approach(self, candidate, result):
        opening, evidence = candidate.approach, result.evidence or {}
        if (
            opening is not None and self.exploration is not None
            and (result.outcome, result.reason) == ("SUCCESS", "DESTINATION_ARRIVED")
            and evidence.get("destination") == opening.place.cell
        ):
            # Action supplies this only after same-run Native settlement and observed arrival.
            self.exploration.finish_approach(opening, self.perception, self.operations)

    def completed_frontier(self, candidate, result, *, strategy=None, assessment=None):
        attempt, p = candidate.frontier or candidate.local_step, self.perception
        if attempt is None or self.area is None or not p.body_available:
            return
        evidence = result.evidence or {}
        after = evidence.get("after")
        if (
            (evidence.get("destination") != attempt.local_destination if candidate.local_step is not None
             else evidence.get("frontier") != candidate.skill.target) or type(after) is not int
            or result.issued_sequence is None or not result.issued_sequence < after <= p.body_sequence
        ):
            return  # No settled matching physical attempt, including HOLD and stale offers.
        if (result.outcome, result.reason) in {
            ("SUCCESS", "DESTINATION_ARRIVED"), ("FAILED", "DESTINATION_BLOCKED"),
            ("FAILED", "DESTINATION_NO_PROGRESS"), ("UNKNOWN", "DESTINATION_UNCONFIRMED"),
            ("UNKNOWN", "DESTINATION_LIMIT"),
        }:
            # Only the matching settled observation may attest the landing.
            terminal = self.frontier_terminal(result)
            if candidate.local_step is not None and terminal is None:
                return
            reason = evidence.get("move_stop_reason", result.reason)
            # Use the same classification as failure review and Continuity.
            # A bounded search, unsupported motion mode or missing footing
            # has not proven a globally impassable route.
            motion = move_evaluation(result)
            blocked = motion["route_blocked"]
            uncertain = not blocked and not motion["arrival"]
            goal_ids = (candidate.goal_id, *candidate.motive_refs)
            self.area.finish_move(
                attempt, terminal, blocked=blocked, uncertain=uncertain, reason=reason,
                goal_ids=goal_ids,
                purpose_bases=tuple((p.goal_id, p) for p in strategy.purposes)
                if strategy is not None else (),
            )
            # Preference learning is separate from the stop/route qualification.
            # Missing terrain/stance, interruptions and unissued work have no
            # measured search value. Reward partial motion only for actual
            # coverage or purpose improvement, not merely displacement.
            if (candidate.frontier is not None and terminal is not None
                    and strategy is not None and strategy.scope == self.motive_scope()
                    and result.terminal_observed and evidence.get("native_session")
                    and motion["physical_assessment"] in {"TERMINAL_SUCCESS", "ROUTE_UNCONFIRMED",
                        "CONTROL_STALLED", "LOCAL_CLEARANCE", "FOOTING_OR_FALL_RISK", "BOUNDED"}
                    and candidate.action_motive != RETREAT_MOTIVE
                    and not self.threat_active() and not self.witnessed_danger()):
                if assessment is None:
                    assessment = self.purpose_assessment(strategy, result, candidate=candidate)
                bases = {purpose.goal_id: purpose for purpose in strategy.purposes}
                measurements = {m.purpose.goal_id: m for m in assessment.measurements}
                progress = {row["goal_id"] for row in assessment.progress
                            if row["stage"] in {"RESOURCE_RECOGNIZED", "ACQUIRED", "GOAL_MET"}}
                for goal_id in dict.fromkeys(goal_ids):
                    measurement = measurements.get(goal_id)
                    useful = (False if goal_id == AREA_GOAL else None if measurement is None
                              or measurement.after_count is None else
                              goal_id in progress or measurement.collection is not None
                              or measurement.after_count > measurement.purpose.before_count)
                    outcome = self.area.observe_search_outcome(attempt, terminal, goal_id,
                        basis=bases.get(goal_id), coverage_gain=assessment.coverage_revision_gain,
                        purpose_progress=useful, arrived=motion["arrival"])
                    if outcome is not None:
                        trace.emit("exploration.search_value", sequence=terminal.sequence, goal_id=goal_id,
                            departure=outcome.departure.cell, landing=outcome.landing.cell,
                            heading=attempt.heading, coverage_gain=outcome.coverage_gain,
                            purpose_progress=outcome.purpose_progress, prefix_progress=outcome.prefix_progress,
                            weight=outcome.weight)
            if blocked or uncertain:
                trace.emit("exploration.frontier_stop", sequence=p.sequence, reason=reason,
                           blocked=blocked, uncertain=uncertain, goal_ids=goal_ids,
                           terminal_observed=terminal is not None)

    def selection_goals(self):
        # A passive/expired interest stays readable, but only a current fresh opening competes.
        verification = self.inspection_candidate(rank_step=False)
        approach = self.approach_candidate() if verification is None else None
        sleep = self.current_sleep_review()
        danger = self.witnessed_danger()
        # Wishing to fall asleep can disappear from Schema once achieved. Only
        # this positively slept-on Root lends its original motive to DREAM.
        goals = self.goals if sleep is None else {**self.goals, SLEEP_GOAL: sleep.goal}
        # The two motivations refer to the same physical step. Keep one option.
        return tuple(
            replace(goal, strength=verification.score) if goal.goal_id == VERIFY_GOAL
            else self.action_motive(goal)
            for goal in goals.values()
            if not goal.advisory and self._survival_can_compete(goal)
            and (goal.goal_id != VERIFY_GOAL or verification is not None)
            and (goal.goal_id != EXPERIMENT_GOAL or self.action_experiment_candidate() is not None)
            and (goal.goal_id != CONSTRUCTION_GOAL or self.construction_candidate() is not None)
            and (goal.goal_id != APPROACH_GOAL or approach is not None)
            and (goal.goal_id != HOME_GOAL or self.home_candidates())
            and (goal.goal_id != STEP_GOAL or verification is None and approach is None and not danger)
            and (goal.goal_id != IMAGINE_GOAL or self.imagine() is not None)
            and (goal.goal_id not in INTRINSIC_QUESTION_GOALS
                 or self.curiosity_question(goal.goal_id) is not None)
        )

    def _base_basis(self):
        questions = tuple(
            option for option in (
                self.question(), *(self.curiosity_question(key) for key in INTRINSIC_QUESTION_GOALS)
            ) if option is not None
        )
        question = min(filter(self.question_presentable, questions),
                       key=lambda c: (-c.score, c.goal_id), default=None)
        # Only the strongest presentable opening spends an ordinary Goal slot.
        # Non-representatives remain in the Goal store; no opening is consumed here.
        waiting = {
            c.goal_id for c in questions if c is not question
            # A competing QUESTION only takes away this particular way to
            # think. It doesn't remove physical search for the same food need.
            and not (c.goal_id in FOOD_NEED_GOALS and (self.frontier
                     or self.passage_candidates({c.goal_id})))
            and c.goal_id != FOOD_RESERVE_GOAL
        }
        return tuple(
            g for g in self.selection_goals() if g.goal_id not in waiting
        ), question

    def _area_aliases(self):
        frame = self.perception.body_frame
        if frame is not None and frame.walk is not None:
            return frozenset((LOOK_GOAL, STEP_GOAL))
        return frozenset((LOOK_GOAL,))  # Legacy and dedicated route MOVE stay separate.

    def _idle_quiet(self):
        p = self.perception
        frame = p.body_frame
        return (
            frame is not None and p.body_available and self.danger_clear()
            and not self.threat_active() and not self.witnessed_danger() and not self.idle_busy()
            and p.get("Stationary").state.value == 1 and (p.get("BodyHealth").state.value or 0) > 0
            and p.get("HandReady").state.value == p.get("NearbyReady").state.value == 1
            and not p.get("Resting").state.value and not p.get("Sleeping").state.value
        )

    def idle_key(self, operation, target, goal):
        # The Native target token changes after probing. Look bearing / short
        # body axis (or a fixed observed cell) do not revive on a seq-only update.
        frame = self.perception.body_frame
        if operation == "LOOK":
            return ("look", int(target.rsplit(":", 1)[-1]) // 3)
        if operation == "MOVE" and target.startswith("step:"):
            walk = frame.walk if frame is not None else None
            return ("step", walk.control if walk is not None else "forward")
        if operation == "MOVE" and target.startswith("place:"):
            return ("place", *target.split(":")[2:])
        return (goal, operation, target)

    def idle_deferrable(self, candidate):
        return (
            candidate.goal_id not in (SURVIVAL_GOALS | {HUNGER_GOAL, RECOVERY_GOAL})
            and not candidate.resuming
        )

    def idle_deferred(self, candidate):
        skill, idle = candidate.skill, self.idle_view
        return (
            idle is not None and self.idle_deferrable(candidate)
            and self.idle_key(skill.operation, skill.target, candidate.goal_id) in idle.deferred
        )

    def _area_offers(self, goals, question):
        p, area = self.perception, self.area
        frame = p.body_frame
        if (
            area is None or frame is None or not p.body_available or not calm_stationary(p, self.danger_override())
            or not self.danger_clear()
            or p.get("Resting").state.value == 1 or p.get("Sleeping").state.value == 1
            or p.get("NearbyReady").state.value != 1
        ):
            return "BODY_UNREADY", ()
        keys = {g.goal_id for g in goals}
        fresh = []
        if LOOK_GOAL in keys:
            fresh.extend((LOOK_GOAL, gaze) for gaze in self.look_options() if area.fresh_look(frame, gaze))
        if (STEP_GOAL in keys and frame.walk is not None and area.fresh_move(frame)
                and (target := move_target(p)) is not None):
            fresh.append((STEP_GOAL, target))
        if not fresh:
            return "NO_NEW_CONFIRMED_OFFER", ()
        if HUNGER_GOAL in self.goals:
            need = self.exploration.target_need(FOOD_NEED) if self.exploration is not None else None
            status = self._food_match()[1]
            if (
                status is TargetMatch.MISSING and need is not None and need.strength
                and need.body_epoch == p.body_epoch and p.body_since <= need.opening_sequence
            ):
                return "FOOD_TARGET_MISSING", tuple(fresh)
            return f"FOOD_{status.value}", ()
        # Do not mistake an unavailable body/inventory or blocked work for genuine spare attention.
        if p.get("BodyHunger").state.value is None or p.get("HandReady").state.value != 1:
            return "WORK_READINESS_UNKNOWN", ()
        verification = self.inspection_candidate() if VERIFY_GOAL in keys else None
        ordinary_keys = keys - self._area_aliases() - {AREA_GOAL, APPROACH_GOAL}
        ordinary = tuple(g for g in goals if g.goal_id in ordinary_keys)
        bound = tuple(self._bound_candidates(ordinary_keys, question, verification))
        if EXPERIMENT_GOAL in ordinary_keys and (experiment := self.action_experiment_candidate()) is not None:
            bound += (experiment,)
        if self.threat_active() or self.ordinary_work((ordinary, question), bound):
            return "CURRENT_WORK", ()
        idle = self.idle_view
        if idle is None:
            return "IDLE", tuple(fresh)
        if not idle.mature or idle.spent or not self._idle_quiet():
            return "WAITING_FOR_NEW_VIEW", ()
        new = tuple(
            (g, target) for g, target in fresh
            if self.idle_key("LOOK" if g == LOOK_GOAL else "MOVE", target, g) not in idle.deferred
        )
        return (IDLE_VIEW, new) if new else ("NO_NEW_UNDEFERRED_VIEW", ())

    def _frontier_offers(self, allowed=None):
        p, area = self.perception, self.area
        frame = p.body_frame
        allowed = self.goals if allowed is None else allowed
        ordinary = self.goals.get(AREA_GOAL) if AREA_GOAL in allowed else None
        food = next((goal for target in FOOD_NEEDS if target.goal_id in allowed
                     and (goal := self._confirmed_food_need(target)[0]) is not None), None)
        motive = PREPARE_FOOD_MOTIVE if food is not None and food.goal_id == FOOD_RESERVE_GOAL else SEARCH_FOOD_MOTIVE
        # A surface-water route is already a current independently qualified
        # Body MOVE grant. Buoyancy alone is not loss of the ordinary choice.
        floating_route = (surface_water(frame) and frame.walk is not None
                          and frame.walk.route_only and bool(frame.walk.frontiers)
                          and walk_grant(p) is not None)
        if (
            (ordinary is None and food is None) or frame is None or not p.body_available
            or (p.get("Stationary").state.value == 0 and not floating_route)
            or p.get("Resting").state.value == 1 or p.get("Sleeping").state.value == 1
        ):
            return ()
        options = []
        for gaze in self.look_options() if "LOOK" in self.operations and LOOK_GOAL in self.goals else ():
            fresh = area.fresh_look(frame, gaze)
            # Keep each motive independently qualified through Context.
            # Identical physical bindings merge only after exclusions.
            for goal in (food if fresh else None, ordinary):
                if goal is None:
                    continue
                options.append(Candidate(Skill("LOOK", "LOOK", "Gaze", gaze), goal.goal_id,
                                         goal.strength if fresh else WALK_STRENGTH,
                                         action_motive=motive if goal is food else None,
                                         look_direction=self.look_direction(gaze)))
        source = walk_grant(p) if "MOVE" in self.operations else None
        # The Body's independently admitted directions are alternatives,
        # not aliases for an automatic route or an observed animal.
        bases = {g.goal_id: next(iter(self._purpose_basis((g.goal_id,))), None)
                 for g in (food, ordinary) if g is not None}
        ordinary_fresh = False
        known_prefixes = []
        for attempt in area.move_attempts(frame) if source is not None else ():
            gain = area.expected_gain(attempt)
            visited = area.visited(attempt)
            fresh = bool(gain) and not visited
            # A continuing food need may use an already-observed path.
            # Familiarity affects ranking, never physical executability.
            for goal in (food, ordinary):
                if goal is None or area.repeated_search(attempt, goal.goal_id, frame,
                                                        basis=bases[goal.goal_id]):
                    continue
                target = frontier_target(source, attempt.control if frame.walk.frontiers else None)
                candidate = Candidate(Skill("MOVE", "MOVE", "StepOpen", target), goal.goal_id,
                                      goal.strength if fresh else min(goal.strength, WALK_STRENGTH),
                                      frontier=attempt, frontier_revisit=not fresh,
                                      action_motive=motive if goal is food else None)
                # Previous settled attempts with no useful new observation
                # are still legal but compete at their learned lower value.
                candidate = self._frontier_search_preference(candidate, basis=bases[goal.goal_id])
                if goal is ordinary:
                    ordinary_fresh |= fresh and not candidate.frontier_reviewed
                    if not gain and not visited and not candidate.frontier_reviewed:
                        distance = area.boundary_distance(attempt)
                        if distance is not None and distance > FRONTIER_DISTANCE:
                            known_prefixes.append((distance, len(options)))
                options.append(candidate)
        # A known segment can be useful progress toward a farther unexplored
        # footprint. Prefer the shortest projected continuation among current
        # untried ordinary grants, but keep every other eligible direction.
        # This is a ranking estimate, never evidence of a route or new cells.
        if not ordinary_fresh and known_prefixes:
            nearest = min(distance for distance, _ in known_prefixes)
            for distance, index in known_prefixes:
                if distance == nearest:
                    options[index] = replace(options[index], score=ordinary.strength)
        # Keep the distinct existing fixed-point move for actually observed
        # objects. This proposal does not impersonate a frontier or an entity.
        if "MOVE" in self.operations:
            for place in fixed_places(p):
                if place.kind == "step":
                    continue
                for goal in (food if place.kind == "descent" else None, ordinary):
                    if goal is not None and (place.kind == "descent" or fixed_place_interest(p, place)
                                             or place.kind != "home" and area.fresh_fixed(frame, place.cell)):
                        options.append(Candidate(Skill("MOVE", "MOVE", "StepOpen", place.target),
                                                 goal.goal_id, min(goal.strength, WALK_STRENGTH),
                                                 observed_target_kind=place.kind,
                                                 action_motive=motive if goal is food else None,
                                                 descent=place if place.kind == "descent" else None,
                                                 descent_scope=(self.motive_scope() or (p.self_id, p.session_id, p.body_epoch, None)) if place.kind == "descent" else None))
        for goal in (food, ordinary):
            if goal is not None:
                options.extend(self._local_step_candidates(goal, frame, motive=motive if goal is food else None))
                options.extend(self._move_intent_offers(goal, motive=motive if goal is food else None))
        return tuple(options)

    def home_candidates(self):
        """Use a current direct grant or a qualified direction moving nearer."""
        p = self.perception
        frame = p.body_frame
        goal = self.goals.get(HOME_GOAL)
        if (goal is None or frame is None or "MOVE" not in self.operations
                or not p.body_available
                or p.get("Resting").state.value == 1 or p.get("Sleeping").state.value == 1):
            return ()
        home = home_destination(p)
        if home is not None:
            return (Candidate(Skill("MOVE", "MOVE", "StepOpen", home.target),
                              HOME_GOAL, goal.strength),)
        anchor = self.exploration.return_anchor(p) if self.exploration is not None else None
        source = walk_grant(p)
        if (anchor is None or self.area is None or source is None
                or p.get("Stationary").state.value != 1):
            return ()
        options = []
        for attempt in self.area.move_attempts(frame):
            x, _, z = attempt.cell
            dx, dz = (v / 1000 for v in attempt.heading)
            before = (anchor[0] - x) ** 2 + (anchor[2] - z) ** 2
            after = (anchor[0] - x - dx * FRONTIER_DISTANCE) ** 2 + (
                anchor[2] - z - dz * FRONTIER_DISTANCE) ** 2
            # Direction/candidate already admitted by the WorldBody. A
            # projected segment that reduces distance does not prove a route
            # to the home, a successful arrival, or current safety there.
            if after >= before or self.area.repeated_search(attempt, HOME_GOAL, frame):
                continue
            target = frontier_target(source, attempt.control if frame.walk.frontiers else None)
            options.append((after, Candidate(
                Skill("MOVE", "MOVE", "StepOpen", target), HOME_GOAL, goal.strength,
                frontier=attempt, frontier_revisit=(not self.area.expected_gain(attempt)
                                                    or self.area.visited(attempt)),
            )))
        return tuple(candidate for _, candidate in sorted(options, key=lambda pair: pair[0]))

    def refresh_area(self):
        if self.area is None or self.perception.body_frame is None:
            return False
        p = self.perception
        self.area.observe(p.body_frame, p.body_epoch, track_location=self.frontier)
        if self.frontier:
            if self.exploration is not None:
                self.exploration.observe_unexamined_area(
                    p.body_epoch, p.sequence, p.body_available and self.area.has_unexamined_area(),
                )
            offers = (*self._frontier_offers(), *self.passage_candidates(self.goals),
                      *(c for c in self.home_candidates() if c.frontier is not None))
            intents = frozenset((c.goal_id, c.skill.operation, c.frontier if c.frontier else
                             c.skill.target.split(":", 2)[2] if c.skill.target.startswith("place:")
                             else c.skill.target) for c in offers)
            reason = "FRONTIER_AVAILABLE" if offers else (
                "NO_CURRENT_ACTION" if AREA_GOAL in self.goals else "NO_UNEXAMINED_AREA"
            )
            self.area_status = reason, tuple((c.goal_id, c.skill.target) for c in offers)
            changed = intents != self._area_targets
            if changed:
                trace.emit("exploration.area", sequence=p.sequence, reason=reason,
                           offers=len(offers), goal=AREA_GOAL in self.goals)
            self._area_targets = intents
            return changed and bool(offers)
        if self.idle_view is not None:
            self.idle_view.note(p.body_frame, p.body_epoch, quiet=self._idle_quiet())
        reason, fresh = self._area_offers(*self._base_basis())
        self.area_status = (reason, fresh)
        updated = fresh != self._area_targets
        self._area_targets = fresh
        # Refresh on a real newly available binding; not on identical pose/facts, timers or DEFER.
        return updated and bool(fresh)

    def decision_basis(self):
        goals, question = self._base_basis()
        if self.area is None:
            return goals, question
        if self.frontier:
            # A motive without a bound hand stays in Schema, not the L1 Top-K.
            roles = {STEP_GOAL, LOOK_GOAL}
            if not any(c.goal_id == AREA_GOAL for c in (
                    *self._frontier_offers(), *self.passage_candidates({AREA_GOAL}))):
                roles.add(AREA_GOAL)
            return tuple(g for g in goals if g.goal_id not in roles), question
        reason, fresh = self._area_offers(goals, question)
        kept = tuple(g for g in goals if g.goal_id not in self._area_aliases())
        if fresh:
            text = (
                "しばらく進展がないので、まだ調べていない範囲を少し確かめたい"
                if reason == IDLE_VIEW else "まだ調べていない範囲を確かめたい"
            )
            kept += (Goal(
                AREA_GOAL, AREA_STRENGTH, text, self.perception.sequence,
                action_motive=IDLE_VIEW if reason == IDLE_VIEW else None,
            ),)
        return kept, question

    def ranked_goals(self, goals, *, candidates=()):
        # An already recognized low-value tactic must not use a whole Goal's
        # original strength to crowd out ordinary alternative motives. Only
        # when every eligible binding of that Goal is discounted do we rank
        # it by its strongest remaining candidate, never remove the Goal.
        discounted, normal = {}, set()
        for candidate in candidates:
            if candidate.effect_reversal or candidate.frontier_reviewed:
                discounted[candidate.goal_id] = max(discounted.get(candidate.goal_id, 0.), candidate.score)
            else:
                normal.add(candidate.goal_id)
        verification = self.inspection_candidate() if VERIFY_GOAL in self.goals else None
        ordinary = self.goals.get(STEP_GOAL)

        def priority(goal):
            if goal.goal_id != VERIFY_GOAL or verification is None:
                strength = discounted.get(goal.goal_id, goal.strength) if goal.goal_id not in normal else goal.strength
                # Explicit current crisis shares the highest band with an
                # actual maximum-strength existing bodily emergency. All
                # still compete on relative strength; no forced action.
                urgent = goal.crisis or (goal.goal_id in (HUNGER_GOAL, RECOVERY_GOAL) and strength >= 1)
                return -int(urgent), -strength, goal.goal_id
            # Replacing a duplicate with verification keeps the prior tie basis.
            label = STEP_GOAL if ordinary is not None and ordinary.strength == verification.score else VERIFY_GOAL
            return 0, -verification.score, label

        return sorted(goals, key=priority)

    def assess_candidate(self, candidate):
        skill = candidate.skill
        op, target = skill.operation, skill.target
        frame = self.perception.body_frame
        amounts = ()
        if op == "CRAFT" and (rule := inventory_recipe(target)) is not None:
            amounts = rule.ingredients
        elif op == "TABLE_CRAFT" and frame is not None and menu_operation(target) == op:
            product = menu_item(target)
            current = tuple(r for r in frame.production_rules if r.product == product and r.operation == op and r.rule_id == menu_recipe_rule_id(target))
            # Current observed recipes supersede catalog alternatives.
            rules = current or tuple(r for r in (
                frame.production_catalog.for_products((product,)) if frame.production_catalog is not None else ())
                if r.operation == op)
            ingredient_sets = {r.ingredients for r in rules}
            if len(ingredient_sets) == 1:
                amounts = next(iter(ingredient_sets))
        elif op == "PLACE" and placement_product(target) is not None:
            amounts = ((placement_product(target), 1),)
        elif op == "EAT" and any(row.target == target for row in self.foods()):
            amounts = ((target, 1),)
        elif op == "DEPOSIT" and menu_operation(target) == "DEPOSIT":
            amounts = ((menu_item(target), menu_amount(target)),)
        requirements = tuple(ResourceRequirement(item, count, self._current_inventory(item))
                             for item, count in amounts)
        costs = tuple(ResourceCost(item, count) for item, count in amounts)
        if frame is not None and op == "SOW" and (row := agro_choice(frame.agro, op, target)) is not None:
            seed = CROPS[row.crop]["seed"]
            requirements = (ResourceRequirement(seed, 1, row.seeds),)
            costs = (ResourceCost(seed, 1),)
        elif op == "DROP" and target in drop_targets(self.perception):
            item, _, count = drop_parts(target)
            costs = (ResourceCost(item, count),)
        risks = ()
        if candidate.descent is not None:
            risks = (RiskFact("drop_height", candidate.descent.drop_height, "blocks"),
                     RiskFact("damage", None))
        if candidate.skill.operation == "ATTACK":
            risks = (RiskFact("self_health", self.perception.get("BodyHealth").state.value),)
        return ActionAssessment(candidate.goal_id, requirements, costs, risks)

    def qualify_candidate(self, candidate):
        assessment = self.assess_candidate(candidate)
        if assessment.feasible is False:
            return None
        if assessment.requirements or assessment.costs or assessment.risks:
            candidate = replace(candidate, assessment=assessment)
        return self.effect_reversal_candidate(candidate)

    def candidates(self, goal_limit=2, *, skip=0, basis=None, all_motives=False):
        goals, question = self.decision_basis() if basis is None else basis
        rows = tuple(self._capability_offers(goals, question))
        # Extra sideways/backward sensing remains an ordinary choice. Prefer
        # progressing along a currently bindable MOVE over examining every cone
        # at every cell. In a genuine no-MOVE situation all unseen directions
        # retain their full motive strength; no option is barred by this rank.
        if any(c.skill.operation == "MOVE" and not c.frontier_reviewed for c in rows):
            rows = tuple(
                replace(c, score=min(c.score, WALK_STRENGTH * .5))
                if c.skill.operation == "LOOK" and c.look_direction in ("left", "right", "back")
                else c for c in rows
            )
        experiment = self.action_experiment_candidate() if any(g.goal_id == EXPERIMENT_GOAL for g in goals) else None
        if experiment is not None:
            bound = tuple(rows)
            def same(candidate):
                return (candidate.skill.operation == experiment.skill.operation
                        and candidate.skill.target == experiment.skill.target
                        and candidate.skill.profile == "DIRECT")
            rows = (tuple(replace(c, experiment=experiment.experiment) if same(c) else c for c in bound)
                    if any(same(c) for c in bound) else (*bound, experiment))
        rows = tuple(row for c in rows if (row := self.qualify_candidate(c)) is not None)
        # Exact dispatch and Context qualification must see every independent
        # premise; a public candidate view can merge already capable actions.
        if not all_motives:
            rows = aggregate_candidates(rows)
        if goal_limit is None and not skip:
            yield from rows
            return
        # The default API limit counts Goals with bindings, not desires without
        # a current Skill. Context adds its own active/repeat checks before L1.
        bound = tuple(rows)
        available = {candidate.goal_id for candidate in bound}
        ranked = self.ranked_goals((g for g in goals if g.goal_id in available), candidates=bound)
        eligible = {g.goal_id for g in ranked[skip : None if goal_limit is None else skip + goal_limit]}
        yield from (candidate for candidate in bound if candidate.goal_id in eligible)

    def required_menu_quantities(self):
        """Current explicit Self needs. Equal desires combine by max, not addition."""
        scope = self.long_goal_scope()
        if scope is None:
            return {}
        requirements = [(c.subject, c.minimum) for c in self.long_goals.active_conditions(scope)
                        if c.kind == "inventory"]
        for goal in self.goals.values():
            if (goal.requirement is not None and goal.requirement.scope == self.motive_scope()
                    and self._need_current(goal.requirement_parent)):
                requirements.append((goal.requirement.item, goal.requirement.minimum))
            if (goal.resource_need is not None and goal.resource_parent in self.goals
                    and goal.sequence >= self.perception.body_since):
                requirements.append((goal.resource_need.resource, goal.resource_need.minimum))
        minima = {}
        for item, minimum in requirements:
            minima[item] = max(minimum, minima.get(item, 0))
        return minima

    def required_menu_items(self):
        """Only a still-unfilled explicit condition justifies a targeted transfer."""
        return tuple(sorted(item for item, minimum in self.required_menu_quantities().items()
                            if type(count := self._current_inventory(item)) is int and count < minimum))

    def _observe_menu_frame(self, frame):
        """Maintain encounter state once per accepted body observation, not per query."""
        if frame is not self.perception.body_frame:
            return
        if self._menu_body_epoch != self.perception.body_epoch:
            self._menu_body_epoch = self.perception.body_epoch
            self._menu_completed.clear()
            self._menu_open_position = None
            self._menu_closed_stock = None
            self._menu_open_states = {}
        position = Schema._work_position(frame)
        # A completed OPEN is an episode result, not a permanent rejection.
        # Only actual current ordinary offers and body observations can reopen
        # it at the same position. No timer, unknown, or mere close/reopen.
        opened = current_menu_targets(self.perception, "OPEN")
        if (position is not None and opened and self.perception.confirmed("NearbyReady")):
            if self._menu_open_position is not None and position != self._menu_open_position:
                self._menu_completed = {key for key in self._menu_completed if key[0] != "OPEN"}
                self._menu_open_states = {}
                self._menu_closed_stock = None
            self._menu_open_position = position
            states = {s.subject:s.value for s in frame.percepts if s.type == "MenuState"
                      and type(s.value) is int and s.subject in opened}
            for target, value in states.items():
                if target in self._menu_open_states and self._menu_open_states[target] != value:
                    self._menu_completed.discard(("OPEN", target))
            # An omitted fixture is not evidence that its previously observed
            # state is invalid. Keep completed local encounters so a later
            # positive change, rather than absence alone, permits reconsideration.
            completed = {key[1] for key in self._menu_completed if key[0] == "OPEN"}
            self._menu_open_states = {target: value for target, value in
                                      (self._menu_open_states | states).items()
                                      if target in opened or target in completed}
            # Count changes while a menu is closed can create a new legitimate
            # purpose (use new materials or refill consumed food). Only
            # compare positively known quantities, not missing/UNKNOWN.
            stock = {s.subject:s.value for s in frame.percepts if s.type == "Inventory"
                     and type(s.value) is int}
            previous = self._menu_closed_stock
            if frame.carried_stock is not None:
                # A complete current carried sample can also prove that a
                # formerly held item is now zero; an omitted partial sample
                # alone never asserts it.
                known_names = set(stock) | {name for name,_ in frame.carried_stock.rows}
                known_names.update(previous or {})
                for name in known_names:
                    count = frame.carried_stock.count(name)
                    if type(count) is int and (name not in stock or stock[name] == count):
                        stock[name] = count
                    elif name in stock:
                        stock.pop(name)
            if previous is not None and any(name in previous and previous[name] != value
                                             for name, value in stock.items()):
                self._menu_completed = {key for key in self._menu_completed if key[0] != "OPEN"}
            self._menu_closed_stock = stock if previous is None else {**previous, **stock}
            # Observations are already bounded, but do not retain arbitrary
            # past item vocabulary as this short encounter's comparison key.
            if len(self._menu_closed_stock) > 256:
                self._menu_closed_stock = stock

    def menu_targets(self, operation, *, required_item=None, ordinary_only=False):
        ordinary = tuple(target for target in current_menu_targets(
            self.perception, operation, danger=self.danger_override(),
            food_items=self.classified("Food"), material_items=self.current_material_items(),
            required_quantities=self.required_menu_quantities())
            if self._menu_key(operation, target) not in self._menu_completed)
        if operation != "WITHDRAW" or ordinary_only:
            return ordinary
        required = self.required_menu_items()
        if required_item is not None:
            required = (required_item,) if required_item in required else ()
        explicit = tuple(target for item in required
                         for target in current_menu_targets(self.perception, operation,
                                                            danger=self.danger_override(), required_item=item)
                         if self._menu_receipt_key(operation, target) not in self._menu_completed)
        return tuple(dict.fromkeys((*ordinary, *explicit)))

    @staticmethod
    def _menu_receipt_key(operation, target):
        # Exact server-confirmed state/slot offer, independent of ordinary
        # non-reversal policy. One explicit deficit may require several fresh
        # receipts, never the same exact receipt twice.
        return ("TRANSFER_RECEIPT", *target.split(":")[1:4], operation, menu_item(target), target)

    def _menu_key(self, operation, target):
        if operation in ("WITHDRAW", "DEPOSIT"):
            parts = target.split(":")
            frame = self.perception.body_frame
            marker = self.perception.get("MenuStock", "furnace_menu")
            if marker.frame is frame and marker.state.value == 1:
                # Processing input, fuel and output are separate non-reversing
                # effects. A newly offered actual state/slot can be another
                # unit of production, not a replay of the old receipt.
                role = parts[-1] if len(parts) == 10 else "output"
                return ("PROCESS_TRANSFER", *parts[1:4], operation, menu_item(target), role, target)
            # Ordinary storage transfer may not immediately reverse.
            return ("TRANSFER", *parts[1:4], menu_item(target), parts[-1] if len(parts) == 10 else "storage")
        return operation, target

    def completed_menu(self, skill, result):
        if (skill.operation in MENU_OPERATIONS and result.outcome == "SUCCESS"
                and result.terminal_observed):
            key = self._menu_key(skill.operation, skill.target)
            if key[0] == "PROCESS_TRANSFER":
                # Retain the last completed exact receipt per process role;
                # there is no unbounded per-state history.
                self._menu_completed = {old for old in self._menu_completed
                                        if old[0] != "PROCESS_TRANSFER" or old[:-1] != key[:-1]}
            elif skill.operation == "OPEN":
                self._menu_completed = {old for old in self._menu_completed if old[0] != "PROCESS_TRANSFER"}
            self._menu_completed.add(key)
            if key[0] == "TRANSFER":
                receipt = self._menu_receipt_key(skill.operation, skill.target)
                self._menu_completed = {old for old in self._menu_completed
                                        if old[0] != "TRANSFER_RECEIPT" or old[:-1] != receipt[:-1]}
                self._menu_completed.add(receipt)
            if skill.operation in ("OPEN", "CLOSE"):
                # Menu-internal transfers are not a reason to immediately
                # reopen; compare only a new closed inventory sample.
                self._menu_closed_stock = None

    def _capability_offers(self, goals, question):
        """Keep motives separate until Context has screened each one."""
        allowed = {g.goal_id for g in goals}
        ordinary = self._ordinary_offers(goals, question)
        long = (c for c in self.long_goal_candidates() if c.goal_id in allowed)
        for candidate in chain(ordinary, long):
            # Past difficulty modestly adjusts only an already-qualified
            # approach. Never removes a candidate or creates physical authority.
            if (self.exploration is not None and candidate.skill.operation == "MOVE"
                    and candidate.skill.target.startswith("subject:")):
                preference = self.exploration.appraisal.preference(candidate.skill.target)
                if preference != 1:
                    candidate = replace(candidate, score=min(1., candidate.score * preference))
            yield candidate

    def _ordinary_offers(self, goals, question):
        verification = self.inspection_candidate() if VERIFY_GOAL in self.goals else None
        allowed = {g.goal_id for g in goals}
        motives = {g.goal_id: g.action_motive for g in goals if g.goal_id in allowed}
        area = {}
        frontier = ()
        passages = self.passage_candidates(allowed)
        if self.frontier and (AREA_GOAL in allowed or FOOD_NEED_GOALS.intersection(allowed)):
            frontier = self._frontier_offers(allowed)
            allowed.discard(AREA_GOAL)
        if AREA_GOAL in allowed and self.area is not None:
            _, bindings = self._area_offers(*self._base_basis())
            area = {}
            for key, target in bindings:
                area.setdefault(key, set()).add(target)
            allowed = (allowed - {AREA_GOAL}) | area.keys()
        for candidate in self._bound_candidates(allowed, question, verification):
            if candidate.goal_id in area:
                if candidate.skill.target in area[candidate.goal_id]:
                    yield replace(
                        candidate, goal_id=AREA_GOAL, score=AREA_STRENGTH, action_motive=motives.get(AREA_GOAL),
                    )
            elif candidate.goal_id not in (THREAT_GOAL, COMBAT_GOAL) and motives.get(candidate.goal_id) is not None:
                yield replace(candidate, action_motive=motives[candidate.goal_id])
            else:
                yield candidate
        # Preserve the ordinary order of the stronger non-exploration choices.
        yield from frontier
        yield from passages

    def _breathing_candidate(self, goal):
        p = self.perception
        if ("SWIM" in self.operations and p.operation_ready("SWIM")
                and p.get("BodyInWater").state.value == p.get("BodySubmerged").state.value == 1
                and p.get("BodyOxygen").state.value is not None
                and p.get("WaterEscape").state.value == 1):
            return Candidate(Skill("MOVE", "SWIM", "WaterEscape", "surface"),
                             goal.goal_id, goal.strength)
        return None

    def _bound_candidates(self, allowed, question, verification):
        if BREATHING_GOAL in allowed:
            candidate = self._breathing_candidate(self.goals[BREATHING_GOAL])
            if candidate is not None:
                yield candidate
        if CONSTRUCTION_GOAL in allowed and (construction := self.construction_candidate()) is not None:
            yield construction
        prerequisite = self._requirement_goal()
        if prerequisite is not None and prerequisite.goal_id in allowed:
            yield from self.requirement_candidates(prerequisite)
        for goal in tuple(self.goals.values()):
            if goal.resource_need is not None and goal.goal_id in allowed:
                yield from self.resource_candidates(goal)
        for skill in SKILLS:
            if skill.skill_id == "REST":
                p = self.perception
                if ("REST" in self.operations and p.operation_ready("REST")
                        and p.get(skill.meter).state.value is not None
                        and rest_site_ready(p, self.danger_override()) and p.get("Sleeping").state.value != 1):
                    for motive in self._rest_goals():
                        if motive.goal_id in allowed:
                            yield Candidate(skill, motive.goal_id, motive.strength)
                continue
            goal = self.goals.get(Schema.rules[skill.meter][0])
            if not goal or goal.goal_id not in allowed or skill.operation not in self.operations:
                continue
            if self.perception.get(skill.meter).state.value is None:
                continue
            if skill.skill_id == "EAT":
                foods = tuple(self.foods())
                if not foods:
                    continue
                skill = foods[0] if len(foods) == 1 else FOOD
            elif not self.perception.operation_ready(skill.operation):
                continue
            elif skill.skill_id == "MOVE" and self.perception.get("AtShelter").state.value == 1:
                continue
            yield Candidate(skill, goal.goal_id, goal.strength)
        yield from self.food_acquisition(allowed)
        yield from self.food_production(allowed)
        for operation, (goal_id, _, _) in CREATE_GOALS.items():
            if goal_id in allowed:
                goal = self.goals[goal_id]
                for row in self._work_bindings(operation, goal):
                    target = row.skill.target
                    if operation == "CRAFT":
                        # Ordinary discovery motive belongs to Schema, not a
                        # second rule in the physical Capability binding.
                        # A separate exact need/long condition may legitimately
                        # request further production even when some stock exists.
                        motive = (self.exploration._work_opportunities.get("CRAFT")
                                  if self.exploration is not None else None)
                        if (row.observed_target_kind in self.classified("Food")
                                or motive is not None and target not in (motive[1] or ())):
                            continue
                    repair = (operation == "PLACE" and self.exploration is not None
                              and target in self.exploration.home_maintenance.targets)
                    score = goal.strength if operation != "PLACE" or repair else min(goal.strength, 0.3)
                    yield replace(row, score=score, observed_target_kind=None,
                                  action_motive="REPAIR_HOME" if repair else None)
        if DROP_GOAL in allowed and "DROP" in self.operations:
            for target in drop_targets(self.perception):
                skill = Skill("DROP", "DROP", "DropPressure" if target.count(":") == 2 else "DropDirtSlot", target)
                yield Candidate(skill, DROP_GOAL, self.goals[DROP_GOAL].strength)
        for operation, (goal_id, skill_id, _) in EQUIPMENT_GOALS.items():
            if goal_id in allowed and operation in self.operations:
                for target in (self.exploration.equipment_motive_targets(self.perception, operation)
                               if self.exploration is not None else equipment_targets(self.perception, operation)):
                    yield Candidate(
                        Skill(skill_id, operation, "EquipmentHead", target), goal_id,
                        self.goals[goal_id].strength,
                    )
        for operation, (goal_id, _, _) in MENU_GOALS.items():
            if goal_id in allowed:
                for row in self._work_bindings(operation, self.goals[goal_id], ordinary_only=True):
                    if operation == "TABLE_CRAFT" and row.observed_target_kind in self.classified("Food"):
                        continue
                    yield replace(row, observed_target_kind=None)
        for operation, (goal_id, _, _) in AGRO_GOALS.items():
            if goal_id in allowed:
                for candidate in self._work_bindings(operation, self.goals[goal_id]):
                    row = agro_choice(self.perception.body_frame.agro, operation, candidate.skill.target)
                    score = candidate.score
                    if operation == "HARVEST" and row.product_count > 0:
                        score = min(score, .1)
                    yield replace(candidate, score=score)
        if LOOK_GOAL in allowed and "LOOK" in self.operations:
            for target in self.look_options():
                yield Candidate(Skill("LOOK", "LOOK", "Gaze", target), LOOK_GOAL,
                                self.goals[LOOK_GOAL].strength, look_direction=self.look_direction(target))
        if SLEEP_GOAL in allowed and "SLEEP" in self.operations:
            target = sleep_target(self.perception)
            if target is not None:
                skill = Skill("SLEEP", "SLEEP", "Sleeping", target)
                yield Candidate(skill, SLEEP_GOAL, self.goals[SLEEP_GOAL].strength,
                                historical_bed_match=self.matches_historical_bed(target))
        if question is not None and question.goal_id not in allowed:
            question = None
        if question is not None:
            yield question
        if IMAGINE_GOAL in allowed and (imagine := self.imagine()) is not None:
            yield imagine
        dream = self.dream()
        if dream is not None and dream.goal_id in allowed:
            yield dream
        if VERIFY_GOAL in allowed and verification is not None:
            yield verification
        elif APPROACH_GOAL in allowed and self.approach_candidate() is not None:
            yield from self.approach_candidates()
        elif (
            STEP_GOAL in allowed and "MOVE" in self.operations
            and not self.witnessed_danger()
        ):
            target = move_target(self.perception)
            if target is not None:
                skill = Skill("MOVE", "MOVE", "StepOpen", target)
                yield Candidate(skill, STEP_GOAL, self.goals[STEP_GOAL].strength)
            for place in fixed_places(self.perception):
                if (place.kind == "descent" or fixed_place_interest(self.perception, place)) and place.target != target:
                    yield Candidate(Skill("MOVE", "MOVE", "StepOpen", place.target), STEP_GOAL,
                                    self.goals[STEP_GOAL].strength, observed_target_kind=place.kind,
                                    descent=place if place.kind == "descent" else None,
                                    descent_scope=(self.motive_scope() or (self.perception.self_id,
                                        self.perception.session_id, self.perception.body_epoch, None))
                                    if place.kind == "descent" else None)
        if HOME_GOAL in allowed:
            yield from self.home_candidates()
        if THREAT_GOAL in allowed:
            yield from self.retreat_candidates()
        if COMBAT_GOAL in allowed:
            attacks = self.defensive_attacks()
            if attacks:
                goal = self.goals[COMBAT_GOAL]
                yield Candidate(attacks[0], COMBAT_GOAL, goal.strength)
        if GATHER_GOAL in allowed:
            goal = self.goals[GATHER_GOAL]
            frame = self.perception.body_frame
            yield from self._work_bindings("MOVE", goal)
            for operation in ("ACQUIRE", "DIG"):
                for candidate in self._work_bindings(operation, goal, ordinary_only=True):
                    if operation == "DIG" and candidate.skill.target in frame.terrain_dig_refs:
                        continue  # Terrain removal requires its distinct purpose.
                    yield candidate
        if "CHAT" in self.operations:
            for key in sorted(allowed):
                goal = self.goals.get(key)
                binding = goal.speech if goal is not None else None
                if binding is not None and binding.talk is not None and self.talk_available(binding):
                    skill = Skill("TALK", "CHAT", "Speech", key, profile="AUTOMATIC")
                    yield Candidate(skill, key, goal.strength, binding)
        if CHAT_GOAL in allowed and "CHAT" in self.operations:
            goal = self.goals[CHAT_GOAL]
            binding = goal.speech
            if binding is not None:
                skill = Skill(
                    "REPLY", "CHAT", "Speech", str(binding.speech.sequence), profile="THINK_REPLY"
                )
                yield Candidate(skill, goal.goal_id, goal.strength, binding)
        # Preserve the ordinary options first. At most one extra depth per decision.
        if question is not None:
            depth = self._extra_question_depth(question.score)
            if depth is not None:
                yield replace(question, question_depth=depth)


def premise(skill_id, values, target):
    if skill_id == "LOOK":
        return (target == values.get("look_target") or target in values.get("look_targets", ()),)
    if skill_id == "EAT_FOOD" and "food_inventory" in values:
        return (values.get("hunger"), values.get("bread"), values.get("apple"),
                tuple(tuple(row) for row in values["food_inventory"]))
    if skill_id == "ATTACK" and "attack_offers" in values:
        return (any(ref == target for _, ref in values["attack_offers"]), values.get("threat"))
    if skill_id == "DROP":
        return (target in values.get("drop_targets", ()),) if target.count(":") == 2 else (values.get("drop_dirt_slot"),)
    if skill_id == "MOVE":
        if target.startswith("step:"):
            return tuple(values.get(k) for k in ("step_target", "step_open", "at_step"))
        # SIM58: a smaller number in the same return-risk band does not make
        # a failed action worth issuing again. UNKNOWN remains distinct.
        margin = values.get("return_margin")
        return (None if margin is None else margin < 5,)
    if skill_id in ("EQUIP", "UNEQUIP"):
        if ":hand:" in target:
            binding = values.get("agro_targets", {}).get("PREPARE_HAND")
            return (binding == target or isinstance(binding, (list, tuple)) and target in binding,)
        return (target in values.get("equipment_targets", ()),)
    if skill_id in MENU_OPERATIONS:
        return (target in values.get("menu_targets", {}).get(skill_id, ()),)
    if skill_id in AGRO_OPERATIONS:
        # Sowing and harvesting can refer to the same cell, not the same premise.
        targets = values.get("agro_targets")
        return (isinstance(targets, dict) and (targets.get(skill_id) == target or
                isinstance(targets.get(skill_id), (list, tuple)) and target in targets[skill_id]),)
    if skill_id == "DIG":
        signature = values.get("dig_grants", {}).get(target)
        return target in values.get("gather_refs", ()), tuple(signature) if signature is not None else None
    if skill_id == "PICKUP":
        return (target in values.get("gather_refs", ()),)
    if skill_id == "CRAFT" and "creation_recipes" in values:
        counts = values["creation_recipes"].get(target)
        return (tuple(counts) if counts is not None else None,)
    if skill_id == "PLACE" and "creation_sites" in values:
        return (values["creation_sites"].get(target),)
    if skill_id == "CRAFT" and "craft_recipe" in values:
        recipe = values.get("craft_recipe")
        return (tuple(recipe) if isinstance(recipe, (tuple, list)) and len(recipe) == 4 and recipe[1] == target else None,
                values.get("craft_ready"))
    if skill_id == "PLACE" and "place_material" in values:
        material=values.get("place_material")
        return (tuple(material) if isinstance(material,(tuple,list)) else None, values.get("place_site"))
    # Historical single-recipe/single-site projection is interpreted through
    # the exact target's registry facts, not one fixed recipe or block type.
    if skill_id == "CRAFT":
        rule = RECIPES.get(target)
        return (None, values.get("craft_ready")) if rule is None else (
            values.get(rule["material"]), values.get(recipe_product(target)), values.get("craft_ready"))
    if skill_id == "PLACE":
        item = placement_product(target)
        return (values.get(item), values.get("place_site"))
    keys = {
        "EAT": ("hunger", target),
        "EAT_FOOD": ("hunger", "bread", "apple"),
        "REST": ("health", "stationary", "threat"),
        "LOOK": ("look_target",),
        "SLEEP": ("health", "daylight", "bed_x", "bed_y", "bed_z"),
        "ATTACK": ("hostile_id", "hostile_since", "hostile_reach", "threat"),
    }[skill_id]
    return tuple(values.get(k) for k in keys)


def repeat_blocked(last, skill, current):
    if not last or last["reason"] in {"BUSY", "PICK_DEFERRED"}:
        return False
    if last["outcome"] == "SUCCESS" and last["reason"] not in ("RESTED_NO_RECOVERY", "OBSERVED_SLEEP"):
        return False
    if last["reason"] == "RESTED_NO_RECOVERY" and last["outcome"] == "SUCCESS":
        # A witnessed pause is not an action failure. For Recovery alone,
        # repeating a pause without a change in recovery premise is pointless.
        # Fresh strain does not itself establish that health can recover.
        before = last["before"]
        hunger, old_hunger = current.get("hunger"), before.get("hunger")
        nutrition_improved = hunger is not None and (old_hunger is None or hunger > old_hunger)
        keys = ("health", "stationary", "threat", "nearby_ready")
        return not nutrition_improved and all(before.get(k) == current.get(k) for k in keys)
    if last["reason"] == "OBSERVED_SLEEP" and last["outcome"] == "SUCCESS":
        opening = current.get("fatigue_opening")
        if opening is not None and opening != last["before"].get("fatigue_opening"):
            return False
    basis = premise(skill.skill_id, current, skill.target)
    if premise(skill.skill_id, last["before"], skill.target) != basis:
        return False
    if last["outcome"] is None:
        after = last["after"]
        # A revoked witness can be renewed, but never replay an issued operation.
        if last["reason"] in (
            "STALE_BINDING", "STALE_TARGET", "NO_TARGET_SELECTED", "TARGET_INVALID_OR_DUPLICATE"
        ) and not operation_ready(
            skill.operation, after.get("hand_ready", 1) == 1, after.get("nearby_ready", 1) == 1
        ):
            return False
        if last["reason"] == "STALE_BINDING" and last["after_sequence"] > last["before_sequence"]:
            return premise(skill.skill_id, after, skill.target) == basis
    return True


def deduplicate_select_current(current):
    """Remove only exact flat duplicates of named food inventory rows.

    The request still contains each observed item, its food classification,
    and its exact quantity (including zero or UNKNOWN). Internal Perception
    and execution/history projections retain their existing shape.
    """
    current = {k: v for k, v in current.items() if k != "dig_grants"}
    inventory = current.get("food_inventory")
    if not isinstance(inventory, list):
        return current
    result = dict(current)
    for row in inventory:
        if not isinstance(row, (tuple, list)) or len(row) != 2:
            continue
        name, quantity = row
        if (isinstance(name, str) and name in result
                and type(result[name]) is type(quantity) and result[name] == quantity):
            result.pop(name)
    return result


def compact_select(body, max_chars, *, minimum=False):
    """Shrink only the request view. Option bindings and the original events stay intact."""
    # Keep the event and run references, result and source. The full before,
    # after, native receipts and identifiers still live in Continuity.
    for event in body["recent"]:
        event["payload"] = {
            key: value
            for key, value in event["payload"].items()
            if key in (
                "run_id", "skill_id", "version", "target", "bound_target", "outcome", "reason"
            )
        }
    if not minimum and len(json.dumps(body, ensure_ascii=False, separators=(",", ":"))) <= max_chars:
        return
    # Inventory profiles can grow without expanding the minimum decision
    # context for every unrelated action. Keep positive/unknown entries and
    # summarize only observed zero quantities; no change to the actual Body
    # facts or the candidate/retry premise.
    inventory = body["current"].get("food_inventory")
    if isinstance(inventory, list) and inventory:
        current = dict(body["current"])
        for name, _ in inventory:
            current.pop(name, None)  # Redundant flat projection.
        current["food_inventory"] = [row for row in inventory if row[1] != 0]
        current["observed_zero_food_count"] = sum(row[1] == 0 for row in inventory)
        body["current"] = current
        if not minimum and len(json.dumps(body, ensure_ascii=False, separators=(",", ":"))) <= max_chars:
            return
    # At the smallest observed tier retain the one DIRECT choice and DEFER.
    # Its Goal ID and score already carry the Goal and strength. Do not fold
    # PICK, speech, competing choices or active runs into that representation.
    if body["profile"] != "DECISION" or body["active"] or len(body["options"]) != 2:
        return
    label, offered = next(iter(body["options"].items()))
    skill = offered["skill"]
    if skill["profile"] != "DIRECT":
        return
    binding = {k: skill[k] for k in ("skill_id", "target", "version")}
    body["options"] = {**body["options"], label: dict(offered, skill=binding)}
    del body["goals"], body["active"], body["understanding"]
    if body["recent"]:
        event = body["recent"][0]
        detail = event["payload"]
        # Session + sequence identifies a Continuity event, not a Memory ID.
        body["recent"] = [
            dict(
                at=f"{event['session_id']}#{event['sequence']}",
                run=f"{event['source']}:{detail['run_id']}",
                skill_id=detail["skill_id"],
                target=detail.get("bound_target", detail["target"]),
                outcome=detail["outcome"],
                reason=detail["reason"],
            )
        ]


def fit_select_view(body, choices, max_chars, *, ranked=(), subject_move=None, minimum=False,
                    compare_defense=None, previously_presented=()):
    """Fit the ordinary priority slots using only candidates that can be shown."""
    def fits(view):
        return len(json.dumps(view, ensure_ascii=False, separators=(",", ":"))) <= max_chars

    def compact(view):
        if minimum:
            trimmed = dict(view, recent=[], understanding=[])
            compact_select(trimmed, max_chars, minimum=True)
            return trimmed if fits(trimmed) else None
        if fits(view):
            return view
        trimmed = dict(view, recent=[dict(event) for event in view["recent"]])
        compact_select(trimmed, max_chars)
        for attempt in (trimmed, dict(view, recent=[]), dict(trimmed, recent=[])):
            if fits(attempt):
                return attempt
        return None

    def project(indices, *, normal=False):
        retained = tuple(choices[i] for i in sorted(indices))
        options = dict(zip(ascii_uppercase[:len(retained) + 1], (*retained, None), strict=True))
        goal_ids = {c.goal_id for c in retained}
        view = dict(
            body,
            goals=[goal for goal in body["goals"] if goal["goal_id"] in goal_ids
                   or normal and body["current"].get("audience") != "SHARED" and goal["goal_id"] not in WORK_GOALS],
            options={label: c.view(include_assessment=False, include_motives=False) if c else "DEFER" for label, c in options.items()},
        )
        if subject_move is not None and not any(c.approach is not None for c in retained):
            current = dict(body["current"])
            current[subject_move] = {
                key: value for key, value in current[subject_move].items() if key != "destination"
            }
            view["current"] = current
        current = dict(view["current"])
        for field, operation in (("creation_recipes", "CRAFT"), ("creation_sites", "PLACE")):
            if field not in current:
                continue
            targets = {c.skill.target for c in retained if c.skill.operation == operation}
            all_offers = current[field]
            current[field] = {key: value for key, value in all_offers.items() if key in targets}
            if not current[field] or len(all_offers) == 1:
                current.pop(field)
        view["current"] = current
        if body["current"].get("audience") == "SHARED":
            # Bind the current stimulus to the *presented* CHAT choice, not
            # a latest-text cache or a previous viewer. No retrieval in L1.
            speech_choices = {label: c.speech for label, c in options.items()
                              if c is not None and c.speech is not None}
            # TALK chooses between topics/audiences, not tiny fragments.
            # Keep a stable bounded excerpt; fit fewer candidates if necessary.
            talk = any(binding.talk is not None for binding in speech_choices.values())
            limits = (COMMENT_EXCERPT,) if talk else (COMMENT_EXCERPT, 48, 16, 1)
            for limit in limits:
                for label, binding in speech_choices.items():
                    view["options"][label]["speech"] = comment_stimulus(
                        binding.speech, limit, whole_spans=binding.talk is not None)
                    if binding.talk is not None:
                        view["options"][label]["talk"] = binding.talk.view()
                if fits(view):
                    break
            if talk and len(speech_choices) == 1 and not fits(view):
                # Last representable ordinary TALK choice: remove redundant
                # label/topic display detail before touching literal evidence.
                # Never trim a short source to an unreadable fragment.
                label, binding = next(iter(speech_choices.items()))
                if binding.talk is not None:
                    view["options"][label]["talk"] = binding.talk.view(minimum=True)
                    if not fits(view):
                        view["options"][label]["speech"] = comment_stimulus(
                            binding.speech, COMMENT_EXCERPT // 2, whole_spans=True)
        # A fight-or-retreat decision needs the same opponent's comparison,
        # before spending space on optional history or other appraisals.
        # Prefer compaction of history over omitting this small current view.
        # Never make a physically eligible action unpresentable just because
        # additional evidence did not fit the request.
        comparison = compare_defense(retained) if compare_defense is not None else ()
        fitted = compact(dict(view, subject_appraisal=list(comparison))) if comparison else None
        if fitted is None:
            fitted = compact(view)
        if (not normal and fitted is None and not any(c.optional_depth for c in retained)
                and any(c.question_depth is QuestionDepth.LOW for c in retained)):
            # LOW alone needs no annotation; the typed binding is unchanged.
            fitted = compact(dict(view, options={
                label: c.view(annotate_low=False, include_assessment=False, include_motives=False) if c else "DEFER" for label, c in options.items()
            }))
        return fitted, options

    if body["profile"] != "DECISION":
        return project(range(len(choices)), normal=True)  # Keep PICK's contract unchanged.
    # A shared TALK page can expose the bounded floor alternatives together;
    # physical/legacy Goal limits are unchanged. Budget fitting is still authoritative.
    goal_slots = 4 if choices and all(c.speech is not None and c.speech.talk is not None for c in choices) else 2
    if not minimum:
        preferred = set(ranked[:goal_slots])
        fitted, options = project((i for i, c in enumerate(choices) if c.goal_id in preferred),
                                  normal=True)
        if fitted is not None:
            return fitted, options
    else:
        fitted, options = None, {}

    # A candidate that cannot fit may not spend a Goal slot or remove a
    # workable alternative. Preserve the ordinary rank, at most two Goals,
    # presentation order, and the same complete Soul/current safety facts.
    priority = {key: rank for rank, key in enumerate(ranked)}
    shown = set(previously_presented)
    order = sorted(range(len(choices)), key=lambda i: (
        choices[i].optional_depth, priority[choices[i].goal_id], i in shown, -choices[i].score, i,
    ))
    if minimum:
        # The actual wire token limit is checked once more by the same
        # adapter. Keep only the best representable action plus DEFER.
        for i in order:
            if not choices[i].optional_depth:
                view, kept = project((i,))
                if view is not None:
                    return view, kept
        return None, {}
    included, used_goals = [], set()
    for i in order:
        choice = choices[i]
        if choice.goal_id not in used_goals and len(used_goals) >= goal_slots:
            continue
        if choice.optional_depth and not any(
            choices[j].goal_id == choice.goal_id
            and choices[j].question_depth is QuestionDepth.LOW for j in included
        ):
            continue  # An optional preset cannot replace its ordinary choice.
        view, kept = project((*included, i))
        if view is not None:
            included.append(i)
            used_goals.add(choice.goal_id)
            fitted, options = view, kept
    return fitted, options


class Context:
    @property
    def shared_only(self):
        return self.disclosure is not None and not self.parallel_interface

    @property
    def parallel_interface(self):
        return getattr(self.capability.perception, "interface_route", None) is not None

    def __init__(self, state, capability, *, disclosure=None, chat_expressions=()):
        self.state = state
        self.capability = capability
        if disclosure is not None:
            disclosure.validate(state)
        self.disclosure = disclosure
        self.chat_expressions = validate_chat_expressions(chat_expressions)
        if disclosure is None and self.chat_expressions:
            raise ValueError("chat expression requires disclosed dialogue")
        self.active = lambda: ()
        self.stream_activities = lambda: ()
        self.blocked = lambda _: False
        self.block_reason = None  # optional exact owner diagnostic, not an authority source
        self.request_decision = lambda: None
        self._recent_damage = None
        self._recent_look = None
        self._offered_question: Candidate | None = None
        self._last_choices: tuple[Candidate, ...] = ()
        # An actual L1 response acknowledges which motives were presented;
        # an opportunity preview, a failed compile or an unissued request does not.
        self._motive_presentation_scope = None
        self._motive_presentations = {}
        self._binding_presentations = {}
        self._deferred_premise = None
        self._deferred_choices = {}  # fitted choice -> (observed time, confidence or observation wait)
        self._body_opportunity_input = None
        self._move_intent_screen = None
        self._body_opportunities = frozenset()
        self._presented_intrinsic: dict[str, int] = {}
        self.select_input_limit = lambda: 4096
        self.think_input_limit = lambda: 4096
        self.question_input_limit = lambda: self.think_input_limit()
        self.structured_question_input_limit = lambda: self.question_input_limit()
        self._adapter_input_rejections = {}  # At most one proof per L2 profile/motive/preset.
        self._resume_announced = None
        # One bounded experience read per real rest/sleep episode, never per perception/L1 tick.
        self._dream_experience_cache = (None, ())
        capability.question_presentable = self.think_input_fits
        capability.ordinary_work = self._has_ordinary_work
        capability.idle_busy = lambda: bool(tuple(self.active()))

    def _blocked_reason(self, operation):
        reason = self.block_reason(operation) if self.block_reason is not None else None
        # Legacy Body integrations still use the original Boolean predicate.
        return reason if reason is not None else "BLOCKED_OPERATION" if self.blocked(operation) else None

    @staticmethod
    def body_active(active):
        return any(run["operation"] != "THINK" for run in active)

    def current_imagine(self, candidate):
        current = self.capability.imagine()
        if (
            current is not None and current.skill == candidate.skill
            and current.goal_id == candidate.goal_id and not self.body_active(self.active())
        ):
            return current
        return None

    def note_idle(self, frame):
        cap = self.capability
        p, operations = cap.perception, cap.imagine_operations
        if frame is None or not cap.imagine_enabled or operations is None or cap.exploration is None:
            return False
        active = tuple(self.active())
        if not cap.exploration.observe_idle(
            frame, p.body_epoch, operations,
            ready=p.body_available and not cap.threat_active(),
            busy=self.body_active(active),
        ):
            return False
        options, _ = self._options(
            cap.current(include_episode=True), None, self.state.continuity.recent(), active,
        )
        return any(option.skill.skill_id == "IMAGINE" for option in options.values())

    def decision_choices(self, choices):
        """Material choice identity, excluding rank, decision IDs and frame grants."""
        cap = self.capability
        p = cap.perception
        rows = []
        for candidate in choices:
            if candidate is None:
                continue
            skill = candidate.skill
            goal = cap.goals.get(candidate.goal_id)
            target = skill.target
            if candidate.move_intent is not None:
                # A declined speculative direction must not consume the
                # later independent physical grant in that same direction.
                # Keep its material evidence, not vector/ticket jitter.
                target = ("move_intent", candidate.move_intent.meaning,
                          candidate.move_intent_scope, candidate.retreat_scope)
            elif candidate.descent is not None:
                target = ("descent", candidate.descent.cell, candidate.descent.drop_height, candidate.descent_scope)
            elif candidate.retreat_heading is not None:
                target = ("retreat", candidate.retreat_heading)
            elif candidate.local_step is not None:
                step = candidate.local_step
                target = ("local_step", step.scope, step.cell, step.local_destination, step.evidence)
            elif candidate.frontier is not None:
                target = candidate.frontier
            elif candidate.approach is not None:
                place = candidate.approach.place
                target = (place.kind, place.subject or place.cell)
            elif candidate.inspection is not None:
                anchor = candidate.inspection.anchor
                target = (anchor.level_scope, anchor.block)
            elif skill.operation == "MOVE":
                if target.startswith("place:"):
                    target = target.split(":", 2)[2]
                elif target.startswith("step:"):
                    view = p.body_frame.walk if p.body_frame is not None else None
                    target = ("step", view.control if view is not None else None)
            elif skill.skill_id == "IMAGINE":
                target = goal.idle_landmark if goal is not None else None
            if goal is not None:
                change = goal.observed_change
                look = goal.observed_look
                subject = look.subject if look is not None else None
                interest = (
                    goal.observed_kind, goal.observed_feature, goal.observed_block,
                    (change.before, change.after) if change is not None else None,
                    (look.scope, subject.kind, getattr(subject, "entity_id", None),
                     getattr(subject, "born_seq", None), getattr(subject, "cell", None),
                     getattr(subject, "block", None)) if look is not None else None,
                    goal.review,
                )
            else:
                interest = None
            rows.append((candidate.goal_id, skill.skill_id, skill.operation, skill.meter,
                         skill.profile, skill.version, target,
                         candidate.question_depth, candidate.missing_target, interest,
                         candidate.speech, candidate.interruption_target,
                         candidate.resuming, candidate.action_motive, candidate.observed_target_kind,
                         candidate.experiment, candidate.motive_refs))
        return tuple(rows)

    def _defer_premise(self, current):
        """Current Self/Body and ordinary decision facts, not the fitted page."""
        cap = self.capability
        p, frame = cap.perception, cap.perception.body_frame
        # Shared bodily needs and risk, not incidental readiness tickets, pose
        # samples, or one operation's transient offer. An operation that loses
        # its qualification is tracked separately by the actual eligible set.
        facts = tuple((name, current.get(name)) for name in (
            "hunger", "health", "bread", "apple", "threat", "daylight", "defense_available",
        ))
        # For DEFER identity, only a positively established rest/sleep
        # episode is a changed opportunity. UNKNOWN -> 0 without such an
        # episode is not a new recovery choice; the actual physical facts
        # and qualification still keep their original three-valued semantics.
        episodes = tuple(current.get(name) == 1 for name in ("resting", "sleeping"))
        margin = current.get("return_margin")
        return (p.body_epoch, cap.motive_scope(), facts, episodes,
                None if margin is None else margin < 5,
                tuple(tuple(row) for row in current.get("food_inventory", ())),
                Schema._work_position(frame) if frame is not None else None,
                frame.equipment.slots if frame is not None and frame.equipment is not None else None,
                current.get("oxygen"), current.get("submerged"), current.get("in_water"),
                (current.get("water_return") or {}).get("local_segment"))

    def _defer_keys(self, choices):
        """An actual candidate and its current evidence, not a spent Goal."""
        cap = self.capability
        rows = tuple(c for c in choices if c is not None)
        # Share the bounded general risk projection across unrelated options;
        # only a subject-bound intention needs its own target appraisal.
        def appraisal_key(row):
            return (row.get("subject"), row.get("current"), row.get("danger"),
                    row.get("motion"), row.get("closing"), row.get("difficulty"),
                    row.get("combat"), row.get("combat_basis"))
        general = tuple(map(appraisal_key, self._appraisal_projection(())))
        for candidate, key in zip(rows, self.decision_choices(rows), strict=True):
            goal = cap.goals.get(candidate.goal_id)
            purpose = None if goal is None else (
                goal.description, round(goal.strength, 2), goal.crisis, goal.resource_need,
                goal.resource_parent, goal.requirement, goal.requirement_parent,
                # Goal retains its proposed condition, while the observed
                # quantity may progress in the world before it is achieved.
                cap._current_inventory(goal.requirement.item) if goal.requirement is not None else None,
                cap._current_inventory(goal.resource_need.resource) if goal.resource_need is not None else None,
                (goal.construction.operation, goal.construction.cell, goal.construction.block)
                if goal.construction is not None else None,
            )
            appraisal = (tuple(map(appraisal_key, self._appraisal_projection((candidate,))))
                         if candidate.skill.target.startswith("subject:") or candidate.skill.operation == "ATTACK"
                         else general)
            yield (key, candidate.question_opening, purpose, candidate.assessment,
                   candidate.effect_reversal, candidate.frontier_reviewed,
                   candidate.frontier_revisit, appraisal)

    def deferred_offer(self, options):
        # Capture *before* awaiting the backend; the Goal store may move on.
        shown = tuple(c for c in options.values() if c is not None)
        keys = frozenset((key, c.move_intent is not None)
                         for c, key in zip(shown, self._defer_keys(shown), strict=True))
        return self._defer_premise(self.capability.current()), keys

    def note_defer(self, offer):
        premise, keys = offer
        p = self.capability.perception
        if (not p.cognitive_available or self._defer_premise(self.capability.current()) != premise
                or not keys):
            return False  # A late answer cannot consume a different body's/new evidence's choices.
        if self._deferred_premise != premise:
            self._deferred_premise = premise
            self._deferred_choices.clear()
        at = p.body_frame.observed_at if p.body_frame is not None else None
        for key, waits_for_observation in keys:
            if waits_for_observation:
                # A deferred read-only unconfirmed direction is not useful
                # new work merely because time passed. Keep DEFER local to
                # the shown binding and let changed evidence reopen it.
                remember_recent(self._deferred_choices, key, (at, None), 256)
                continue
            former = self._deferred_choices.get(key)
            weight = (decayed_weight(former[1], max(0, at - former[0]),
                                     half_life_ms=OBSERVED_HALF_LIFE_MS / 8)
                      if former is not None and at is not None and former[0] is not None else
                      0. if former is None else former[1])
            remember_recent(self._deferred_choices, key, (at, min(8., weight + 1.)), 256)
        if all(waits_for_observation for _, waits_for_observation in keys):
            self.capability.reconsider_movement_observation()
        return True

    def _active_deferred(self):
        # An ordinary choice is a preference, not a physical veto. Its age
        # is evaluated on observations; no timer separately wakes L1.
        frame = self.capability.perception.body_frame
        if not self._deferred_choices:
            return frozenset()
        return frozenset(key for key, (at, weight) in self._deferred_choices.items()
                         if weight is None or frame is None or at is None or frame.observed_at < at
                         or decayed_weight(weight, frame.observed_at - at,
                                           half_life_ms=OBSERVED_HALF_LIFE_MS / 8) > .5)

    def clear_deferred(self):
        self._deferred_premise = None
        self._deferred_choices.clear()

    def note_decision_offer(self, options):
        self._last_choices = tuple(c for c in options.values() if c is not None)
        for candidate in self._last_choices:
            if candidate.question_opening is not None:
                self._presented_intrinsic[candidate.goal_id] = candidate.question_opening
        self._offered_question = next(
            (c for c in self._last_choices if c.question_depth is QuestionDepth.LOW),
            None,
        )
        goal = self.capability.goals.get(CURIOSITY_GOAL)
        if goal is not None and any(
            c.goal_id == CURIOSITY_GOAL and c.question_opening == goal.sequence
            for c in self._last_choices
        ):
            return goal  # Capture exact fitted observation, without consuming it.
        return None

    def motive_presentation(self, options):
        p = self.capability.perception
        scope = (p.self_id, p.session_id, p.body_epoch, self.capability.motive_scope())
        goals = tuple(dict.fromkeys(
            candidate.goal_id for candidate in options.values() if candidate is not None
        ))
        bindings = self.decision_choices(options.values())
        return scope, goals, bindings

    def acknowledge_motive_presentation(self, presentation):
        scope, goals, bindings = presentation
        p = self.capability.perception
        if not p.body_available or scope != self.motive_presentation({})[0] or not goals:
            return False
        if scope != self._motive_presentation_scope:
            self._motive_presentation_scope = scope
            self._motive_presentations.clear()
            self._binding_presentations.clear()
        for goal in goals:
            # One bounded, volatile last-presentation order, not a Goal veto.
            remember_recent(self._motive_presentations, goal, None, 256)
        for binding in bindings:
            remember_recent(self._binding_presentations, binding, None, 256)
        return True

    def _previously_presented(self, choices):
        if self._motive_presentation_scope != self.motive_presentation({})[0]:
            return ()
        return tuple(i for i, binding in enumerate(self.decision_choices(choices))
                     if binding in self._binding_presentations)

    def _presentation_rank(self, ranked):
        """Ordinary strongest purpose plus a fair opportunity for other motives."""
        # The strongest crisis motive should face its other tactic in the
        # same ordinary choice when both are already qualified. Deferred or
        # physically unavailable candidates never enter ranked.
        if ranked and ranked[0] in (THREAT_GOAL, COMBAT_GOAL):
            companion = COMBAT_GOAL if ranked[0] == THREAT_GOAL else THREAT_GOAL
            if companion in ranked:
                return (ranked[0], companion, *(g for g in ranked if g not in (ranked[0], companion)))
        if len(ranked) <= 2 or self._motive_presentation_scope != self.motive_presentation({})[0]:
            return ranked
        # Keep the strongest motive, never impose a specific action. The
        # second ordinary slot gives precedence to a currently qualified
        # motive which has had less opportunity to be judged by L1.
        def idle(goal_id):
            goal = self.capability.goals.get(goal_id)
            return goal is not None and (goal.idle_landmark is not None or goal.action_motive == IDLE_VIEW)

        # Idle openings deliberately follow ordinary work. Once actual
        # ordinary options are declined, the existing DEFER page may expose
        # idle imagination; fairness must not promote it ahead of a duty.
        ordinary = tuple(goal for goal in ranked if not idle(goal))
        if len(ordinary) < 2:
            return ranked
        order = {goal: i for i, goal in enumerate(self._motive_presentations)}
        primary = ordinary[0]
        rank = min(ordinary[1:], key=lambda goal: order.get(goal, -1))
        return (primary, rank, *(goal for goal in ranked if goal not in (primary, rank)))
    def fitted_speech_bindings(self):
        """Exact offered input bindings; no reconstruction from latest frames."""
        return tuple(c.speech for c in self._last_choices if c.speech is not None)

    def note_question_selected(self, candidate):
        # A selected opening that could not start can be reconsidered after
        # a genuinely positive recovery. Non-selected/DEFERred openings keep
        # the existing offered marker; none is a consumed Goal.
        if (candidate is not None and candidate.question_opening is not None
                and self._presented_intrinsic.get(candidate.goal_id) == candidate.question_opening):
            self._presented_intrinsic.pop(candidate.goal_id)

    def _already_offered_question(self, candidate):
        return (candidate.question_opening is not None
                and self._presented_intrinsic.get(candidate.goal_id) == candidate.question_opening)

    def presentable(self, *, retry_from=None, observe_defer=False):
        # An edge may uncover a lower-ranked option. Use the real SELECT fit
        # without spending its optional observations or announcing an offer.
        fit = self._prepare_select(self.select_input_limit(), report=False, retry_from=retry_from,
                                   observe_defer=observe_defer)
        return () if fit is None else tuple(c for c in fit[1].values() if c is not None)

    def observe_body_opportunities(self, choice_keys, *, refresh=False, hinted=False, authority_held=False):
        """Compare the actual SELECT menu after a meaningful Body observation."""
        cap = self.capability
        p, frame = cap.perception, cap.perception.body_frame
        if frame is None:
            return None
        # Use the same actionable facts as Context, plus the Body's scoped
        # offers. Raw sequences/clock, renewal of a grant, and sub-cell drift
        # are not new facts. Keep this cheap on the unchanged reader path.
        facts = cap.current(include_episode=True)
        facts.pop("step_target", None)
        margin = facts.pop("return_margin", None)
        facts["return_risk"] = None if margin is None else margin < 5
        # Recorded path length is useful to the model but a rounded distance
        # alone is not a new decision opportunity or execution authority.
        water_return = facts.get("water_return")
        if water_return is not None:
            facts["water_return"] = water_return["local_segment"]
        walk = frame.walk
        place = walk.destination if walk is not None else None
        motion = None if walk_grant(p) is None else (
            frame.adjacent_direction,
            None if walk is None else (walk.control, walk.retreat_clearance, walk.route_only,
                                       walk.observed_source, walk.observed_kind),
            None if place is None else (place.cell, place.source, place.kind, place.subject, place.route_key,
                                        cap.subject_route_observation_epoch(place.target)),
            () if walk is None else tuple((row.subject, row.cell, row.source, row.kind, row.route_key,
                                           cap.subject_route_observation_epoch(row.target)) for row in walk.approaches),
            () if walk is None else tuple((row.cell, row.source, row.kind) for row in walk.fixed_destinations),
            () if walk is None else tuple((row.control, tuple(round(v * 1000) for v in row.direction_xz))
                                          for row in walk.frontiers),
        )
        scope = p.body_epoch, p.body_available, cap.operations, cap.motive_scope()
        # A positive requalification after a definite no-effect refusal is
        # itself a new opportunity, even if geometry is unchanged. Compare
        # its bounded Boolean edge, not the continually renewed grant number.
        renewed, seen = [], set()
        if walk is not None and "MOVE" in cap.operations:
            for event in self.state.continuity.recent():
                row = event["payload"]
                target = row["target"]
                if (event["session_id"] != p.session_id or row["skill_id"] != "MOVE"
                        or target in seen or not target.startswith("subject:")):
                    continue
                seen.add(target)
                if (row.get("move_attempt") and (row["outcome"], row["reason"]) == (None, "STALE_TARGET")
                        and self._subject_move_requalified(row, Skill("MOVE", "MOVE", "StepOpen", target))):
                    renewed.append(target)
        escape = tuple(row.retreat_heading for row in cap.retreat_candidates())
        passage = (frame.route_obstruction.meaning, frozenset(
            (row.operation, row.target, row.cell, row.block) for row in cap.terrain_bindings()
            if type(row.obstruction) is RouteObstruction
        )) if type(frame.route_obstruction) is RouteObstruction else None
        # An owner/active-target gate is independent of terrain and bodily
        # evidence. Observe only semantic changes in the existing predicates,
        # never a timer, a run ID, or an invented positive physical grant.
        gates = tuple((operation, self._blocked_reason(operation))
                      for operation in sorted(cap.operations | {"THINK", "CHAT"}))
        occupied = frozenset((row["operation"], row["target"], row.get("bound_target"),
                              row.get("automatic_escape_scope") is not None)
                             for row in self.active())
        evidence = (motion, frame.observed_objects, frame.environment_cells or None,
                    frame.environment_features, frame.observed_entity_kinds or None, tuple(sorted(set(renewed))),
                    authority_held, escape, passage,
                    tuple((row.meaning, cap._move_intent_suppressed(row) if row.status == "UNKNOWN" else False)
                          for row in frame.move_intent_directions), gates, occupied,
                    self._active_deferred())
        source = scope, facts, evidence
        prior = self._body_opportunity_input
        if not refresh and not hinted and source == prior:
            return None
        self._body_opportunity_input = source
        choices = self.presentable(observe_defer=True)
        if trace.active():
            # No raw IDs/coordinates; only changes in the visible eligibility
            # gates and real fitted choices. A missing menu is not itself proof
            # of the precise exclusion predicate or physical impossibility.
            directions = frame.move_intent_directions
            screen = (dict(unknown=sum(row.status == "UNKNOWN" for row in directions),
                           blocked=sum(row.status == "BLOCKED" for row in directions),
                           body_available=p.body_available, authority_held=authority_held,
                           move_supported=cap.move_intent_supported and cap.frontier and "MOVE" in cap.operations,
                           scoped=cap._move_intent_episode() is not None,
                           stationary=p.get("Stationary").state.value,
                           threat_active=cap.threat_active(), witnessed_danger=cap.witnessed_danger(),
                           resting=p.get("Resting").state.value, sleeping=p.get("Sleeping").state.value,
                           move_blocked=self._blocked_reason("MOVE") is not None,
                           move_block_reason=self._blocked_reason("MOVE"),
                           intent_presentable=sum(c.move_intent is not None for c in choices))
                      if directions else None)
            if screen != self._move_intent_screen:
                if screen is not None:
                    trace.emit("context.move_intent_screen", compile_seq=p.body_sequence, **screen)
                self._move_intent_screen = screen
        current = frozenset(choice_keys(choices))
        # Reuse the existing offered-opening screen: an unchanged already
        # presented question remains visible on another genuine wake, but
        # loss and return of its same premise alone is not a fresh L1 choice.
        offered = frozenset(choice_keys(c for c in choices if self._already_offered_question(c)))
        # Losing observation alone is not positive release of a Body gate.
        # Existing lifecycle owners (e.g. external REST) handle their own
        # terminal witnesses, including scope changes and positive wake.
        opened = bool(
            prior is not None and prior[0] == scope and p.body_available
            and current - self._body_opportunities - offered
            and (any(value is not None and value != prior[1].get(key)
                     for key, value in facts.items())
                 or any(value is not None and value != old
                        for value, old in zip(evidence, prior[2], strict=True)))
        )
        # Domain hints (urgent pressure, evidence, questions, or real goal
        # progression) are checked against the completed ordinary fit, not
        # a transient snapshot between separate Schema/Context subscribers.
        # These established domain edges already compare their semantics
        # (including appraisal/urgency with unchanged candidate IDs). Do not
        # keep a second menu/signals cache; a fitted choice is the final gate.
        opened |= bool(hinted and p.cognitive_available and choices)
        # Like changed target appraisal, a changed local retrace qualification
        # can matter to an unchanged choice. Do not wake on a repeated snapshot
        # or on incomparable old body/World history.
        former_return = prior[1].get("water_return") if prior is not None else None
        current_return = facts.get("water_return")
        opened |= bool(prior is not None and prior[0] == scope and p.body_available and choices
                       and former_return is not None and current_return is not None
                       and former_return != current_return
                       and {former_return, current_return} & {"QUALIFIED", "BLOCKED"})
        self._body_opportunities = current  # Loss is tracked but cannot open L1 by itself.
        return choices, opened

    def _unoffered_choice(self):
        return any(
            not candidate.optional_depth
            and not (
                candidate.goal_id in INTRINSIC_QUESTION_GOALS
                and self._presented_intrinsic.get(candidate.goal_id) == candidate.question_opening
            )
            and not any(
                old.goal_id == candidate.goal_id and old.skill.skill_id == candidate.skill.skill_id
                and old.question_opening == candidate.question_opening
                and old.experiment == candidate.experiment
                and candidate.same_retry_target(old)
                for old in self._last_choices
            )
            for candidate in self.presentable()
        )

    def subscribe(self, notify, *, recovery_notify=None):
        cap = self.capability
        p = cap.perception
        route_risk = (p.body_epoch, None)
        readiness_wake = -1
        resting_scope = None
        last_threat = -1
        last_gather = ((), (), (), ())
        danger_questions: dict[str, int] = {}
        last_appraisal = ()

        def changed(observation):
            nonlocal route_risk, readiness_wake, last_threat, resting_scope
            state = observation.state
            if state.type in ("Sleeping", "BedX", "BedY", "BedZ"):
                # State changes are dispatched after all current facts are cached.
                if "SLEEP" in cap.operations:
                    notify()
                return
            if state.type == "Resting":
                if state.subject != "self":
                    return
                scope = p.body_epoch, cap.motive_scope()
                if state.value == 1:
                    resting_scope = scope
                    dream = cap.dream()
                    if dream is not None and not self._dream_attempted(dream.skill.target, self.active()):
                        notify()
                elif state.value == 0:
                    ended, resting_scope = resting_scope == scope, None
                    # A Self-owned REST already gives an Execution terminal.
                    # UNKNOWN alone is not evidence that an external rest ended.
                    if (ended and p.body_available
                            and not any(r["operation"] == "REST" for r in self.active())
                            and self._unoffered_choice()):
                        notify()
                return
            if state.type == "ReturnMargin" and state.subject == "self":
                risk = None if state.value is None else state.value < 5
                if route_risk != (p.body_epoch, risk):
                    route_risk = (p.body_epoch, risk)
                    notify()
                return
            if state.type in ("BodyOxygen", "WaterEscape"):
                # A newly known route or a changed breathing need can wake
                # the normal chooser without waiting for a periodic tick.
                goal = cap.goals.get(BREATHING_GOAL)
                if state.subject == "self" and goal is not None and cap._survival_can_compete(goal):
                    notify()
                return
            if state.type in ("HandReady", "NearbyReady"):
                if (
                    not cap.operations or not p.body_available or state.subject != "self"
                    or readiness_wake == p.sequence
                ):
                    return

                def bound_to_readiness(c):
                    return (
                        state.type == "HandReady" and c.question_opening is not None
                        and c.skill.meter == "BodyHunger"
                    ) or not operation_ready(
                        c.skill.operation,
                        hand=state.type != "HandReady",
                        nearby=state.type != "NearbyReady",
                    )

                if state.value == 1:
                    # A positive grant keeps the original wake for a ready operation.
                    options, _ = self._options(
                        cap.current(include_episode=True), None, self.state.continuity.recent(),
                        tuple(self.active()),
                    )
                    wake = any(map(bound_to_readiness, options.values()))
                else:
                    # Loss of eligibility is not authorization or a missing
                    # Target. It only lets a different L1 option surface.
                    wake = (any(map(bound_to_readiness, self._last_choices))
                            and self._unoffered_choice())
                if wake:
                    readiness_wake = p.sequence
                    notify()
                return
            if state.type in THREAT_SIGNALS and state.subject == "self":
                if last_threat == p.sequence:
                    return
                last_threat = p.sequence
                # A generic threat may interrupt rest; it cannot identify an NPC.
                if p.get("HostileEntity").frame is not None:
                    notify()
                elif "REST" in cap.operations and Schema.rules["BodyHealth"][0] in cap.goals:
                    notify()
                return
            if state.type == "AtShelter" and state.subject == "self":
                if Schema.rules["ReturnMargin"][0] in cap.goals:
                    notify()
                return
            if state.type in Schema.rules:
                if state.subject == "self":
                    notify()
                return
            if state.type == "Stationary" and state.subject == "self":
                # Standing can make the same already-known bed/rest site usable.
                if any(
                    key in cap.goals and cap._survival_can_compete(cap.goals[key])
                    for key in (REST_GOAL, SLEEP_GOAL)
                ):
                    notify()
                    return
            meter, subject = (
                ("BodyHunger", state.subject)
                if state.type == "Inventory"
                else ("BodyHealth", "self")
            )
            if (
                state.subject == subject
                and (state.type != "Inventory" or subject in cap.classified("Food"))
                and Schema.rules[meter][0] in self.capability.goals
            ):
                notify()

        token = p.subscribe(
            (
                *Schema.rules, *THREAT_SIGNALS, "Inventory", "Stationary", "Resting",
                "HandReady", "NearbyReady", "AtShelter", "Sleeping", "BedX", "BedY", "BedZ",
                "BodyOxygen", "WaterEscape",
            ),
            changed,
        )
        def note_frame(frame):
            nonlocal last_gather, resting_scope, last_appraisal
            before_experiment = cap.goals.get(EXPERIMENT_GOAL)
            cap.note_motive_frame(frame)
            if (cap.goals.get(EXPERIMENT_GOAL) is not None
                    and cap.goals.get(EXPERIMENT_GOAL) != before_experiment
                    and self._unoffered_choice()):
                notify()
            if frame.body_change is not None:
                resting_scope = None
                last_appraisal = ()
                self._last_choices = ()
            if frame.percepts:
                gather = frame.gather_offers, frame.food_drop_offers, frame.attack_offers, drop_targets(p)
                if gather != last_gather:
                    last_gather = gather
                    notify()
                if cap.observe_food_reserve() and self._unoffered_choice():
                    notify()
            elif frame.body_change is not None:
                cap.observe_food_reserve()
            if frame.body_change is not None or frame.damage is not None:
                self._recent_damage = frame if frame.damage is not None else None
                if cap.idle_view is not None:
                    cap.idle_view.pause()
            focus = frame.look_focus if "LOOK" in cap.operations else None
            if frame.body_change is not None or frame.damage is not None:
                self._recent_look = None
            elif focus is not None and focus.witness is not None:
                self._recent_look = (frame.sequence, focus) if (
                    focus.entities or focus.terrain or focus.front_surface is not None
                ) else None
            elif frame.percepts and self._recent_look is not None and (
                focus is None or focus.pose != self._recent_look[1].pose
            ):
                self._recent_look = None
            # Raw damage goes in the next ordinary view; legacy Threat/target
            # state transitions have their own notifier above. Only an actual
            # newly available breathing/rest/sleep drive can open a decision on its own.
            if (
                frame.damage is None and cap.exploration is not None
                and cap.exploration.survival_changed_on == frame.sequence
                and any(
                    goal.sequence == frame.sequence and (
                        goal.goal_id in (BREATHING_GOAL, REST_GOAL, SLEEP_GOAL)
                        or goal.goal_id in (THREAT_GOAL, COMBAT_GOAL) and self._unoffered_choice())
                    and cap._survival_can_compete(goal)
                    for goal in cap.goals.values()
                )
            ):
                notify()
            if (frame.percepts or frame.body_change) and cap.exploration is not None:
                created = cap.exploration.observe_creation(p, cap.operations)
                equipped = cap.exploration.observe_equipment(p, cap.operations)
                looked = cap.exploration.observe_look(p, cap.operations)
                walking = cap.exploration.observe_walk(p, cap.operations)
                approaching = cap.exploration.observe_approach(p, cap.operations)
                planted = cap.exploration.observe_agro(p, cap.operations)
                menu = cap.exploration.observe_menu(p, cap.operations, food_items=cap.classified("Food"), material_items=cap.current_material_items(), required_quantities=cap.required_menu_quantities())
                if approaching:
                    options, _ = self._options(
                        cap.current(include_episode=True), None, self.state.continuity.recent(),
                        tuple(self.active()),
                    )
                    if any(c.approach is not None for c in options.values()) and self._unoffered_choice():
                        notify()
                if created or equipped or planted or menu or (
                    cap.area is None and (looked or walking)
                ) or walking and HOME_GOAL in cap.goals:
                    notify()
            curiosity = cap.observe_curiosity(frame)
            if frame.body_change is not None:
                danger_questions.clear()
            threat = p.get("Threat")
            if (frame is p.body_frame and (threat.frame is frame or frame.nearby_subjects is not None)
                    and frame.body_change is None and frame.damage is None):
                if cap.immediate_threat():
                    for key in INTRINSIC_QUESTION_GOALS:
                        goal = cap.goals.get(key)
                        if (goal is not None and goal.sequence == frame.sequence
                                and cap._interest_present(goal, frame)):
                            danger_questions[key] = goal.sequence
                elif cap.danger_clear() and not cap.threat_active():
                    # Only recover still-current openings born while unsafe, never
                    # a cue already presented (e.g. the model previously deferred).
                    for key, opening in danger_questions.items():
                        candidate = cap.curiosity_question(key)
                        if (candidate is not None and candidate.question_opening == opening
                                and self._presented_intrinsic.get(key, -1) < opening):
                            curiosity.add(key)
                    danger_questions.clear()
            # A real change in a relevant appraisal can justify another normal
            # decision even when the actual candidates have the same IDs.
            # Compile the real ordinary menu first; assessment neither adds an
            # operation nor opens L1 when no lawful candidate fits. No timer.
            if (frame.percepts and frame.nearby_subjects is not None
                    and cap.exploration is not None and p.body_available
                    and cap.exploration.appraisal_changed_on == frame.sequence):
                choices = self.presentable()
                projection = self._appraisal_projection(choices)
                if projection != last_appraisal:
                    # When an observation becomes unbound, a currently relevant
                    # alternative or uncertain danger may still merit review.
                    if choices and (projection or last_appraisal):
                        notify()
                    last_appraisal = projection
            if self.note_idle(frame):
                notify()
            cap.observe_dream_opening()
            sleep = cap.sleep_review
            if sleep is not None and sleep.observe(p, frame, danger=cap.danger_override()):
                dream = cap.dream()
                if dream is not None and (any(self._dream_subjects(sleeping=True))
                                          or self._dream_experiences(dream)):
                    notify()
            previous = self._offered_question
            withdrawn = previous is not None and cap.current_question(previous) is None
            if withdrawn:
                self._offered_question = None
                # Expired evidence can free a seat for any genuinely unoffered
                # fitted choice, not just another QUESTION. Expiration itself
                # does not prove a Body release and cannot replay the old offer.
                if p.body_available and frame.body_change is None and self._unoffered_choice():
                    notify()
            pending_resume = cap.resume.pending
            if pending_resume is None:
                self._resume_announced = None
            if (
                curiosity or pending_resume is not None
                and pending_resume != self._resume_announced and cap.safe_for_resume()
            ):
                options, _ = self._options(
                    cap.current(include_episode=True), None, self.state.continuity.recent(),
                    tuple(self.active()),
                )
                if any(c.resuming for c in options.values()):
                    self._resume_announced = pending_resume
                    notify()
                if any(c.goal_id in curiosity for c in options.values()):
                    notify()

        release_frames = p.subscribe_frames(note_frame)
        self.request_decision = recovery_notify or notify

        def unsubscribe():
            release_frames()
            p.unsubscribe(token)
            self.request_decision = lambda: None

        return unsubscribe

    def _project_l2_experience(self, data, max_chars, topic):
        cap = self.capability
        scope = attributed_scope(cap.perception, cap.motive_scope())
        if scope is None or topic is None:
            return ()
        def fits():
            return len(json.dumps(data, ensure_ascii=False, separators=(",", ":"))) <= max_chars
        recent_ids = tuple((e["session_id"], e["event_id"]) for e in self.state.continuity.recent())
        refs = []
        # Project one relevant Recent outcome first; do not exclude it unless it fits.
        for experience in cap.memory.recent_experience(scope, topic, recent_ids)[:1]:
            data["recent_experience"] = experience.view()
            if fits():
                refs.append(experience.ref)
            else:
                data.pop("recent_experience")
        retrieved = cap.memory.retrieve(scope, topic, exclude_event_ids=tuple(refs))
        # Exact scope takes priority; previous sessions may supply only the
        # narrow historical projection, never current authority.
        if len(retrieved) < RETRIEVED_LIMIT:
            retrieved += cap.memory.retrieve_historical(
                scope, topic, exclude_event_ids=tuple(refs), limit=RETRIEVED_LIMIT-len(retrieved),
            )
        if retrieved:
            data["retrieved_experience"] = []
            for experience in retrieved:
                data["retrieved_experience"].append(experience.view())
                if fits():
                    refs.append(experience.ref)
                else:
                    data["retrieved_experience"].pop()
            if not data["retrieved_experience"]:
                data.pop("retrieved_experience")
        return tuple(refs)

    def _question_data(self, candidate, binding=None):
        cap = self.capability
        goal = cap.bound_question_goal(candidate, binding)
        if goal is None:
            return None, None
        data = dict(
            profile="THINK_QUESTION", current=deduplicate_select_current(cap.current(include_creation_offers=False)), soul=self.state.soul.text,
            goal=goal.view(),
        )
        if candidate.goal_id == WILL_GOAL:
            data["will_enabled"] = True
        if candidate.goal_id == LONG_GOAL_REVIEW:
            pending = {row[0] for row in cap._long_goal_review_basis}
            focus = next((row for row in cap.long_goals.view()
                          if row.get("will_mode") and row["plan_id"] in pending), None)
            if focus is not None:
                data.update(long_goal_plans=[focus], long_goal_plan_ids=[focus["plan_id"]],
                            will_plan_ids=[focus["plan_id"]])
        if isinstance(goal.review, FailureEvidence) and goal.review.strategy.recipe[0] == "purpose":
            parent = cap.reviewed_goal(goal.review)
            data["reviewed_goal"] = {"goal_id": goal.review.strategy.goal_id, "active": parent is not None}
            if parent is not None:
                view = parent.view()
                data["reviewed_goal"].update(
                    {key: view[key] for key in ("description", "strength", "desired_inventory", "parent_goal_id")
                     if key in view}
                )
                if parent.goal_id in FOOD_NEED_GOALS:
                    need = next(target for target in FOOD_NEEDS if target.goal_id == parent.goal_id)
                    data["reviewed_goal"]["need"] = need.view()
                    data["reviewed_goal"]["observed_food_count"] = cap._carry_food_count()
                if parent.resource_need is not None:
                    data["reviewed_goal"]["observed_requirement"] = parent.resource_need.view()
                elif parent.requirement is not None:
                    data["reviewed_goal"]["observed_requirement"] = {
                        "resource": parent.requirement.item, "minimum": parent.requirement.minimum,
                        "observed": cap._current_inventory(parent.requirement.item),
                    }
        if candidate.missing_target is not None:
            data["missing_target"] = candidate.missing_target.view()
            if candidate.missing_target == RESERVE_FOOD_NEED:
                data["observed_food_count"] = cap._carry_food_count()
        if candidate.goal_id in INTRINSIC_QUESTION_GOALS and goal.observed_kind is not None:
            data["observed_nearby_kind"] = goal.observed_kind
        return goal, data

    def _question_relevance(self, goal, candidate):
        """Current typed purpose and observed subject, not a language keyword search."""
        cap = self.capability
        parent = (cap.reviewed_goal(goal.review) if isinstance(goal.review, FailureEvidence)
                  and goal.review.strategy.recipe[0] == "purpose" else goal)
        parent_id = parent.goal_id if parent is not None else None
        wanted = set()
        need = candidate.missing_target
        if need is not None and need.target_type is NeedTargetType.FOOD or parent_id in FOOD_NEED_GOALS:
            wanted.update(cap.classified("Food"))
        if need is not None and need.target_type is NeedTargetType.INVENTORY:
            wanted.add(need.item)
        if parent is not None:
            if parent.resource_need is not None:
                wanted.add(parent.resource_need.resource)
            if parent.requirement is not None:
                wanted.add(parent.requirement.item)
        subject = goal.observed_kind
        cell = None
        if goal.observed_block is not None:
            block = goal.observed_block.block
            subject, cell = block.block, block.key[:3]
        elif goal.observed_look is not None:
            observed = goal.observed_look.subject
            subject = getattr(observed, "block", None) or getattr(observed, "kind", None)
            cell = getattr(observed, "cell", None)
            if not isinstance(cell, tuple) or len(cell) != 3:
                cell = None
        if isinstance(goal.review, RouteObstruction):
            cell = goal.review.cell
        if isinstance(goal.review, FailureEvidence) and goal.review.reversal is not None:
            effect = goal.review.reversal[-1].effect
            cell = effect.cell
            wanted.update(state for state in (effect.before, effect.after) if state != "air")
        if subject is not None:
            wanted.add(subject)
            if (resource := observed_resource(subject)) is not None:
                wanted.add(resource)
        return frozenset(wanted), cell

    def _question_progress(self, goal, candidate):
        """The parent condition is distinct from a successful intermediate action."""
        review = goal.review
        if isinstance(review, ShelterReview):
            return dict(goal_id=goal.goal_id, remaining="LIVING_SPACE_CONDITION")
        if isinstance(review, RouteObstruction):
            return dict(goal_id=goal.goal_id, remaining="ROUTE_OUTCOME")
        parent = (self.capability.reviewed_goal(review)
                  if isinstance(review, FailureEvidence) and review.strategy.recipe[0] == "purpose"
                  else None)
        if candidate.missing_target is not None:
            return dict(goal_id=candidate.missing_target.goal_id, remaining="INVENTORY_CONDITION")
        if parent is not None:
            remaining = ("INVENTORY_CONDITION" if parent.goal_id in FOOD_NEED_GOALS
                         or parent.requirement is not None or parent.resource_need is not None
                         else "PURPOSE_OUTCOME")
            return dict(goal_id=parent.goal_id, remaining=remaining)
        return None

    @staticmethod
    def _purpose_test(probe, wanted, cell, progress):
        """A current probe directly tests an observed condition, not a whole purpose."""
        if progress is None:
            return False
        if progress["remaining"] == "ROUTE_OUTCOME":
            return probe.operation == "MOVE" and probe.subject == "route" and probe.cell == cell
        if progress["remaining"] == "INVENTORY_CONDITION":
            return (probe.predicate == "ACTION_INVENTORY_DELTA" and probe.subject in wanted
                    and probe.operation in {"ACQUIRE", "CRAFT", "TABLE_CRAFT", "WITHDRAW"})
        return False

    @staticmethod
    def _rank_question_probes(probes, wanted, cell, known=(), progress=None):
        """Prefer the still-unverified purpose condition; remeasurement stays possible."""
        def rank(probe):
            if Context._purpose_test(probe, wanted, cell, progress):
                return (-2, 0)
            if (progress is not None and progress["remaining"] == "ROUTE_OUTCOME" and cell is not None
                    and probe.subject == "route_step" and probe.operation == "MOVE" and probe.cell is not None
                    and abs(probe.cell[0]-cell[0]) + abs(probe.cell[2]-cell[2]) == 1
                    and -3 <= probe.cell[1]-cell[1] <= 1):
                return (-1, 0)  # Intermediate arrival, never full route evidence.
            if cell is not None and probe.cell == cell:
                return (0, 0)
            if probe.subject in wanted:
                return (1, probe.operation not in {"ACQUIRE", "CRAFT", "TABLE_CRAFT", "WITHDRAW"})
            if cell is not None and probe.cell is not None:
                return (2, sum(abs(a-b) for a, b in zip(probe.cell, cell, strict=True)))
            return (3, 0)
        # A historical measurement is not a ban. Prefer unmeasured probes of
        # comparable purpose relevance and locality, then allow
        # a real recheck when useful; never substitute an unqualified action.
        route_purpose = progress is not None and progress["remaining"] in {"ROUTE_OUTCOME", "LIVING_SPACE_CONDITION"}
        def priority(probe):
            group, distance = rank(probe)
            # Adjacent qualified edits are alternative intermediate means.
            # For this observed spatial purpose, a fresh one is informative
            # even if a previously measured one is one block closer.
            return (group, probe in known, distance) if route_purpose else (group, distance, probe in known)
        return tuple(sorted(probes, key=priority))

    def _question_external_knowledge(self, data, goal, candidate, wanted, probes, relevant_cell, scope):
        # Only actual QUESTION compilation (including Will), never SELECT,
        # candidate enumeration, perception, or compact-retry compilation.
        cap = self.capability
        domain = getattr(cap.memory, "knowledge_domain", None)
        retrieve = getattr(cap.memory, "retrieve_external_knowledge", None)
        if not domain or scope is None or not callable(retrieve):
            return ()
        keys = set(wanted)
        broad_food = False
        parent = cap.reviewed_goal(goal.review) if isinstance(goal.review, FailureEvidence) and goal.review.strategy.recipe[0] == "purpose" else goal
        if (candidate.missing_target is not None and candidate.missing_target.target_type is NeedTargetType.FOOD
                or parent is not None and parent.goal_id in FOOD_NEED_GOALS
                or goal.will_evidence is not None and goal.will_evidence.subject == "BodyHunger"):
            topic = "food"
            broad_food = True
            # A broad desire does not make every known edible registry name
            # a specific current subject. Preserve actual qualified/observed
            # food first, otherwise search by the purpose itself.
            food = set(cap.classified("Food"))
            keys.difference_update(food)
            keys.update(probe.subject for probe in probes if probe.subject in food)
            if goal.observed_kind is not None:
                keys.add(goal.observed_kind)
            observed = goal.observed_look.subject if goal.observed_look is not None else None
            subject = getattr(observed, "block", None) or getattr(observed, "kind", None)
            if subject is not None:
                keys.add(subject)
        elif (isinstance(goal.review, ShelterReview) or goal.will_evidence is not None
                and goal.will_evidence.subject == "BodyHealth"):
            topic = "shelter"
        elif isinstance(goal.review, RouteObstruction):
            topic = "view"
            # The adjacent actual edit offers belong to this obstruction.
            # An unrelated operation in the ordinary action catalog does not.
            keys.update(probe.subject for probe in probes if probe.operation in {"DIG", "PLACE"}
                        and probe.cell is not None)
        elif (candidate.missing_target is not None or keys):
            topic = "material"
        else:
            topic = (experience_topic(goal.will_evidence.outcome.split(":")[0])
                     if goal.will_evidence is not None else None) or "view"
        for plan in data.get("long_goal_plans", ()):
            condition = plan.get("current")
            if isinstance(condition, dict) and type(condition.get("subject")) is str:
                keys.add(condition["subject"])
        if relevant_cell is not None:
            keys.update(probe.subject for probe in probes if probe.cell == relevant_cell)
        rows = retrieve(domain, scope, topic, tuple(sorted(keys)))
        if broad_food and keys and not rows:
            rows = retrieve(domain, scope, topic, ())
        return tuple(rows)[:2]

    def _knowledge_purpose_basis(self, row, probes, options, conditions, terrain, wanted, cell):
        """Connect advice to already qualified facts, not to a new Skill or Goal."""
        cap = self.capability
        subjects = frozenset(row["subjects"])
        prediction = row.get("prediction")
        frame = cap.perception.body_frame
        recipe = None
        if frame is not None:
            # The Body's actual rule is authoritative as a recipe option, not
            # the imported claim. Indexed current product lookup only.
            catalog = frame.production_catalog
            rules = tuple(dict.fromkeys((*frame.production_rules,
                *(catalog.for_products(subjects) if catalog is not None else ()))))
            relevant = (rule for rule in rules if rule.operation in cap.operations
                        and rule.product in subjects and
                        ((prediction is not None and
                          (rule.rule_id, rule.product, rule.operation) ==
                          (prediction.get("recipe_id"), prediction.get("subject"), prediction.get("operation")))
                         or (prediction is None and any(item in subjects for item, _ in rule.ingredients))))
            recipe = min(relevant, key=lambda rule: (rule.product not in wanted, rule.rule_id), default=None)
        requirement = None
        missing = frozenset()
        if recipe is not None:
            counts = tuple((item, minimum, cap._current_inventory(item)) for item, minimum in recipe.ingredients)
            missing = frozenset(item for item, minimum, observed in counts
                                if type(observed) is int and observed < minimum)
            unknown = tuple(item for item, _, observed in counts if type(observed) is not int)
            requirement = dict(operation=recipe.operation, product=recipe.product, rule_id=recipe.rule_id,
                               missing=[dict(item=item, minimum=minimum, observed=observed)
                                        for item, minimum, observed in counts if item in missing])
            if unknown:
                requirement["unknown"] = list(unknown)
        exact = tuple(probe for probe in probes if external_prediction_matches(prediction, probe))
        related = tuple(probe for probe in probes
                        if (probe.subject in subjects or probe.subject in missing)
                        and (probe.cell is None or cell is None or probe.cell == cell))
        actions = tuple(dict.fromkeys((*exact, *related)))
        next_options = tuple(option for option in options if (
            isinstance(option, RequirementOption)
            and (option.rule == recipe or option.rule.product in subjects)
            or isinstance(option, TerrainChoice) and option.block in subjects
            and (cell is None or option.cell == cell)))
        def relevant_condition(condition):
            if condition.kind == "terrain":
                choice = terrain.get((condition.subject, condition.cell))
                return choice is not None and choice.block in subjects and (cell is None or condition.cell == cell)
            return condition.subject in subjects or condition.kind == "inventory" and condition.subject in missing
        long_options = tuple(sorted((condition for condition in conditions if relevant_condition(condition)),
                                    key=lambda condition: (recipe is not None and condition.subject != recipe.product,
                                                           condition.subject not in missing)))
        return exact, actions, next_options, long_options, requirement

    @staticmethod
    def _knowledge_link_view(row, basis, data, action_refs, next_refs, long_refs):
        exact, actions, options, conditions, requirement = basis
        def aliases(eligible, offered):
            # Follow the relevance order (product then missing conditions),
            # rather than the order in which a general menu happened to fit.
            return [alias for value in eligible for alias, present in offered if value == present][:2]
        related = {"related_action_refs": aliases(actions, action_refs),
                   "related_next_refs": aliases(options, next_refs),
                   "related_long_refs": aliases(conditions, long_refs)}
        state = ("PRESENTED_REFERENCE" if any(related.values()) else
                 "REFERENCE_NOT_PRESENTED" if actions or options or conditions else "NO_CURRENT_REFERENCE")
        link = dict(purpose_ref="purpose_progress" if "purpose_progress" in data else "goal",
                    state=state, **{key: refs for key, refs in related.items() if refs})
        if requirement is not None:
            # Already-linked prerequisite aliases carry their own sufficient
            # evidence. Don't repeat those same counts in the small packet.
            shown_next = {value.item for alias, value in next_refs
                          if isinstance(value, RequirementOption) and alias in related["related_next_refs"]
                          and value.rule.rule_id == requirement["rule_id"]
                          and value.rule.product == requirement["product"]
                          and value.rule.operation == requirement["operation"]}
            missing = [entry for entry in requirement["missing"] if entry["item"] not in shown_next]
            if missing or requirement.get("unknown"):
                link["requirement"] = dict(requirement, missing=missing)
        view = dict(row, purpose_link=link)
        if row.get("prediction") is not None:
            view["matching_test_refs"] = aliases(exact, action_refs)
        return view

    def compile_question(self, candidate, ref, max_chars, binding=None, *, minimum=False):
        cap = self.capability
        p = cap.perception
        goal, data = self._question_data(candidate, binding)
        if goal is None or (ref.self_id, ref.session_id) != (p.self_id, p.session_id):
            return None
        will_enabled = candidate.goal_id == WILL_GOAL and goal.will_evidence is not None
        self._require_think_input(data, max_chars)
        if will_enabled:
            for entry in self.state.understanding.entries:
                if "SELF" not in entry["lenses"]:
                    continue
                row = {k: entry[k] for k in ("text", "lenses", "epistemic_status")}
                rows = [*data.get("will_understanding", ()), row]
                if len(rows) <= 3 and len(self._think_text(dict(data, will_understanding=rows))) <= max_chars:
                    data["will_understanding"] = rows
            # Will evidence/history gets priority over speculative action aliases.
            evidence = goal.will_evidence
            topic = ("food" if evidence.subject == "BodyHunger" else "shelter"
                     if evidence.subject == "BodyHealth" else experience_topic(evidence.outcome.split(":")[0]))
            will_topic = topic
        else:
            will_topic = None
        intrinsic = candidate.goal_id in INTRINSIC_QUESTION_GOALS
        refs = knowledge_refs = external_knowledge_refs = ()
        external_available = 0
        experience_refs = ()
        # One exact previously measured local result may inform this new
        # question before additional speculative terrain/action choices fill
        # its bounded optional budget. Compact retry keeps its old contract.
        recall_scope = attributed_scope(p, cap.motive_scope())
        recall_cells = cap.action_recall_cells() if not minimum and recall_scope is not None else ()
        if recall_cells:
            for knowledge in cap.memory.action_verification_candidates(recall_scope, (), cells=recall_cells):
                if len(self._think_text(dict(data, retrieved_verification=knowledge))) <= max_chars:
                    data["retrieved_verification"] = knowledge
                    knowledge_refs = (knowledge["record_id"],)
                    break
        action_refs = ()
        analogy_ref = None
        route_review = isinstance(goal.review, RouteObstruction)
        wanted, relevant_cell = self._question_relevance(goal, candidate)
        progress = self._question_progress(goal, candidate)
        if progress is not None:
            progress.update(state="UNVERIFIED", direct_tests=[])
            if len(self._think_text(dict(data, purpose_progress=progress))) <= max_chars:
                data["purpose_progress"] = progress
        available_probes = cap.action_probes() if route_review or not minimum else ()
        probes = available_probes
        if route_review:
            probes = tuple(probe for probe in probes if probe.predicate == "ACTION_OBSERVED_OUTCOME")
        # Current qualified alternatives are kept distinct from historical
        # measurement; known tests remain eligible for a genuine recheck.
        known_probes = getattr(cap.memory, "known_action_probes", None)
        known = known_probes(probes) if callable(known_probes) else ()
        probes = self._rank_question_probes(probes, wanted, relevant_cell, known, progress)
        measured_terrain = {(probe.operation, probe.cell, probe.subject) for probe in known
                            if probe.predicate == "ACTION_OBSERVED_OUTCOME"}

        def measured_edit(option):
            return isinstance(option, TerrainChoice) and (option.operation, option.cell, option.block) in measured_terrain
        action_budget_misses = set()
        offered_conditions = ()
        long_budget_misses = set()
        next_budget_misses = set()

        def fit_action(probe):
            nonlocal action_refs
            if probe in dict(action_refs).values() or len(action_refs) >= len(ACTION_ALIASES):
                return False
            alias = ACTION_ALIASES[len(action_refs)]
            proposed = (*action_refs, (alias, probe))
            rows = {key: value.view() for key, value in proposed}
            extra = {}
            if "purpose_progress" in data:
                updated = dict(data["purpose_progress"])
                if self._purpose_test(probe, wanted, relevant_cell, progress):
                    updated["direct_tests"] = [*updated["direct_tests"], alias]
                if probe in known:
                    updated["remeasure_tests"] = [*updated.get("remeasure_tests", ()), alias]
                extra["purpose_progress"] = updated
            if len(self._think_text(dict(data, action_options=rows, **extra))) <= max_chars:
                action_refs = proposed
                data.update(action_options=rows, **extra)
                return True
            action_budget_misses.add(probe)
            return False

        next_goal_refs = ()
        options = (tuple(sorted(cap.terrain_options(), key=measured_edit)) if route_review
                   else cap.requirement_options(candidate.missing_target))

        def fit_next(option):
            nonlocal next_goal_refs, next_budget_misses
            if option in dict(next_goal_refs).values():
                return False
            alias = f"req:{len(next_goal_refs)+1}"
            proposed = (*next_goal_refs, (alias, option))
            rows = {key: value.view() for key, value in proposed}
            if len(self._think_text(dict(data, next_goal_options=rows))) <= max_chars:
                next_goal_refs = proposed
                data["next_goal_options"] = rows
                return True
            next_budget_misses.add(option)
            return False

        long_goal_refs = ()
        long_goal_scope = cap.long_goal_scope()
        long_goal_plan_ids = tuple(data.get("long_goal_plan_ids", ()))
        will_plan_ids = tuple(data.get("will_plan_ids", ()))
        existing_plans = ()
        terrain = {}
        rules = ()
        purpose_review = isinstance(goal.review, FailureEvidence) and goal.review.strategy.recipe[0] == "purpose"
        reviewed_parent = cap.reviewed_goal(goal.review) if purpose_review else None
        if long_goal_scope is not None and (not purpose_review or reviewed_parent is not None):
            ids = tuple(row["plan_id"] for row in cap.long_goals.view())
            if purpose_review:
                # Reviewing one purpose cannot revise an unrelated active plan.
                ids = tuple(row["plan_id"] for row in cap.long_goal_provenance(reviewed_parent.goal_id))
            existing_plans = tuple(row for row in cap.long_goals.view() if row["plan_id"] in ids
                                   and ("will_mode" not in row or will_enabled or purpose_review
                                        or candidate.goal_id == LONG_GOAL_REVIEW))
            terrain = {("air" if choice.operation == "DIG" else choice.block, choice.cell): choice
                       for choice in cap.terrain_bindings()}
            offered_conditions = cap.long_goal_options(
                review_goal=reviewed_parent if purpose_review else None,
                wanted_subjects=wanted, relevant_cell=relevant_cell,
            )
            if route_review:
                # Prefer fresh alternatives over already measured equivalent
                # edits, not over unrelated inventory or a required recipe.
                # Preserve the existing relevance order and all eligibility.
                edits = iter(sorted((row for row in offered_conditions if row.kind == "terrain"),
                                    key=lambda row: measured_edit(terrain.get((row.subject, row.cell)))))
                offered_conditions = tuple(next(edits) if row.kind == "terrain" else row
                                           for row in offered_conditions)
            if offered_conditions and not minimum:
                subjects = {condition.subject for condition in offered_conditions}
                frame = p.body_frame
                rules = tuple(dict.fromkeys((
                    *frame.production_rules,
                    *(frame.production_catalog.for_products(subjects)
                      if frame.production_catalog is not None else ()),
                )))
                rules = tuple(rule for rule in rules
                              if rule.operation in cap.operations and rule.product in subjects)

        def fit_long(condition):
            nonlocal long_goal_refs
            if condition in dict(long_goal_refs).values():
                return False
            selected = tuple(value for _, value in long_goal_refs)
            members = (condition,)
            # A recipe is useful only as a complete observed requirement, not
            # as a bare output alias detached from its prerequisites. Keep
            # one actual recipe with its currently unmet, offered ingredients
            # in the same fitted packet, never manufacture a new condition.
            rule_view = None
            existing_rules = data.get("long_goal_rules", ())
            if condition.kind == "inventory" and len(existing_rules) < 4:
                for rule in rules:
                    if rule.product != condition.subject:
                        continue
                    view = {"operation": rule.operation, "product": rule.product,
                            "ingredients": dict(rule.ingredients), "produced": rule.produced}
                    if view in existing_rules:
                        break
                    required = []
                    for item, amount in rule.ingredients:
                        count = cap._current_inventory(item)
                        if type(count) is not int:
                            break
                        if count >= amount:
                            continue
                        missing = next((row for row in offered_conditions
                                        if row.kind == "inventory" and row.subject == item), None)
                        if missing is None:
                            break
                        if missing not in (*selected, *members, *required):
                            required.append(missing)
                    else:
                        members = (*members, *required)
                        rule_view = view
                        break
            proposed = (*long_goal_refs, *((f"lg:{len(long_goal_refs)+index+1}", row)
                                           for index, row in enumerate(members)))
            rows = {key: value.view() for key, value in proposed}
            details = dict(data.get("long_goal_terrain", {}))
            for alias, row in proposed:
                choice = terrain.get((row.subject, row.cell)) if row.kind == "terrain" else None
                if choice is not None:
                    details[alias] = {"operation": choice.operation, "block": choice.block}
            extra = {"long_goal_terrain": details} if details else {}
            # Source of the requalified sleep-site meaning, not a guarantee
            # of current safety or the purpose for choosing to return.
            home = p.body_frame.current_home
            if home is not None and home.scope == cap.long_goal_scope()[2:]:
                site = {alias: "CURRENT_REOBSERVED_PREVIOUS_SLEEP_SITE" for alias, row in proposed
                        if row.kind == "location" and row.subject == "home" and row.cell == home.cell}
                if site:
                    extra["long_goal_location_evidence"] = site
            if rule_view is not None:
                extra["long_goal_rules"] = [*existing_rules, rule_view]
            if len(self._think_text(dict(data, long_goal_options=rows, **extra))) <= max_chars:
                long_goal_refs = proposed
                data.update(long_goal_options=rows, **extra)
                return True
            long_budget_misses.add(condition)
            return False

        # First retain one best option for each available intent before any
        # one type absorbs the remaining budget. Then fill in fair rounds.
        # A minimum retry has at most one TEST, as before. Fitting an alias is
        # one atomic operation (including the actual evidence it refers to).
        action_iter = iter(probes)
        next_iter = iter(options)
        long_iter = iter(offered_conditions)

        def fit_one(source, fitter):
            return any(fitter(item) for item in source)

        def fit_recent_thought():
            if minimum or recall_scope is None:
                return
            # Use the settled ledger's exact references, including questions
            # with no hypotheses or proposal; no L1 and no new model call.
            thought_context = dict(goal.view())
            if goal.observed_kind is not None:
                thought_context["observed_nearby_kind"] = goal.observed_kind
            if candidate.missing_target is not None:
                thought_context["missing_target"] = candidate.missing_target.view()
            if goal.review is not None:
                thought_context["review_evidence"] = goal.review.view()
            recent_ids = tuple(row["payload"]["question_id"] for row in self.state.continuity.recent(
                include=lambda row: row["payload"].get("question_goal") == candidate.goal_id
                and isinstance(row["payload"].get("question_id"), str)))
            project = getattr(cap.memory, "recent_question_thought", None)
            if callable(project):
                plan_id = will_plan_ids[0] if will_plan_ids and goal.review is None and not will_enabled else None
                thought = project(recent_ids, scope=recall_scope, goal_id=candidate.goal_id,
                                  context=thought_context, review=goal.review, plan_id=plan_id)
                if thought and len(self._think_text(dict(data, recent_thought=thought))) <= max_chars:
                    data["recent_thought"] = thought
        knowledge_basis = []
        first_round = True
        while True:
            action_limit = 1 if minimum else len(ACTION_ALIASES)
            # Will formation is about future ends and conditions, not
            # first squeezing in another speculative physical action.
            if first_round and (will_enabled or will_plan_ids):
                fitted = [fit_one(long_iter, fit_long), fit_one(next_iter, fit_next),
                          len(action_refs) < action_limit and fit_one(action_iter, fit_action)]
            else:
                fitted = [
                    len(action_refs) < action_limit and fit_one(action_iter, fit_action),
                    fit_one(next_iter, fit_next),
                    fit_one(long_iter, fit_long),
                ]
            if first_round:
                first_round = False
                fit_recent_thought()
                if will_enabled and not minimum:
                    # Retain relevant experience after one useful condition
                    # has fitted, rather than allocating all optional room to
                    # experience before the model can see possible means.
                    experience_refs = self._project_l2_experience(data, max_chars, will_topic)
                # Preserve one applicable option of each intent before making
                # room for a single useful analogue. Physical authority and
                # aliases still come solely from current qualified offers.
                analogues = getattr(cap.memory, "action_analogy_candidates", None)
                if not minimum and not knowledge_refs and recall_scope is not None and callable(analogues):
                    pertinent = tuple(probe for probe in probes
                                      if probe.subject in wanted or probe.cell is not None
                                      and (probe.cell == relevant_cell or route_review
                                           and probe.operation in {"DIG", "PLACE"}))
                    for knowledge, probe in analogues(recall_scope, pertinent):
                        if len(self._think_text(dict(data, retrieved_verification=knowledge))) <= max_chars:
                            data["retrieved_verification"] = knowledge
                            knowledge_refs = (knowledge["record_id"],)
                            analogy_ref = (knowledge["record_id"], probe)
                            break
                # A plan ID permits a real revision/cancellation. Never put
                # an ID in the schema unless its present condition, purpose
                # and maintain constraints accompany it, including retry.
                presented_plans = list(data.get("long_goal_plans", ()))
                for row in existing_plans:
                    if row["plan_id"] in long_goal_plan_ids:
                        continue
                    plan_ids = (*long_goal_plan_ids, row["plan_id"])
                    plans = [*presented_plans, row]
                    new_will_ids = (*will_plan_ids, row["plan_id"]) if "will_mode" in row else will_plan_ids
                    extra = dict(long_goal_plan_ids=plan_ids, long_goal_plans=plans)
                    if new_will_ids:
                        extra["will_plan_ids"] = new_will_ids
                    if len(self._think_text(dict(data, **extra))) <= max_chars:
                        long_goal_plan_ids = plan_ids
                        will_plan_ids = new_will_ids
                        presented_plans = plans
                        data.update(extra)
                if not minimum:
                    rows = self._question_external_knowledge(
                        data, goal, candidate, wanted, probes, relevant_cell, recall_scope,
                    )
                    external_available = len(rows)
                    for row in rows:
                        basis = self._knowledge_purpose_basis(
                            row, probes, options, offered_conditions, terrain, wanted, relevant_cell,
                        )
                        _, related_actions, related_next, related_long, _ = basis
                        prior_rows = tuple(data.get("external_knowledge", ()))

                        def fit_packet():
                            proposed = [*prior_rows, self._knowledge_link_view(
                                row, basis, data, action_refs, next_goal_refs, long_goal_refs)]
                            if (len(self._think_text(dict(external_knowledge=proposed))) <= min(900, max_chars//4)
                                    and len(self._think_text(dict(data, external_knowledge=proposed))) <= max_chars):
                                data["external_knowledge"] = proposed
                                return True
                            return False

                        # First preserve ordinary intent options, then give
                        # the relevant advice a chance to retain its matching
                        # actual reference. A failed joint fit adds nothing.
                        if not fit_packet():
                            continue
                        for eligible, fitter, current, limit in (
                            (related_actions, fit_action, lambda: action_refs, 1),
                            (related_next, fit_next, lambda: next_goal_refs, 1),
                            (related_long, fit_long, lambda: long_goal_refs, 2),
                        ):
                            if not eligible or all(value in dict(current()).values() for value in eligible[:limit]):
                                continue
                            for value in eligible:
                                if value in dict(current()).values():
                                    continue
                                saved = dict(data), action_refs, next_goal_refs, long_goal_refs
                                if fitter(value) and fit_packet():
                                    break
                                original, action_refs, next_goal_refs, long_goal_refs = saved
                                data.clear()
                                data.update(original)
                        external_knowledge_refs = (*external_knowledge_refs, row["record_id"])
                        knowledge_basis.append((row, basis))
            if not any(fitted):
                break
        # General fair rounds may have fitted additional relevant aliases.
        # Refresh the compact links if they still fit, never dangling IDs.
        for index, (row, basis) in enumerate(knowledge_basis):
            rows = list(data["external_knowledge"])
            rows[index] = self._knowledge_link_view(row, basis, data, action_refs, next_goal_refs, long_goal_refs)
            if (len(self._think_text(dict(external_knowledge=rows))) <= min(900, max_chars//4)
                    and len(self._think_text(dict(data, external_knowledge=rows))) <= max_chars):
                data["external_knowledge"] = rows
        material_offer = None
        inventory_subjects = ()
        recalled_hypotheses = 0
        if not minimum:
            rows, refs = cap.question_observations() if (
                goal.observed_look is None and (goal.review is None or isinstance(goal.review, RouteObstruction))
            ) else ((), ())
            if rows:
                if len(self._think_text(dict(data, observed_objects=rows))) <= max_chars:
                    data["observed_objects"] = rows
                else:
                    # A small relevant subset is preferable to dropping every
                    # direct observation and corresponding inspection handle.
                    ordered = sorted(rows, key=lambda row: (
                        not any(row.get(k) in wanted for k in ("observed_block", "tracked_drop", "nearby_kind")),
                        "ref" not in row,
                    ))
                    included = []
                    for row in ordered:
                        proposed = [*included, row]
                        if len(self._think_text(dict(data, observed_objects=proposed))) <= max_chars:
                            included = proposed
                    if included:
                        data["observed_objects"] = included
                    aliases = {row.get("ref") for row in included}
                    refs = tuple(pair for pair in refs if pair[0] in aliases)
            if refs and p.body_frame is not None:
                # At most two explicit accepted counts; no unobserved item keys.
                counts = [{"subject": row.subject, "count": row.value}
                          for row in p.body_frame.percepts if row.type == "Inventory" and type(row.value) is int
                          and observed_entity_kind(row.subject)]
                counts = sorted(counts, key=lambda row: (row["count"] == 0,row["subject"]))[:2]
                if counts and len(self._think_text(dict(data, observed_inventory=counts))) <= max_chars:
                    data["observed_inventory"] = counts
                    inventory_subjects = tuple(row["subject"] for row in counts)
            block = (goal.observed_block.block.block if goal.observed_block is not None else
                     getattr(goal.observed_look.subject, "block", None) if goal.observed_look is not None else None)
            material = ((block is not None and observed_resource(block) in observed_materials(p.body_frame))
                        or goal.observed_feature is not None and goal.observed_feature.kind == "tree_part"
                        or goal.observed_look is not None
                        and getattr(goal.observed_look.subject, "kind", None) == "tree_part")
            topic = "food" if candidate.missing_target else "material" if material else "view"
            if not will_enabled:
                experience_refs = self._project_l2_experience(data, max_chars, topic)
            scope = attributed_scope(p, cap.motive_scope())
            if scope is not None and p.body_frame is not None:
                # Exact current scope/cell first; at most one knowledge reference
                # actually fits the final input, independent of unrelated runs.
                if not knowledge_refs:
                    subjects = cap.action_recall_subjects()
                    action_memories = cap.memory.action_verification_candidates(scope, subjects)
                    for knowledge in (*action_memories,
                                      *cap.memory.verification_candidates(scope, p.body_frame.observed_objects)):
                        if len(self._think_text(dict(data, retrieved_verification=knowledge))) <= max_chars:
                            data["retrieved_verification"] = knowledge
                            knowledge_refs = (knowledge["record_id"],)
                            break
                # Only actual witnessed CRAFT inputs, resolved through the
                # accepted experience store. No generic symbol/type invention.
                for event in self.state.continuity.recent(include=lambda row: bool(
                    row["payload"].get("material_evidence") or row["payload"].get("classification_evidence")
                )):
                    evidence_id = f'{event["session_id"]}:{event["event_id"]}'
                    offer = cap.memory.classification_offer(evidence_id, scope)
                    if (offer is not None and len(self._think_text(dict(data, classification_offer=offer.view()))) <= max_chars):
                        data["classification_offer"] = offer.view()
                        material_offer = offer
                        break
        revision, presented = 0, []
        if not minimum and not knowledge_refs:
            # Prior compressed understanding is read-only context if there
            # is no currently offered raw knowledge reference. It is not a
            # source of action aliases or permission, or modification rights.
            related_notes = getattr(cap.memory, "related_understanding", None)
            if callable(related_notes):
                pertinent = tuple(probe for probe in available_probes if probe.subject in wanted
                                  or probe.cell is not None and (probe.cell == relevant_cell or route_review
                                     and probe.operation in {"DIG", "PLACE"}))
                for row in related_notes(self.state.understanding.entries, pertinent):
                    new = [*data.get("related_understanding", ()), row]
                    if len(self._think_text(dict(data, related_understanding=new))) <= max_chars:
                        data["related_understanding"] = new
        if knowledge_refs:
            understanding = self.state.understanding
            revision = understanding.revision
            data["understanding"] = []
            for entry in understanding.entries:
                if entry["lenses"] != ["WORLD"] or entry["epistemic_status"] == "OBSERVED":
                    continue
                data["understanding"].append({k: entry[k] for k in ("id", "text", "lenses", "epistemic_status")})
                if len(self._think_text(data)) <= max_chars:
                    presented.append(entry["id"])
                else:
                    data["understanding"].pop()
            if not presented:
                data.pop("understanding")
        if not minimum:
            # Current subject assessment is an interpretation with scope and
            # basis, not a hypothesis source that grants action or truth.
            kind = goal.observed_kind or (goal.observed_look.subject.kind
                    if goal.observed_look is not None and isinstance(goal.observed_look.subject, LookEntity) else None)
            for row in self._appraisal_projection(kind=kind):
                proposed = [*data.get("subject_appraisal", ()), row]
                if len(self._think_text(dict(data, subject_appraisal=proposed))) <= max_chars:
                    data["subject_appraisal"] = proposed
            # Recall only on L2 full compilation, after current actionable
            # aliases have fitted. Recalled language never creates one.
            subject = dict(goal.view())
            if goal.observed_kind is not None:
                subject["observed_nearby_kind"] = goal.observed_kind
            if candidate.missing_target is not None:
                subject["missing_target"] = candidate.missing_target.view()
            for row in cap.memory.retrieve_questions(subject, self_id=p.self_id):
                proposed = [*data.get("retrieved_hypotheses", ()), row]
                if len(self._think_text(dict(data, retrieved_hypotheses=proposed))) <= max_chars:
                    data["retrieved_hypotheses"] = proposed
                    recalled_hypotheses = len(proposed)
        prompt = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        trace.emit("context.question_options", run_id=ref.run_id, request_id=ref.request_id,
                   input_chars=len(prompt), budget_chars=max_chars, minimum=minimum,
                   recent_thought_fitted=bool(data.get("recent_thought")),
                   action_available=len(available_probes), action_eligible=len(probes),
                   action_fitted=len(action_refs),
                   action_budget_misses=len(action_budget_misses-set(dict(action_refs).values())),
                   external_knowledge_available=external_available,
                   external_knowledge_fitted=len(external_knowledge_refs),
                   external_knowledge_linked=sum(row["purpose_link"]["state"] == "PRESENTED_REFERENCE"
                                                 for row in data.get("external_knowledge", ())),
                   external_knowledge_test_linked=sum(bool(row.get("matching_test_refs"))
                                                     for row in data.get("external_knowledge", ())),
                   next_eligible=len(options), next_fitted=len(next_goal_refs),
                   next_budget_misses=len(next_budget_misses-set(dict(next_goal_refs).values())),
                   long_eligible=len(offered_conditions),
                   long_fitted=len(long_goal_refs), long_budget_misses=len(long_budget_misses-set(dict(long_goal_refs).values())))
        return QuestionInput(
            ref, candidate.goal_id, candidate.question_opening, p.body_sequence, prompt,
            data.get("observed_nearby_kind"), goal.observed_feature if intrinsic else None,
            goal.observed_change if intrinsic else None,
            depth=candidate.question_depth, missing_target=candidate.missing_target,
            inspection_refs=refs, observed_look=goal.observed_look, review=goal.review,
            experience_refs=experience_refs, knowledge_refs=knowledge_refs,
            revision=revision, presented_ids=frozenset(presented), material_offer=material_offer,
            inventory_subjects=inventory_subjects, observed_block=goal.observed_block if intrinsic else None,
            next_goal_refs=next_goal_refs, action_refs=action_refs, recalled_hypotheses=recalled_hypotheses,
            long_goal_options=long_goal_refs, long_goal_plan_ids=long_goal_plan_ids,
            long_goal_scope=long_goal_scope, analogy_ref=analogy_ref,
            will_enabled=will_enabled, will_plan_ids=will_plan_ids,
            external_knowledge_refs=external_knowledge_refs,
        )

    def _imagine_data(self, candidate):
        cap = self.capability
        current = self.current_imagine(candidate)
        if current is None:
            return None, None
        goal = cap.goals[current.goal_id]
        values = cap.current()
        return goal, dict(
            profile="THINK_IMAGINE", goal=goal.view(), idle_landmark=goal.idle_landmark.view(),
            current={k: values.get(k) for k in ("health", "hunger", "stationary", "threat")},
            soul=self.state.soul.text, understanding=[],
        )

    def compile_imagine(self, candidate, ref, max_chars, *, minimum=False):
        p = self.capability.perception
        goal, data = self._imagine_data(candidate)
        if goal is None or (ref.self_id, ref.session_id) != (p.self_id, p.session_id):
            return None
        self._require_think_input(data, max_chars)
        understanding = self.state.understanding

        def render():
            return self._think_text(data)

        ids, refs = [], ()
        if not minimum:
            for entry in understanding.entries[:2]:
                data["understanding"].append({
                    k: entry[k] for k in ("id", "text", "lenses", "epistemic_status")
                })
                if len(render()) <= max_chars:
                    ids.append(entry["id"])
                else:
                    data["understanding"].pop()
            landmark = goal.idle_landmark
            material = (landmark.label in self.capability.classified("Material")
                        or landmark.block is not None and observed_resource(landmark.block.block) in _RECIPE_INPUTS)
            topic = "material" if material else "view"
            refs = self._project_l2_experience(data, max_chars, topic)
        return ImagineInput(
            ref, goal.goal_id, goal.sequence, p.body_sequence, render(), goal.idle_landmark,
            understanding.revision, tuple(ids), refs,
        )

    def _dream_subjects(self, *, sleeping=False):
        return (
            entry for entry in self.state.understanding.entries
            if sleeping or {"GENERAL", "RECOVER"}.intersection(entry["goal_tags"])
        )

    def _dream_experiences(self, candidate):
        cap = self.capability
        p = cap.perception
        key = (p.session_id, p.body_epoch, candidate.skill.target)
        if self._dream_experience_cache[0] != key:
            rows = ()
            read = getattr(cap.memory, "dream_candidates", None)
            generation = getattr(self.state, "generation", None)
            # The actual Memory is bound to this Self; lighter unit doubles
            # without a durable generation keep the old Understanding-only path.
            if callable(read) and type(generation) is int:
                try:
                    rows = tuple(read(p.session_id, generation))[:2]
                except sqlite3.Error:
                    logging.warning("DREAM experience projection unavailable")
            self._dream_experience_cache = (key, rows)
        return self._dream_experience_cache[1]

    def _dream_attempted(self, target, active):
        if any(run.get("short_dream_target") == target for run in active):
            return True
        session = self.capability.perception.session_id
        for event in reversed(self.state.continuity.history):
            if event["session_id"] != session:
                break
            detail = event["payload"]
            if (
                event["event_type"] == "RUN_ENDED" and detail["skill_id"] == "DREAM"
                and detail["target"] == target and detail.get("dream_started") is True
            ):
                return True
        return False

    def _dream_data(self, candidate):
        cap = self.capability
        current = cap.dream()
        if current is None or candidate.skill != current.skill:
            return None, None
        sleeping = current.skill.meter == "Sleeping"
        sleep = cap.current_sleep_review() if sleeping else None
        goal = sleep.goal if sleep is not None else cap.goals[current.goal_id]
        pose = "sleeping" if sleeping else "resting"
        current_values = cap.current()
        return sleep, dict(
            profile="DREAM", goal=goal.view(),
            current={key: current_values.get(key) for key in ("health", "stationary", pose)},
            soul=self.state.soul.text, subjects=[],
        )

    @staticmethod
    def _dream_row(entry):
        return {key: entry[key] for key in
                ("id", "text", "lenses", "epistemic_status", "goal_tags", "source")}

    def compile_dream(self, candidate, ref, max_chars, *, minimum=False):
        cap, p = self.capability, self.capability.perception
        sleep, data = self._dream_data(candidate)
        if data is None or (ref.self_id, ref.session_id) != (p.self_id, p.session_id):
            return None
        entries = sorted(
            self._dream_subjects(sleeping=sleep is not None),
            key=lambda e: (e["reviewed_at"] is not None, e["reviewed_at"] or e["updated_at"], e["id"]),
        )
        experiences = self._dream_experiences(candidate)
        if not entries and not experiences:
            return None

        # The original two-item budget applies to the combined review, not
        # two new experiences in addition to two old notes. Give one unreviewed
        # experience precedence, then combine it with an existing understanding
        # if it fits. No new cognition level or periodic inference.
        raw_rows = [("experience", e) for e in experiences]
        rows = raw_rows[:1] + [("subject", e) for e in entries] + raw_rows[1:]
        if minimum:
            # A compact retry selects the shortest eligible source rather than
            # preserving an oversized first note. All refs bind to the final input.
            def size(row):
                kind, item = row
                view = (dict(data, subjects=[self._dream_row(item)]) if kind == "subject"
                        else dict(data, experiences={"exp:1": item.view()}))
                return len(self._think_text(view))
            rows.sort(key=size)
        refs = ()
        limit = 1 if minimum else 2
        for kind, item in rows:
            if kind == "subject":
                data["subjects"].append(self._dream_row(item))
                if len(self._think_text(data)) > max_chars:
                    data["subjects"].pop()
            else:
                alias = f"exp:{len(refs)+1}"
                proposed = (*refs, (alias, item))
                projected = {key: value.view() for key, value in proposed}
                if len(self._think_text(dict(data, experiences=projected))) <= max_chars:
                    data["experiences"] = projected
                    refs = proposed
            if len(data["subjects"]) + len(refs) == limit:
                break
        if not data["subjects"] and not refs:
            raise ThinkInputBudget
        return DreamInput(
            ref, sleep.opening_sequence if sleep is not None else cap.rest_opening,
            p.body_sequence, self.state.understanding.revision,
            frozenset(e["id"] for e in data["subjects"]), self._think_text(data),
            experience_refs=refs,
        )

    def _live_activity(self):
        p = self.capability.perception
        if not (self.parallel_interface and self.disclosure is not None
                and self.disclosure.live_activity and p.interface_ready):
            return None
        if not p.body_available:
            return SharedLiveActivity(False)
        # Exact live samples only, not stale meters, targets, private intent,
        # coordinates or a second state store.
        observed = []
        for meter in LIVE_METERS:
            sample = p.get(meter)
            if sample.frame is p.body_frame and sample.state.value is not None:
                observed.append((meter, sample.state.value))
        pending = tuple(op for op in self.stream_activities() if op in self.capability.operations)
        return SharedLiveActivity(True, tuple(observed), pending)

    def _shared_current(self, live_activity=None):
        p = self.capability.perception
        result = {"audience": "SHARED", "interface_ready": p.get("InterfaceReady").state.value}
        if live_activity is not None:
            result["live_activity"] = live_activity.view()
        return result

    def _reply_data(self, binding, *, talk_prior=(), talk_remaining=None, live_activity=None):
        if self.disclosure is not None:
            data = dict(profile="THINK_REPLY", speech=current_speech_view(binding) if binding.talk is not None else binding.speech.text,
                        current=self._shared_current(live_activity), soul=self.state.soul.text,
                        dialogue_scope=dialogue_scope(binding.speech),
                        understanding=[], shared_knowledge=[], shared_experience=[])
            if self.chat_expressions:
                data["available_expressions"] = list(self.chat_expressions)
            if binding.talk is not None:
                data["talk"] = talk_view(binding.talk, talk_prior, talk_remaining or 1)
                data["perspective"] = talk_perspective(binding.talk, binding.speech.speaker)
                if self._talk_recall_available(binding):
                    kinds = self._talk_recall_kinds(binding)
                    data["recall"] = dict(available=True,kinds=list(kinds),
                        level_filter="EXPERIENCE" in kinds and self.disclosure.experience_context,
                        kind=None,status="NOT_REQUESTED")
            return data
        return dict(
            profile="THINK_REPLY",
            speech=binding.speech.text,
            current={k: v for k, v in self.capability.current(include_creation_offers=False).items()
                     if k != "dig_grants"},
            soul=self.state.soul.text,
            understanding=[],
        )

    def _talk_recall_kinds(self, binding):
        grant = self.disclosure
        if binding.talk is None or grant is None:
            return ()
        return tuple(kind for kind,refs in (("EXPERIENCE",grant.experience_refs),
                    ("KNOWLEDGE",grant.knowledge_refs),("UNDERSTANDING",grant.understanding_refs),
                    ("WILL",grant.will_refs)) if refs)

    def _talk_recall_available(self, binding):
        return bool(self._talk_recall_kinds(binding))

    def _state_recall_candidates(self, grant, kind):
        if kind == "UNDERSTANDING":
            refs = dict(grant.understanding_refs)
            for row in self.state.understanding.entries:
                projection = {key:row[key] for key in ("id","text","lenses","epistemic_status")}
                if refs.get(row["id"]) != grant_digest(projection):
                    continue
                fact = SharedRecallFact("UNDERSTANDING",row["text"],row["epistemic_status"],
                                        "CURRENT","Understanding",lenses=tuple(row["lenses"]))
                yield RecallCandidate(kind, fact.view(), tuple(row["lenses"]),
                                      (row["text"], *row["lenses"]), identity=(row["id"],))
        elif kind == "WILL":
            refs = dict(grant.will_refs)
            for row in self.state.long_goals.view():
                projection = {key:row[key] for key in ("plan_id","purpose")}
                if (not row.get("will_mode") or row["state"] == "COMPLETED"
                        or refs.get(row["plan_id"]) != grant_digest(projection)):
                    continue
                fact = SharedRecallFact("WILL",row["purpose"],"ACCEPTED_PURPOSE","CURRENT","Will")
                yield RecallCandidate(kind, fact.view(), ("PURPOSE",), (row["purpose"],),
                                      identity=(row["plan_id"],))

    @staticmethod
    def _append_recall_projection(row, observations, facts):
        try:
            if row["kind"] == "EXPERIENCE":
                observations.append(SharedObservation.from_projection(f"exp:{len(observations)+1}",row))
            elif row["kind"] == "KNOWLEDGE":
                facts.append(SharedRecallFact("KNOWLEDGE",row["text"],row["epistemic_status"],
                    row["temporal_scope"],row["source"],topic=row["topic"],subjects=tuple(row["subjects"]),
                    world=row.get("observed_level",row.get("domain")),condition=row.get("condition") or None,
                    verification=row["verification"],remembered_at=row.get("remembered_at"),
                    retrieval_basis=row.get("retrieval_basis")))
            elif row["kind"] in ("UNDERSTANDING", "WILL"):
                facts.append(SharedRecallFact(row["kind"],row["text"],row["epistemic_status"],
                    row["temporal_scope"],row["source"],lenses=tuple(row.get("lenses", ())),
                    retrieval_basis=row.get("retrieval_basis")))
        except (KeyError,TypeError,ValueError):
            pass

    def prepare_semantic_recall(self, encoder):
        """Prepare the exact session grant before L1 ever needs to speak."""
        grant = self.disclosure
        if grant is None:
            return 0
        grant.validate(self.state)
        db = self.capability.memory
        rows = db.recall_shared_candidates(grant, session_id=self.capability.perception.session_id)
        rows += tuple(row for kind in ("UNDERSTANDING", "WILL")
                      for row in self._state_recall_candidates(grant, kind))
        return db.prepare_semantic_recall(rows, encoder, session_id=self.capability.perception.session_id,
                                          generation=getattr(self.state,"generation",None))

    def _related_talk_snapshot(self, binding):
        kinds = self._talk_recall_kinds(binding)
        if not kinds:
            return None
        grant = self.disclosure
        if binding.session_id != self.capability.perception.session_id:
            raise ValueError("inactive TALK recall")
        grant.validate(self.state)
        terms, previous = talk_search_terms(binding, self.state.continuity.history)
        if not terms:
            return TalkRecall("RELATED", binding=binding, disclosure=grant)
        memory = self.capability.memory
        recall = getattr(memory,"recall_shared_candidates",None)
        if not callable(recall) and any(kind in kinds for kind in ("EXPERIENCE", "KNOWLEDGE")):
            return TalkRecall("RELATED", binding=binding, disclosure=grant, unavailable=True)
        try:
            rows = tuple(recall(grant,session_id=binding.session_id)) if callable(recall) else ()
        except sqlite3.Error:
            return TalkRecall("RELATED", binding=binding, disclosure=grant, unavailable=True)
        rows += tuple(row for kind in ("UNDERSTANDING","WILL") if kind in kinds
                      for row in self._state_recall_candidates(grant, kind))
        speech = binding.speech.text
        topic = binding.talk.topic.terms
        query = " ".join((speech, *(term for term in topic if term not in speech)))[:512]
        semantic = (memory.semantic_recall if getattr(memory,"semantic_recall_ready",False) else None)
        return rows, terms, previous, speech, query, semantic, grant

    def _rank_related_talk(self, binding, snapshot):
        if snapshot is None or isinstance(snapshot,TalkRecall):
            return snapshot
        rows, terms, previous, speech, query, semantic, grant = snapshot
        observations, facts = [], []
        for candidate in related_candidates(rows, terms, previous, limit=MAX_SHARED_OBSERVATIONS,
                                            source_text=speech, semantic=semantic, semantic_text=query):
            self._append_recall_projection(candidate.projection, observations, facts)
        return TalkRecall("RELATED",tuple(observations),tuple(facts),binding,grant)

    def retrieve_related_talk(self, binding):
        """Synchronous diagnostic entry; ordinary TALK uses the async form."""
        return self._rank_related_talk(binding, self._related_talk_snapshot(binding))

    async def retrieve_related_talk_async(self, binding):
        # The owning loop snapshots authorized projections and State first.
        # Pure ranking/embedding can run on CPU without stalling Perception;
        # Execution revalidates the live TALK binding before dispatch.
        snapshot = self._related_talk_snapshot(binding)
        if isinstance(snapshot,tuple) and snapshot[5] is not None:
            work = asyncio.create_task(asyncio.to_thread(self._rank_related_talk, binding, snapshot))
            try:
                return await asyncio.shield(work)
            except asyncio.CancelledError:
                await work
                raise
        return self._rank_related_talk(binding,snapshot)

    def retrieve_talk(self, binding, query):
        """Explicit typed lookup retained for diagnostics; not a normal TALK decision."""
        grant = self.disclosure
        if (type(query) is not RecallQuery or query.kind not in self._talk_recall_kinds(binding)
                or binding.session_id != self.capability.perception.session_id):
            raise ValueError("inactive TALK recall")
        grant.validate(self.state)
        observations, facts = [], []
        if query.kind in ("EXPERIENCE", "KNOWLEDGE"):
            recall = getattr(self.capability.memory,"recall_shared",None)
            for row in recall(query,grant,session_id=binding.session_id) if callable(recall) else ():
                if row.get("kind") == query.kind:
                    self._append_recall_projection(row, observations, facts)
        else:
            for candidate in self._state_recall_candidates(grant, query.kind):
                if candidate.matches(query):
                    self._append_recall_projection(candidate.projection, observations, facts)
                    if len(facts) >= MAX_SHARED_OBSERVATIONS:
                        break
        return TalkRecall(query.kind,tuple(observations[:MAX_SHARED_OBSERVATIONS]),
                          tuple(facts[:MAX_SHARED_OBSERVATIONS]))

    @staticmethod
    def _think_text(data):
        return json.dumps(data, ensure_ascii=False, separators=(",", ":"))

    def _require_think_input(self, data, max_chars):
        if len(self._think_text(data)) > max_chars:
            raise ThinkInputBudget

    def _required_think(self, candidate, binding=None):
        if candidate.speech is not None:
            return self._reply_data(candidate.speech)
        if candidate.question_opening is not None:
            return self._question_data(candidate, binding)[1]
        if candidate.skill.skill_id == "IMAGINE":
            return self._imagine_data(candidate)[1]
        if candidate.skill.skill_id == "DREAM":
            sleep, data = self._dream_data(candidate)
            if data is None:
                return None
            subject_inputs = (dict(data, subjects=[self._dream_row(row)])
                              for row in self._dream_subjects(sleeping=sleep is not None))
            experience_inputs = (dict(data, experiences={"exp:1": item.view()})
                                 for item in self._dream_experiences(candidate))
            # At least one real understanding or historical experience must
            # fit. Choose the shortest witness only for admission estimation.
            return min((*subject_inputs, *experience_inputs),
                       key=lambda row: len(self._think_text(row)), default=None)
        return None

    @staticmethod
    def think_slot(candidate):
        return candidate.skill.skill_id, candidate.goal_id, candidate.question_depth

    @staticmethod
    def think_opening(candidate):
        return (candidate.skill.target, candidate.question_opening,
                candidate.speech.speech.sequence if candidate.speech is not None else None)

    def think_rejection(self, candidate, *, binding=None, data=None):
        if data is None:
            data = self._required_think(candidate, binding)
        if data is None:
            return None
        current = data["current"]
        stable = dict(data, current={
            k: v for k, v in current.items()
            if k not in {"step_target", "hostile_since", "look_target", "gather_refs", "dig_grants"}
        })
        # A new wait/control token is not a new premise. Never retain speech
        # text or a compiled optional context in rejection records.
        cap = self.capability
        revision = (self.state.understanding.revision
                    if candidate.question_opening is None else None)
        return (cap.perception.body_epoch, cap.motive_scope(), self.think_opening(candidate),
                self._candidate_think_limit(candidate, data), cap.question_budget, revision,
                sha256(self._think_text(stable).encode()).digest())

    def reject_adapter_input(self, candidate, rejection):
        """Remember only an unchanged, definitely unsubmitted input premise."""
        if rejection is not None:
            self._adapter_input_rejections[self.think_slot(candidate)] = rejection

    @staticmethod
    def structured_question_data(data):
        return bool(data and (data.get("will_enabled") or data.get("will_plan_ids")))

    def _candidate_think_limit(self, candidate, data=None):
        if candidate.skill.skill_id != "QUESTION":
            return self.think_input_limit()
        if data is None:
            data = self._required_think(candidate)
        return (self.structured_question_input_limit() if self.structured_question_data(data)
                else self.question_input_limit())

    def think_input_fits(self, candidate):
        data = self._required_think(candidate)
        if data is None or len(self._think_text(data)) > self._candidate_think_limit(candidate, data):
            return False
        prior = self._adapter_input_rejections.get(self.think_slot(candidate))
        return prior is None or prior != self.think_rejection(candidate, data=data)

    def compile_reply(self, binding, ref, max_chars, *, minimum=False, talk_prior=(), talk_remaining=None,
                      talk_recall=None):
        understanding = self.state.understanding
        if self.parallel_interface and (binding.speech.route != self.capability.perception.interface_route
                or not self.capability.perception.interface_ready):
            return None
        live_activity = self._live_activity() if binding.talk is not None else None
        data = self._reply_data(binding, talk_prior=talk_prior, talk_remaining=talk_remaining,
                                live_activity=live_activity)

        if talk_recall is not None and (type(talk_recall) is not TalkRecall
                or not self._talk_recall_available(binding)
                or talk_recall.kind == "RELATED" and (
                    talk_recall.binding != binding or talk_recall.disclosure != self.disclosure)):
            raise ValueError("invalid TALK recall context")
        recall_kinds = self._talk_recall_kinds(binding) if talk_recall is None else ()
        recall_available = bool(recall_kinds)
        recall_level_filter = "EXPERIENCE" in recall_kinds and self.disclosure.experience_context
        recall_kind = talk_recall.kind if talk_recall is not None else None
        recall_status = ("NOT_REQUESTED" if recall_available else None if talk_recall is None else
                         "UNAVAILABLE" if talk_recall.unavailable else
                         "OMITTED" if (talk_recall.observations or talk_recall.facts) else "NO_MATCH")
        if recall_status is not None:
            data["recall"] = dict(available=recall_available,kinds=list(recall_kinds),
                                  level_filter=recall_level_filter,kind=recall_kind,status=recall_status)
        self._require_think_input(data, max_chars)

        def render():
            return self._think_text(data)

        included = set()
        if self.disclosure is not None:
            observations = []
            recall_facts = []
            relationship = None
            dialogue = []
            quote = None
            facts = []
            claim_enabled = read_enabled = False
            if not minimum:
                # A selected recall result is the requested evidence, not an
                # unsolicited backlog. Reserve it before optional dialogue.
                if talk_recall is not None:
                    for row in talk_recall.observations:
                        obs = replace(row,ref=f"exp:{len(observations)+1}")
                        data["shared_experience"].append(obs.view())
                        data["recall"]["status"]="MATCHED"
                        if len(render()) > max_chars:
                            data["shared_experience"].pop()
                            data["recall"]["status"]="MATCHED" if observations or recall_facts else recall_status
                            continue
                        observations.append(obs)
                    for row in talk_recall.facts:
                        layer={"KNOWLEDGE":"shared_knowledge","UNDERSTANDING":"understanding","WILL":"will"}[row.kind]
                        data.setdefault(layer,[]).append(row.view())
                        data["recall"]["status"]="MATCHED"
                        if len(render()) > max_chars:
                            data[layer].pop()
                            if layer=="will" and not data[layer]:
                                del data[layer]
                            data["recall"]["status"]="MATCHED" if observations or recall_facts else recall_status
                            continue
                        recall_facts.append(row)
                    recall_status=data["recall"]["status"]
                def include_dialogue():
                    for row in reversed(recent_dialogue(binding,self.state.continuity.history)):
                        dialogue.insert(0,row)
                        data["recent_dialogue"] = [item.recent_view() if binding.talk is not None else item.view() for item in dialogue]
                        if len(render()) > max_chars:
                            dialogue.pop(0)
                            if dialogue:
                                data["recent_dialogue"] = [item.recent_view() if binding.talk is not None else item.view() for item in dialogue]
                            else:
                                data.pop("recent_dialogue")
                            break
                if binding.talk is None:
                    include_dialogue()
                source_event = accepted_dialogue_input(binding, self.state.continuity.history)
                scope = self.disclosure.relationship_scope
                read_enabled = bool(source_event is not None and scope is not None
                                    and self.disclosure.self_id == self.state.self_id
                                    and scope == binding.speech.route
                                    and source_event["payload"].get("relationship") is True)
                # The same exact accepted source keeps its earlier authorized
                # viewer facts during continuation. Only the first segment may
                # propose a new self-report.
                claim_enabled = read_enabled and not talk_prior
                retrieve = getattr(self.capability.memory, "dialogue_facts", None)
                if read_enabled and callable(retrieve):
                    for fact in retrieve(binding, disclosure=self.disclosure, limit=4):
                        facts.append(fact)
                        data["viewer_facts"] = [item.recent_view() if binding.talk is not None else item.view() for item in facts]
                        if len(render()) > max_chars:
                            facts.pop()
                            if facts:
                                data["viewer_facts"] = [item.recent_view() if binding.talk is not None else item.view() for item in facts]
                            else:
                                data.pop("viewer_facts")
                            break
                # Explicit Body-correlated reply reference only. No replay of
                # arbitrary earlier dialogue or keyword-selected raw quotes.
                if binding.talk is not None:
                    quote = correlated_dialogue_quote(binding,self.state.continuity.history)
                    if quote is not None:
                        data["dialogue_evidence"] = quote.view()
                        if len(render()) > max_chars:
                            data.pop("dialogue_evidence")
                            quote = None
                if binding.talk is not None:
                    include_dialogue()
                if binding.talk is None:
                    # The legacy non-AUTOMATIC REPLY keeps its historical wire.
                    for experience in self.capability.memory.disclosed_experiences(
                        self.disclosure.experience_refs, session_id=binding.session_id,
                    ):
                        try:
                            observation = SharedObservation.from_projection(f"exp:{len(observations)+1}", experience)
                        except (ValueError, TypeError, KeyError):
                            continue
                        data["shared_experience"].append(observation.view())
                        if len(render()) > max_chars:
                            data["shared_experience"].pop()
                        else:
                            observations.append(observation)
                relationship = self.capability.memory.relationship(
                    binding, disclosure=self.disclosure, recent=self.state.continuity.history,
                )
                if relationship is not None:
                    data["relationship"] = relationship.view()
                    if len(render()) > max_chars:
                        data.pop("relationship")
                        relationship = None
            return ReplyInput(ref, binding, render(), understanding.revision, frozenset(),
                              shared_context=True, shared_observations=tuple(observations),
                              shared_relationship=relationship, chat_expressions=self.chat_expressions,
                              recent_dialogue=tuple(dialogue), viewer_facts=tuple(facts), dialogue_quote=quote,
                              dialogue_claim_enabled=claim_enabled,
                              dialogue_read_enabled=read_enabled and binding.talk is not None,
                              talk_prior=talk_prior, talk_remaining=talk_remaining,
                              recall_available=recall_available, recall_kinds=recall_kinds,
                              recall_level_filter=recall_level_filter, recall_kind=recall_kind,
                              recall_status=recall_status, recall_facts=tuple(recall_facts),
                              live_activity=live_activity)
        if not minimum:
            for entry in sorted(understanding.entries, key=lambda e: "GENERAL" not in e["goal_tags"]):
                item = {
                    "id": entry["id"],
                    "text": entry["text"],
                    "lenses": entry["lenses"],
                    "epistemic_status": entry["epistemic_status"],
                }
                data["understanding"].append(item)
                if len(render()) > max_chars:
                    data["understanding"].pop()
                    continue
                included.add(item["id"])
        return ReplyInput(ref, binding, render(), understanding.revision, frozenset(included))

    @staticmethod
    def think_has_optional(request):
        # Check the actual rejected payload, not a later observation or local
        # estimate. An already minimal input must not be sent through preparation again.
        data = json.loads(request.prompt)
        return bool(
            data.get("understanding") or data.get("shared_experience") or data.get("shared_knowledge") or data.get("will") or data.get("relationship")
            or data.get("recent_dialogue") or data.get("viewer_facts") or data.get("dialogue_evidence")
            or getattr(request, "dialogue_claim_enabled", False)
            or data.get("observed_objects")
            or data.get("recent_experience") or data.get("retrieved_experience")
            or data.get("retrieved_verification") or data.get("recent_thought") or data.get("classification_offer") or data.get("observed_inventory")
            or data.get("action_options") or data.get("retrieved_hypotheses") or data.get("external_knowledge")
            or len(data.get("subjects", ())) + len(data.get("experiences", ())) > 1
        )

    def _subject_move_requalified(self, last, skill):
        """A new positive Body offer can renew a definitely unissued MOVE once.

        Reissuing a token alone is not changed material evidence. A second
        refusal of the same qualified route waits for a different premise;
        actual failures and unknown effects do not enter this path.
        """
        witness = subject_move_witness(self.capability, skill.target)
        previous = last.get("move_attempt")
        if not witness or not previous:
            return False
        basis, old_basis = witness["basis"], previous["basis"]
        if (basis[:6] != old_basis[:6]
                or witness["observed"] <= last["after_sequence"]
                or witness["observed"] <= previous["observed"]):
            return False
        # New Native first-edge proof, not a target-coordinate update,
        # qualifies a physically different attempt. Legacy fixtures without
        # route information retain their older same-incarnation behavior.
        route, old_route = witness.get("route_key"), previous.get("route_key")
        typed = valid_route_key(route) and valid_route_key(old_route)
        if (route != old_route if typed else basis != old_basis):
            return True
        def same_move(event):
            row = event["payload"]
            return (event["session_id"] == self.capability.perception.session_id
                    and row["before_sequence"] >= self.capability.perception.body_since
                    and row["skill_id"] == "MOVE" and row["target"] == skill.target
                    and "parent_run_id" not in row)
        # Bounded Continuity is the only history. Two consecutive refusals
        # of this premise suppress another token-only retry; an intervening
        # success or a substantially different route is not the same episode.
        history = self.state.continuity.recent(2, include=same_move)
        if len(history) < 2:
            return bool(history)
        prior = history[1]["payload"]
        old = prior.get("move_attempt") or {}
        return ((prior["outcome"], prior["reason"]) != (None, "STALE_TARGET")
                or (old.get("route_key") != route if typed else old.get("basis") != basis))

    def _preflight_requalified(self, last, skill):
        # A confirmed STALE_TARGET is before any reservation/write. Re-entry
        # requires a newer positive witness for the same operation and target.
        if not last or (last["outcome"], last["reason"]) != (None, "STALE_TARGET"):
            return False
        if skill.operation == "MOVE" and skill.target.startswith("subject:"):
            return self._subject_move_requalified(last, skill)
        if last["after_sequence"] <= last["before_sequence"]:
            return False
        cap = self.capability
        p = cap.perception
        frame = p.body_frame
        if frame is None or frame.sequence <= last["after_sequence"]:
            return False
        before, after = last["before"], last["after"]
        operation = skill.operation
        if operation == "EAT":
            # The selected food can go away before the adapter reserves it.
            # A true zero, not an unread inventory, witnessed that revocation.
            food = last.get("bound_target", skill.target)
            if cap.memory.classify(food) != "Food" or not before.get(food) or after.get(food) != 0:
                return False
            inventory = p.get("Inventory", food)
            return (inventory.frame is frame and bool(inventory.state.value)
                    and any(choice.target == food for choice in cap.foods()))
        if operation not in CREATE_GOALS:
            # The caller already holds an ordinary, currently qualified
            # exact candidate. Reuse the same operation-specific premise
            # as the repeat guard: a verified no-effect refusal followed
            # by a material prerequisite change and fresh qualification
            # is not a replay. A sequence change alone is not sufficient.
            prior = premise(skill.skill_id, before, skill.target)
            revoked = premise(skill.skill_id, after, skill.target)
            qualified = premise(skill.skill_id, cap.current(include_episode=True), skill.target)
            return prior != revoked and qualified != revoked
        # PLACE's target includes the exact world, epoch and cell.
        meter, qualified, revoked = (
            ("craft_ready", 1, 0) if operation == "CRAFT" else ("place_site", skill.target, None)
        )
        offers_key = "creation_recipes" if operation == "CRAFT" else "creation_sites"
        if offers_key in before and offers_key in after:
            # Only disappearance of this exact recipe/cell, followed by a
            # freshly qualified target, can reopen a known refusal.
            return (skill.target in before[offers_key] and skill.target not in after[offers_key]
                    and skill.target in creation_targets(p, operation))
        return (before.get(meter) == qualified and meter in after and after[meter] == revoked
                and skill.target in creation_targets(p, operation))

    def _subject_route_denial(self, skill, witness):
        """The same refused first-edge proof does not become new on target movement.

        Use the existing bounded causal ledger, filtered by physical subject
        and scope before limiting the result. Do not use presentation Recent.
        A positively successful intervening effect permits a new episode.
        """
        p = self.capability.perception
        def matches(event):
            row = event["payload"]
            if (event["session_id"] != p.session_id or row["before_sequence"] < p.body_since
                    or row["skill_id"] != "MOVE" or row["target"] != skill.target
                    or "automatic_last_child_reason" in row):
                return False  # Prefer concrete child/independent effects over wrapper records.
            if row["outcome"] == "SUCCESS":
                return True
            old = row.get("move_attempt")
            if (row["outcome"] is not None or row["reason"] not in ROUTE_START_REFUSALS
                    or old is None or old.get("basis", ())[:6] != witness["basis"][:6]
                    or old.get("route_key") != witness["route_key"]):
                return False
            # Unknown route refusal is not a physical failure. Only a
            # newer, positively witnessed related requalification can make
            # that same physical proof worth another attempt.
            if row["reason"] in {"ROUTE_UNCONFIRMED", "ROUTE_UNKNOWN"}:
                after = row.get("after_sequence")
                if (type(after) is int and ((witness.get("route_observation_epoch") or 0) > after
                        or (witness.get("subject_observation_epoch") or 0) > after
                        or old.get("subject_source") == "look" and witness.get("subject_source") == "nearby")):
                    return False
            if row["reason"] in SUBJECT_START_REFUSALS and (
                    (row["reason"] in {"SUBJECT_OBSERVATION_MISSING", "SUBJECT_OBSERVATION_EXPIRED"}
                     and old.get("subject_source") == "look" and witness.get("subject_source") == "nearby")
                    or (witness.get("subject_observation_epoch") or 0) > (old.get("subject_observation_epoch") or 0)):
                return False
            return True

        history = self.state.continuity.recent(1, include=matches)
        if not history or history[0]["payload"]["outcome"] == "SUCCESS":
            return None
        return history[0]["payload"]

    def _excluded_repeat(self, candidate, current, recent):
        if (
            candidate.speech is not None or candidate.question_opening is not None
            or candidate.skill.skill_id in ("DREAM", "IMAGINE")
        ):
            return None
        p = self.capability.perception
        skill = candidate.skill
        route_witness = (subject_move_witness(self.capability, skill.target)
                         if skill.operation == "MOVE" and skill.target.startswith("subject:") else None)
        if route_witness is not None and valid_route_key(route_witness.get("route_key")):
            denied = self._subject_route_denial(skill, route_witness)
            if denied is not None:
                return denied
        def same_skill(event):
            value = event["payload"]
            return (
                event["session_id"] == p.session_id and value["before_sequence"] >= p.body_since
                and value["skill_id"] == skill.skill_id and value["target"] == skill.target
                and value["reason"] != "PICK_DEFERRED"
            )

        def latest_matching(goal_id=None):
            # The L1 Recent output limit is not the expiry of a witnessed
            # recovery result. Read only the newest applicable, same-body event.
            return next((
                event["payload"] for event in self.state.continuity.recent(
                    1, include=lambda e: same_skill(e) and (
                        goal_id is None or e["payload"].get("goal_id") == goal_id
                    ),
                )
            ), None)

        last = (
            latest_matching() if skill.skill_id in ("REST", "DIG") else
            next((event["payload"] for event in recent if same_skill(event)), None)
        )
        if (skill.skill_id == "DIG" and last is not None and last["outcome"] is None
                and last["reason"] in ("STALE_TARGET", "STALE_BINDING")
                and (renewal := self.capability.dig_observation_epoch(skill.target)) is not None
                and renewal > last["after_sequence"]):
            return None
        if (candidate.move_intent is not None and last is not None and last["outcome"] is None
                and last["reason"].startswith("MOVE_INTENT_")):
            # The terminal is a failed read-only requalification, not an
            # issued MOVE. Capability already checked this exact current
            # UNKNOWN binding's observation-scoped retry judgement. Applying
            # the generic physical MOVE's unchanged return-margin veto here
            # would turn weakened uncertainty into an indefinite exclusion.
            return None
        if (skill.skill_id == "REST" and last is not None
                and (last["outcome"], last["reason"]) == ("SUCCESS", "RESTED_NO_RECOVERY")):
            # The latest confirmed pause supersedes older physical failures.
            if candidate.goal_id != RECOVERY_GOAL:
                return None
            if last.get("goal_id") != RECOVERY_GOAL:
                # A successful fatigue pause may leave the previous recovery
                # trial relevant, but cannot revive a prior physical failure.
                last = latest_matching(RECOVERY_GOAL)
                if (last is None
                        or (last["outcome"], last["reason"]) != ("SUCCESS", "RESTED_NO_RECOVERY")):
                    return None
        if (last is not None and last["outcome"] is None and last["reason"] in ROUTE_START_REFUSALS
                and route_witness is not None and valid_route_key(route_witness.get("route_key"))
                and valid_route_key((last.get("move_attempt") or {}).get("route_key"))):
            # A different current certified physical proof (or an intervening
            # observed successful MOVE) is the fresh opportunity. Do not let
            # the older broad return-margin premise override that distinction.
            return None
        if self._preflight_requalified(last, skill):
            return None
        if (last is not None and candidate.hunt_subject is not None
                and (last["outcome"], last["reason"]) == (None, "AUTOMATIC_REAPPRAISAL")
                and last.get("automatic_hunt_scope") == candidate.hunt_scope
                and last.get("combat_reappraisal") is not None
                and (last.get("automatic_last_child_outcome"), last.get("automatic_last_child_reason")) in {
                    ("SUCCESS", "OBSERVED_HIT"), ("SUCCESS", "DESTINATION_ARRIVED"),
                    (None, "STALE_BINDING"), (None, "STALE_TARGET"),
                }):
            # A positively settled/definitely unissued child and an
            # appraisal-related parent closure are not a failed attempt. This same-scope
            # candidate still passed ordinary current qualification. Allow L1
            # to decide again; this exemption never schedules a new SELECT.
            return None
        if (last is not None and candidate.hunt_subject is not None
                and skill.operation == "ATTACK"
                and (last["outcome"], last["reason"]) == (None, "AUTOMATIC_CHILD_ENDED")
                and last.get("automatic_last_child_reason") == "STALE_TARGET"
                and last.get("automatic_last_child_outcome") is None
                and last.get("automatic_hunt_scope") == candidate.hunt_scope):
            # Parent closure records an intention, not another effect. Its
            # earlier verified hits stand; only its exact last, unissued child
            # may establish lost-then-renewed qualification for a new L1 choice.
            child = next((event["payload"] for event in self.state.continuity.recent(
                1, include=lambda event: same_skill(event)
                and event["payload"].get("parent_run_id") == last["run_id"]
            )), None)
            if child is not None and (child["outcome"], child["reason"]) == (None, "STALE_TARGET"):
                before, after = child["before"], child["after"]
                def offered(view):
                    return any(ref == skill.target for _, ref in view.get("attack_offers", ()))
                revoked = (child.get("native_evidence") or {}).get("attack_refused_sequence")
                # Ordinary mock/old adapters may report the same transition
                # via the child's before/after frames. Unknown readiness is
                # not a witnessed revocation. No new state or timer.
                if not (type(revoked) is int and child["before_sequence"] < revoked <= child["after_sequence"]):
                    revoked = (child["after_sequence"] if after.get("nearby_ready") == 1
                               and not offered(after) and child["after_sequence"] > child["before_sequence"] else None)
                if (offered(before) and revoked is not None and p.body_sequence > revoked
                        and offered(current)):
                    return None
        return last if repeat_blocked(last, skill, current) else None

    def _has_ordinary_work(self, basis, bound):
        if not basis[0]:
            return False
        active = tuple(self.active())
        recent = self.state.continuity.recent()
        current = None
        for candidate in bound:
            if self._blocked_reason(candidate.skill.operation) is not None or active_target(active, candidate.skill):
                return True  # Pending work is not idle.
            if current is None:
                current = self.capability.current(include_episode=True)
            last = self._excluded_repeat(candidate, current, recent)
            if (last is not None and last["outcome"] == "UNKNOWN"
                    and last["reason"] != "EFFECT_AUTHORITY_RELEASED"):
                return True  # A genuinely unconfirmed writer is not a clean release.
            # A certified retired physical operation remains UNKNOWN and its
            # own retry remains excluded. It is not active or pending work:
            # unrelated independently admissible options may still compete.
        if current is None:
            return False
        # Explicit ordinary-only basis: use normal ranking and exclusions
        # without asking Capability to reconsider exploration recursively.
        options, _ = self._options(current, None, recent, active, basis=basis)
        return any(not self.capability.idle_deferred(c) for c in options.values())

    def has_replacement(self, stale, *, goal_id=None):
        cap = self.capability
        options, _ = self._options(
            cap.current(include_episode=True), None, self.state.continuity.recent(), tuple(self.active()),
            retry_from=stale,
        )
        return any(goal_id is None or option.goal_id == goal_id for option in options.values())

    def _ranked_option_goals(self, options, basis):
        available = {candidate.goal_id for candidate in options}
        return tuple(goal.goal_id for goal in self.capability.ranked_goals(
            (goal for goal in basis[0] if goal.goal_id in available), candidates=options
        ))

    def _options(self, current, pick, recent, active, *, basis=None, retry_from=None, goal_limit=2,
                 exclusions=None, respect_defer=False, observe_defer=False):
        cap = self.capability
        options = {}
        extracted = []

        def reject(candidate, reason):
            if exclusions is not None:
                exclusions.append({"skill_id": candidate.skill.skill_id, "target": candidate.skill.target,
                                   "goal_id": candidate.goal_id, "reason": reason})

        temporarily_screened = []

        def prepare_interrupt(candidate):
            if pick is None:
                target = cap.interruption_target(candidate)
                if target is not None:
                    candidate = replace(candidate, interruption_target=target,
                                        resuming=cap.resume.match(target, cap.perception.body_sequence, True))
            return candidate

        def eligible(candidates):
            for candidate in candidates:
                # The shared E0 interface only exposes the ordinary bound
                # conversation. Private THINK profiles are not compiled into
                # a shared request; a viewer cannot enable those profiles.
                if self.shared_only and (
                    candidate.speech is None or candidate.skill.operation != "CHAT"
                ):
                    reject(candidate, "PRIVATE_CONTEXT")
                    continue
                extracted.append(candidate.view())
                skill = candidate.skill
                gate = self._blocked_reason(skill.operation)
                occupied = active_target(active, skill)
                reason = (
                    gate if gate is not None else
                    "ACTIVE_TARGET" if occupied else
                    "SAME_RETRY_TARGET" if retry_from is not None
                    and candidate.same_retry_target(retry_from) else None
                )
                if reason is not None:
                    reject(candidate, reason)
                    if gate is not None or occupied:
                        # A local owner reservation is not an observed loss of
                        # this binding. Keep its exact previous DEFER if any.
                        temporarily_screened.append(prepare_interrupt(candidate))
                    continue
                if (candidate.speech is not None or skill.operation == "THINK") and not (
                    self.think_input_fits(candidate)
                ):
                    # A known input refusal is not retirement of the motive.
                    reject(candidate, "THINK_INPUT_NOT_FIT")
                    continue
                yield candidate

        if pick is not None:
            candidates = (Candidate(s, pick.goal_id, 0) for s in cap.foods())
        else:
            if basis is None:
                basis = cap.decision_basis()
            candidates = cap.candidates(goal_limit=None, basis=basis, all_motives=True)

        idle_choice = pick is None and any(goal.action_motive == IDLE_VIEW for goal in basis[0])

        def add(candidates):
            for candidate in eligible(candidates):
                skill = candidate.skill
                if idle_choice and cap.idle_deferred(candidate):
                    reject(candidate, "IDLE_DEFERRED")
                    continue
                if skill.skill_id == "IMAGINE" and self.body_active(active):
                    reject(candidate, "BODY_ACTIVE")
                    continue
                if skill.skill_id == "DREAM" and (
                    self._dream_attempted(skill.target, active)
                    or not (any(self._dream_subjects(sleeping=skill.meter == "Sleeping"))
                            or self._dream_experiences(candidate))
                ):
                    reject(candidate, "DREAM_ATTEMPTED_OR_NO_SUBJECT")
                    continue
                if pick is None and (last := self._excluded_repeat(candidate, current, recent)) is not None:
                    reject(candidate, "REPEAT_" + last["reason"])
                    continue
                eligible_options.append(prepare_interrupt(candidate))

        eligible_options = []
        add(candidates)
        eligible_options = aggregate_candidates(eligible_options)
        if pick is None and respect_defer and self._deferred_choices:
            premise = self._defer_premise(current)
            if observe_defer and premise != self._deferred_premise:
                self.clear_deferred()
            elif premise == self._deferred_premise:
                # A real observed loss of this particular qualification retires
                # its old DEFER. A subsequent positive return may be considered
                # normally. A different page or simulated fit cannot do this.
                keys = tuple(self._defer_keys(eligible_options))
                if observe_defer and not idle_choice:
                    # IDLE_VIEW already owns a separate explicit presentation
                    # preference. Its temporary screening of ordinary work is
                    # not loss of the underlying work's physical qualification.
                    screened_keys = self._defer_keys(aggregate_candidates(temporarily_screened))
                    current_keys = set((*keys, *screened_keys))
                    self._deferred_choices = {key: at for key, at in self._deferred_choices.items()
                                              if key in current_keys}
                active_deferred = self._active_deferred()
                # Keep ordinary faded DEFER evidence while the exact choice
                # remains lawful. Unconfirmed read-only choices wait for a
                # different observed binding instead of a time crossover.
                deferred_low = set()
                retained = []
                for candidate, key in zip(eligible_options, keys, strict=True):
                    if key in active_deferred:
                        reject(candidate, "DECISION_DEFERRED")
                        if candidate.question_depth is QuestionDepth.LOW:
                            deferred_low.add(candidate.goal_id)
                    else:
                        retained.append(candidate)
                # An alternative thinking preset is not an independent ordinary
                # purpose when its only valid LOW choice was already declined.
                eligible_options = [c for c in retained if not (c.optional_depth
                    and c.goal_id in deferred_low and not any(r.goal_id == c.goal_id
                        and r.question_depth is QuestionDepth.LOW for r in retained))]
        if pick is None and goal_limit is not None:
            # Goals with no bound option do not spend an ordinary slot.
            if eligible_options and all(c.speech is not None and c.speech.talk is not None for c in eligible_options):
                goal_limit = max(goal_limit, 4)
            chosen = set(self._ranked_option_goals(eligible_options, basis)[:goal_limit])
            eligible_options = [c for c in eligible_options if c.goal_id in chosen]
        if pick is None and len(eligible_options) > len(ascii_uppercase) - 1:
            # Bounded finite identifiers; represent each ranked Goal before
            # extra alternatives for a single Goal consume the whole alphabet.
            ranked = self._presentation_rank(self._ranked_option_goals(eligible_options, basis))
            shown = set(self._previously_presented(eligible_options))
            first = [min((i for i, row in enumerate(eligible_options) if row.goal_id == goal),
                         key=lambda i: (eligible_options[i].optional_depth, i in shown, i))
                     for goal in ranked]
            used = set(first)
            first.extend(sorted((i for i in range(len(eligible_options)) if i not in used),
                                key=lambda i: (i in shown, i)))
            eligible_options = [eligible_options[i] for i in sorted(first[:len(ascii_uppercase) - 1])]
        options.update(zip(ascii_uppercase[:-1], eligible_options, strict=False))
        return options, extracted

    def _prepare_select(self, max_chars, pick=None, *, retry_from=None, report=True, minimum=False,
                        observe_defer=False):
        cap = self.capability
        current = cap.current()
        # Dialogue decisions (including viewer/audience IDs and E16 meaning)
        # are local to their session. Do not replay a shared CHAT terminal as
        # an ordinary Body's Recent. Historical physical outcomes remain
        # eligible; shared dialogue itself is read through its typed scope.
        recent = self.state.continuity.recent(include=lambda event: (
            event["payload"].get("operation") != "CHAT"
            or not self.parallel_interface and event["session_id"] == cap.perception.session_id
        ))
        active = tuple(self.active())
        basis = cap.decision_basis() if pick is None else None
        exclusions = [] if report and trace.active() else None
        options, extracted = self._options(
            cap.current(include_episode=True), pick, recent, active, basis=basis,
            retry_from=retry_from, goal_limit=None, exclusions=exclusions, respect_defer=True, observe_defer=observe_defer,
        )
        choices = tuple(options.values())
        ranked = self._ranked_option_goals(choices, basis) if basis is not None else ()
        ranked = self._presentation_rank(ranked) if basis is not None else ranked
        if report and trace.active():
            trace.emit("capability.options", compile_seq=cap.perception.sequence,
                       prefilter=extracted, eligible={k: c.view() for k, c in options.items()},
                       goals=[g.view() for g in basis[0]] if basis is not None else None,
                       active=list(active), exclusions=exclusions, sensitive=True)
        if not options:
            if report:
                trace.emit("context.blocked", reason="NO_CONTEXT_OPTIONS", compile_seq=cap.perception.sequence)
            return None
        subject_move = None
        frame = cap.perception.body_frame
        if (
            frame is not None and frame.walk is not None and "MOVE" in cap.operations
            and walk_grant(cap.perception) is not None
        ):
            current.pop("step_target", None)
            current.pop("step_open", None)
            key = "route_move" if frame.walk.route_only else "short_move"
            current[key] = frame.walk.view()
            if frame.walk.destination is not None and frame.walk.destination.subject is not None:
                subject_move = key  # Project the destination only if the bound approach survives fit.
        soul = self.state.soul.get_prompt(max_chars)
        if not soul:
            if report:
                logging.warning("Soul exceeds SELECT input budget")
                trace.emit("context.blocked", reason="SOUL_INPUT_BUDGET")
            return None
        if self.shared_only or self.parallel_interface and not cap.perception.body_available:
            # Positive projection, not a redact-list over persisted Self data.
            # The ordinary fitted choices and DEFER remain exactly the same.
            goals = cap.selection_goals() if basis is None else basis[0]
            offered = {candidate.goal_id for candidate in choices}
            body = dict(current=self._shared_current(),
                        goals=[goal.view() for goal in goals if goal.goal_id in offered], soul=soul[0],
                        understanding=[], recent=[], active=[],
                        profile="PICK" if pick is not None else "DECISION")
            subject_move = None
        else:
            if self.parallel_interface:
                current["interface_ready"] = cap.perception.get("InterfaceReady").state.value
            body = dict(
                current=deduplicate_select_current(current) if pick is None else {
                    k: v for k, v in current.items() if k != "dig_grants"},
                goals=[g.view() for g in (cap.selection_goals() if basis is None else basis[0])],
                soul=soul[0],
                understanding=[],
                recent=[
                    {
                        **e,
                        "payload": {
                            k: (
                                {key: value for key, value in v.items() if key not in {"fatigue_opening", "dig_grants"}}
                                if k in ("before", "after") and isinstance(v, dict) else v
                            )
                            for k, v in e["payload"].items() if k not in {
                                "understanding_changes", "ordinary_observed_outcome", "automatic_hunt_scope"}
                        },
                    }
                    for e in recent[:1]
                ],
                active=[
                    {k: r[k] for k in ("run_id", "skill_id", "target", "operation")} for r in active
                ],
                profile="PICK" if pick is not None else "DECISION",
            )

        body, options = fit_select_view(body, choices, max_chars, ranked=ranked,
                                        subject_move=subject_move, minimum=minimum,
                                        compare_defense=self._defense_projection if pick is None else None,
                                        previously_presented=self._previously_presented(choices) if pick is None else ())
        if body is None:
            if report:
                logging.warning("Required SELECT context exceeds input budget")
                trace.emit("context.blocked", reason="REQUIRED_CONTEXT_INPUT_BUDGET")
            return None
        return body, options, extracted

    def _defense_projection(self, choices):
        """Small current comparison when L1 can choose either defense tactic.

        Match the actual offered ATTACK target, not an arbitrary dangerous
        entity near the retreat direction. These facts never rank, qualify
        or remove an action. Missing observations remain explicitly unknown.
        """
        defense = tuple(c for c in choices if c.goal_id in (THREAT_GOAL, COMBAT_GOAL) or bool({THREAT_GOAL, COMBAT_GOAL}.intersection(c.motive_refs)))
        if not any(c.action_motive == RETREAT_MOTIVE for c in defense):
            return ()
        attack = next((c for c in defense if c.skill.operation == "ATTACK"), None)
        if attack is None:
            return ()
        target = attack.skill.target.removeprefix("subject:")
        schema = self.capability.exploration
        source = next((row for row in schema.appraisal.view(attack.skill.target)
                       if row.get("current") == "OBSERVED" and row.get("subject") == target), {}) if schema else {}
        row = {"subject": target, "combat": source.get("combat", "UNKNOWN"),
               "combat_confidence": source.get("combat_confidence", 0),
               "motion": source.get("motion", "UNKNOWN"),
               "motion_basis": source.get("motion_basis", "UNKNOWN")}
        row.update({k: source[k] for k in ("kind", "closing", "observed_net_hp_loss", "combat_basis",
                                         "distance_estimate", "danger") if k in source})
        return (row,)

    def _appraisal_projection(self, choices=(), *, kind=None, include_context=True):
        schema = self.capability.exploration
        if schema is None:
            return ()
        rows = schema.appraisal.view()
        targets = {c.skill.target.removeprefix("subject:") for c in choices if c is not None
                   and (c.skill.target.startswith("subject:") or c.skill.operation == "ATTACK")}
        relevant = []
        for row in rows:
            bound = row.get("current") == "OBSERVED" and row.get("subject") in targets
            danger = row.get("danger") in ("OBSERVED_HARM", "KNOWN_DANGER", "LAST_OBSERVED_HARM", "LAST_KNOWN_DANGER") or (
                row.get("danger") == "UNKNOWN" and row.get("closing") == "APPROACHING")
            difficulty = row.get("current") == "OBSERVED" and (row.get("difficulty") in (
                "APPROACH_FAILED", "APPROACH_DIFFICULT") or row.get("past_approach", {}).get("confidence", 0) > 0)
            context = danger or difficulty
            if not (bound or kind is not None and row.get("kind") == kind or include_context and context):
                continue
            relevant.append((0 if danger else 1 if difficulty else 2, row))
        # Bounded optional context. Current hazard evidence is useful even when
        # a retreat happens to bind a direction rather than that organism.
        return tuple(row for _, row in sorted(relevant, key=lambda item: (item[0], item[1].get("distance_estimate", 0), item[1]["subject"]))[:2])

    def compile(self, max_chars, pick=None, *, retry_from=None, minimum=False):
        prepared = self._prepare_select(max_chars, pick, retry_from=retry_from, minimum=minimum)
        if prepared is None:
            return None
        body, options, extracted = prepared
        cap = self.capability

        def render():
            return json.dumps(body, ensure_ascii=False, separators=(",", ":"))

        if minimum or self.shared_only or self.parallel_interface and not cap.perception.body_available:
            return render(), options, extracted

        # Other qualified motives enrich the selected action only if they fit,
        # never spend a separate action slot or crowd out a presentable choice.
        for label, candidate in options.items():
            if candidate is not None and candidate.motive_refs:
                row = body["options"][label]
                row["motive_refs"] = list(candidate.motive_refs)
                if len(render()) > max_chars:
                    row.pop("motive_refs")
        # Appraisal is compact optional decision context, never a prefilter.
        for row in self._appraisal_projection(options.values()):
            shown = next((item for item in body.get("subject_appraisal", ()) if item["subject"] == row["subject"]), None)
            if shown is not None:
                # Preserve other previously available evidence about the
                # compared rival, but only within the existing budget. No
                # duplicate row and no displacement of the urgent comparison.
                for field in ("difficulty", "past_approach", "power", "current", "current_hp", "self_in_water"):
                    if field not in shown and field in row:
                        shown[field] = row[field]
                        if len(render()) > max_chars:
                            shown.pop(field)
                continue
            body.setdefault("subject_appraisal", []).append(row)
            if len(render()) > max_chars:
                body["subject_appraisal"].pop()
                if not body["subject_appraisal"]:
                    body.pop("subject_appraisal")
                break
        # Optional observations never change which ordinary options fit.
        # PICK can select one of several foods or other concrete targets.
        # The ordinary model needs the same preservation intent to distinguish
        # a seed it wants to retain from another edible item. This is context,
        # not a new rank or a prohibition. Completed intentions are finished.
        for plan in cap.long_goals.view():
            if plan["state"] == "COMPLETED":
                continue
            row = {k: plan[k] for k in ("purpose", "current", "maintain", "state")}
            data = [*body.get("long_goals", ()), row]
            body["long_goals"] = data
            if len(render()) > max_chars:
                data.pop()
                if not data:
                    body.pop("long_goals", None)
        if pick is None:
            for label, candidate in options.items():
                if candidate is None or not candidate.historical_bed_match:
                    continue
                row = body["options"][label]
                if not isinstance(row, dict):
                    continue
                row["remembered_bed"] = {
                    "epistemic_status": "REMEMBERED",
                    "relationship": "MATCHES_CURRENT_OBSERVED_BED_CELL_WORLD_IDENTITY_UNKNOWN",
                }
                if len(render()) > max_chars:
                    del row["remembered_bed"]
        damage = self._recent_damage if pick is None else None
        if damage is not None:
            self._recent_damage = None
            body["recent_damage"] = {
                "frame_sequence": damage.sequence,
                "observed_source": damage.damage.observed_source,
            }
            if len(render()) > max_chars:
                del body["recent_damage"]
        if pick is None and self._recent_look is not None:
            sequence, focus = self._recent_look
            self._recent_look = None
            body["recent_look"] = focus_prompt(focus, sequence)
            recent_look = body["recent_look"]
            entities = recent_look["entities"]
            terrain = recent_look.get("terrain", [])
            # Extras never crowd out the ordinary options. Keep the existing
            # entity prefix if the optional, nearest-first ground sample won't fit.
            if (entities or terrain) and len(render()) > max_chars:
                recent_look.pop("front_surface", None)
            while terrain and len(render()) > max_chars:
                terrain.pop()
            if not terrain:
                recent_look.pop("terrain", None)
            while entities and len(render()) > max_chars:
                entities.pop()
            if len(render()) > max_chars or (
                not (entities or terrain) and "front_surface" not in recent_look
            ):
                del body["recent_look"]
        if "understanding" in body:
            for entry in self.state.understanding.entries:
                body["understanding"].append(entry["text"])
                if len(render()) > max_chars:
                    body["understanding"].pop()
                    break
        for label, candidate in options.items():
            if candidate is None or candidate.assessment is None:
                continue
            row = body["options"][label]
            extra = {k:v for k,v in candidate.assessment.view().items() if k != "goal_id"}
            row.update(extra)
            if len(render()) > max_chars:
                for key in extra:
                    row.pop(key, None)
        return render(), options, extracted


class BackendStopUnknown(RuntimeError):
    """Normal Runtime fault: this Cognition cannot reuse the slot."""


def _discard_reply(reply):
    if not reply.cancelled():
        reply.exception()


class Cognition:
    def __init__(self, context, backend, stop):
        self.context = context
        self.backend = backend
        self.context.capability.question_enabled = callable(getattr(backend, "begin_question", None))
        self.context.capability.imagine_enabled = callable(getattr(backend, "begin_imagine", None))
        self.context.capability.dream_enabled = callable(getattr(backend, "begin_dream", None))
        self.slot = asyncio.Lock()
        self.max_chars = 4096
        self.latest = None
        self.latest_think = None
        self.dev_prompts = False
        self.mock_fixture = False
        self._inputs = {}
        self.max_wait_time = 5
        self.wait_timeouts = 0
        self.on_backend_outage = None
        self._recovered_without_reply = False
        self.phase = "IDLE"
        self.inference_timeout = 5
        self.question_inference_timeout = QuestionDepth.LOW.limits[2]
        self.stop_timeout = 5
        self.stop = stop
        self._reusable = True
        self._backend_ready = True
        self._budget = None
        self._waiting = None
        self._failed_decision = None
        self._recoverable_decision = None
        self.context.select_input_limit = self.select_input_limit
        self.context.think_input_limit = self.think_input_limit
        self.context.question_input_limit = self.question_input_limit
        self.context.structured_question_input_limit = self.structured_question_input_limit

    def decision_choices(self, choices):
        return self.context.decision_choices(choices)

    def _decision_situation(self, choices):
        cap = self.context.capability
        p = cap.perception
        rows = tuple(c for c in choices if c is not None)
        # Quantity changes are real evidence even when the same Skill still fits.
        facts = tuple(p.get(*field).state.value for name, field in
                      (*REQUIRED.items(), *OPTIONAL.items())
                      if name not in ("step_target", "hostile_since"))
        return (p.body_epoch, cap.motive_scope(), self.decision_choices(rows),
                tuple(c.score for c in rows), facts, self.context._appraisal_projection(rows))

    def note_decision_opportunity(self, choices=None):
        """Retire an old failure bound only after a material opportunity changes.

        Observation alone never opens SELECT here. The existing Context edge
        must still offer a fresh ordinary choice. An empty fit is meaningful:
        candidates may disappear without themselves causing an inference.
        """
        if self._failed_decision is None or self.stop.is_set() or not self._reusable:
            return
        if choices is None:
            choices = self.context.presentable()
        if self._decision_situation(choices) != self._failed_decision:
            self._failed_decision = None

    def recover_decision(self, pending):
        """One new ordinary SELECT after a reusable, unusable reply; no replay."""
        situation, self._recoverable_decision = self._recoverable_decision, None
        if (situation is None or self.stop.is_set() or not self._reusable
                or not self._backend_ready or not self.context.capability.perception.cognitive_available):
            return
        choices = self.context.presentable()
        current = self._decision_situation(choices)
        if current != situation:
            # The old reply failed after its opportunity changed. Do not spend
            # the new opportunity's failure bound on that stale response.
            self.note_decision_opportunity(choices)
            if choices:
                pending.set()
            return
        if situation == self._failed_decision:
            return
        self._failed_decision = situation
        if choices:
            pending.set()

    def select_input_limit(self):
        return self._budget.select.max_input_chars if self._budget else self.max_chars

    def think_input_limit(self):
        return self._budget.think.max_input_chars if self._budget else self.max_chars

    def question_input_limit(self):
        return self._budget.question_limit.max_input_chars if self._budget else self.max_chars

    def structured_question_input_limit(self):
        return (self._budget.question_bound(structured=True).max_input_chars
                if self._budget else self.max_chars)

    def _question_request_budget(self, depth, *, structured=False):
        if self._budget is not None:
            bound = self._budget.question_bound(structured=structured)
        else:
            tokens, seconds = QuestionDepth.LOW.output_limits(structured=structured)
            bound = RequestBudget(self.max_chars, tokens,
                                  seconds if structured else self.question_inference_timeout)
        return bound.for_question(depth, structured=structured)

    @property
    def budgets(self) -> CognitionBudgets | None:
        return self._budget

    def configure_budgets(self, budget: CognitionBudgets):
        """Bind an explicit resolved budget before this Session starts inference."""
        if self._budget is not None or self.latest is not None or self.slot.locked():
            raise RuntimeError("cognition budget is fixed for this Session")
        if not isinstance(budget, CognitionBudgets):
            raise ValueError("expected resolved cognition budgets")
        self._budget = budget
        self.context.capability.question_budget = budget.question_limit

    @asynccontextmanager
    async def acquired_slot(self):
        """Bound queue time independently of inference; never unlock another owner."""
        try:
            async with asyncio.timeout(self.max_wait_time):
                await self.slot.acquire()
        except TimeoutError:
            self.wait_timeouts += 1
            yield False
            return
        try:
            yield True
        finally:
            self.slot.release()

    def backend_unavailable(self):
        """Record an explicitly reported idle outage; never downgrade STOP_UNKNOWN."""
        if self.stop.is_set() or self.slot.locked() or not self._reusable:
            return False
        if not self._backend_ready:
            return False
        self._backend_ready = False
        return True

    async def verify_backend_recovery(self):
        """Called on Runtime's existing recovery path, never from a decision or timer."""
        async with self.slot:
            if self.stop.is_set() or not self._reusable or self._backend_ready:
                return False
            try:
                async with asyncio.timeout(5):
                    await self.backend.connect()
            except TimeoutError as exc:
                raise PreparationOutage("backend availability check timed out") from exc
            if self.stop.is_set():
                return False
            self._backend_ready = True
            self.context.request_decision()
            return True

    def release_inputs(self):
        self.dev_prompts = self.mock_fixture = False
        self._inputs.clear()
        for view in (self.latest, self.latest_think):
            if view:
                view["has_input"] = False

    def inspected_input(self, decision):
        """At most one exact request per level, never substituted with a newer one."""
        if self.stop.is_set():
            return None
        if decision is True and self.mock_fixture:
            # Legacy synthetic A4 inspection; never a real Backend or body.
            if self.latest and "mock" in self._inputs:
                return {"latest": dict(self.latest, prompt=self._inputs["mock"])}
        for level, view in (("L1", self.latest), ("L2", self.latest_think)):
            stored = self._inputs.get(level)
            if stored and view and stored[0] == decision == view.get("decision_id"):
                messages = [dict(role=r, content=c) for r, c in stored[1]]
                return dict(decision_id=decision, level=level, messages=messages)
        return None

    def shutdown(self):
        self.release_inputs()
        if self._waiting is not None:
            # Invalidate the caller's wait, not the backend work or its stop evidence.
            self._waiting.cancel()

    async def _confirm_stop(self, request, view, reason):
        self.phase = view["status"] = "STOPPING"
        # Latch before awaiting: an error or another cancellation cannot make the slot usable.
        self._reusable = False
        request.reply.add_done_callback(_discard_reply)
        async def prove():
            async with asyncio.timeout(self.stop_timeout) as budget:
                stopped = await request.stop()
            return stopped is True and not budget.expired()

        # Own one bounded proof independently of the caller's cancellation.
        # A reader fault or shutdown can cancel this worker again after its
        # reply was already invalidated. Join the same proof before exposing
        # the slot; cancellation never authorizes another backend request.
        proof = asyncio.create_task(prove())
        caller_cancelled = False
        while not proof.done():
            try:
                await asyncio.shield(proof)
            except asyncio.CancelledError:
                caller_cancelled = True
            except Exception:
                break  # The exact failure is read below, never retried.
        def record(confirmed, failure=None):
            trace.emit("cognition.stop_confirmation", decision_id=view.get("decision_id"),
                       profile=view.get("profile"), confirmed=confirmed,
                       caller_cancelled=caller_cancelled, failure_type=failure)

        try:
            stopped = proof.result()
        except (Exception, asyncio.CancelledError) as exc:
            view["status"] = "STOP_UNKNOWN"
            record(False, type(exc).__name__)
            raise BackendStopUnknown("Inference stop was not confirmed") from exc
        if stopped is not True:
            view["status"] = "STOP_UNKNOWN"
            record(False, "UNCONFIRMED")
            raise BackendStopUnknown("Inference stop was not confirmed")
        view["status"] = reason
        self._reusable = True
        record(True)
        if caller_cancelled:
            raise asyncio.CancelledError

    def _rebuild_remaining(self, view, epoch, deadline):
        """Only a proven unsubmitted request may reuse its original slot and time."""
        body = self.context.capability.perception
        if (
            view.get("confirmed_pre_post") and self._reusable and self._backend_ready
            and not self.stop.is_set() and epoch == body.body_epoch
            and (body.cognitive_available if view.get("profile") in {"DECISION", "THINK_REPLY"}
                 else body.body_available)
        ):
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining > 0:
                return remaining
        return None

    async def _infer(self, begin, view, *, timeout=None, budget=None, deadline=None):
        loop = asyncio.get_running_loop()
        body = self.context.capability.perception
        epoch = body.body_epoch
        self.phase = "INFERENCE"
        level = "L1" if view is self.latest else "L2"
        self._inputs.pop(level, None)
        view.setdefault("decision_id", uuid4().hex)
        view["has_input"] = False
        if budget is not None:
            view["budget"] = asdict(budget)
        submitted = []
        started = loop.time()
        try:
            with trace.scope(
                phase="runtime", decision_id=view["decision_id"],
                profile=view.get("profile"), run_id=view.get("run_id"),
            ):
                if trace.active():
                    trace.emit("cognition.begin", compile_seq=view.get("input_sequence"),
                               budget=view.get("budget"))
                if deadline is not None and loop.time() >= deadline:
                    view["status"] = THINK_REBUILD_DEADLINE
                    return None
                request = begin()
        except Exception:
            view["status"] = "ERROR"
            raise
        if self.dev_prompts and hasattr(request, "on_submission"):
            request.on_submission = submitted.append
        waiting = self._waiting = asyncio.shield(request.reply)
        try:
            try:
                timer = (asyncio.timeout_at(deadline) if deadline is not None
                         else asyncio.timeout(self.inference_timeout if timeout is None else timeout))
                async with timer:
                    answer = await waiting
            finally:
                self._waiting = None
                view["inference_ms"] = round((loop.time() - started) * 1000, 2)
        except ContextOverflow as error:
            await self._confirm_stop(request, view, "CONTEXT_OVERFLOW")
            if isinstance(error, PreDispatchContextOverflow):
                view["confirmed_pre_post"] = True
            return None
        except PreparationOutage:
            await self._confirm_stop(request, view, "UNAVAILABLE")
            self._backend_ready = False
            # One verified readiness edge, never an unbounded recompile/retry loop.
            if self.on_backend_outage is None or self._recovered_without_reply:
                raise
            if not self.stop.is_set():
                self._recovered_without_reply = True
                self.on_backend_outage()
            return None
        except TimeoutError:
            await self._confirm_stop(request, view, "TIMEOUT")
            # An idle slot alone does not prove generation was never sent.
            # Only the stopped handle's own explicit pre-dispatch fence does.
            if getattr(request, "stopped_before_dispatch", False) is True:
                view["confirmed_pre_dispatch_timeout"] = True
            logging.warning("Inference timed out")
            return None
        except asyncio.CancelledError:
            caller_cancelled = asyncio.current_task().cancelling()
            closing = self.stop.is_set() or epoch != body.body_epoch
            if caller_cancelled or closing:
                await self._confirm_stop(request, view, "CANCELLED")
                if caller_cancelled:
                    raise
                return None
            await self._confirm_stop(request, view, "ERROR")
            raise ConnectionError("Inference reply cancelled by backend") from None
        except Exception:
            await self._confirm_stop(request, view, "ERROR")
            raise
        if self.stop.is_set() or epoch != body.body_epoch:
            view["status"] = "CANCELLED"
            return None
        self._recovered_without_reply = False
        usage = getattr(request, "usage", None)
        if usage is not None:
            view["usage"] = asdict(usage)
            if (
                self.dev_prompts and len(submitted) == 1 and getattr(request, "confirmed", None) is True
                and view is (self.latest if level == "L1" else self.latest_think)
            ):
                self._inputs[level] = (view["decision_id"], submitted[0])
                view["has_input"] = True
        return answer

    async def reply(self, binding, ref, *, candidate=None, on_unfit=lambda *_: None,
                    talk_prior=(), talk_remaining=None, talk_recall=None):
        return await self._think(
            getattr(self.backend, "begin_reply", None), parse_reply, "THINK_REPLY", ref,
            lambda limit, **shape: self.context.compile_reply(binding, ref, limit, **shape,
                talk_prior=talk_prior, talk_remaining=talk_remaining, talk_recall=talk_recall),
            lambda _: binding.speech.sequence, candidate=candidate, on_unfit=on_unfit,
        )

    async def question(self, candidate, ref, *, on_admit=lambda: None, binding=None,
                       on_unfit=lambda *_: None):
        cap = self.context.capability
        if cap.bound_question_goal(candidate, binding) is None:
            return None

        def admit():
            # Re-read the selected subject's evidence, not the latest candidate.
            if self.stop.is_set() or cap.bound_question_goal(candidate, binding) is None:
                return False
            on_admit()
            return True

        def begin(request, **budget):
            return self.backend.begin_question(request, admit=admit, **budget)

        return await self._think(
            begin, parse_question, "THINK_QUESTION", ref,
            lambda limit, **shape: self.context.compile_question(
                candidate, ref, limit, binding, **shape,
            ),
            lambda request: request.input_sequence, question_depth=candidate.question_depth,
            candidate=candidate, binding=binding, on_unfit=on_unfit,
        )

    async def imagine(self, candidate, ref, *, on_admit=lambda: None, on_unfit=lambda *_: None):
        def admit():
            if self.stop.is_set() or self.context.current_imagine(candidate) is None:
                return False
            on_admit()
            return True

        return await self._think(
            lambda request, **budget: self.backend.begin_imagine(request, admit=admit, **budget),
            parse_imagine, "THINK_IMAGINE", ref,
            lambda limit, **shape: self.context.compile_imagine(candidate, ref, limit, **shape),
            lambda request: request.input_sequence, candidate=candidate, on_unfit=on_unfit,
        )

    async def dream(self, candidate, ref, started, *, on_unfit=lambda *_: None):
        def admit():
            # Template and token preparation can outlast the rest. The Adapter
            # calls this on the event loop immediately before dispatch.
            current = self.context.capability.dream()
            if self.stop.is_set() or current is None or current.skill != candidate.skill:
                return False
            return started()

        return await self._think(
            lambda request, **budget: self.backend.begin_dream(request, admit=admit, **budget),
            parse_dream, "DREAM", ref,
            lambda limit, **shape: self.context.compile_dream(candidate, ref, limit, **shape),
            lambda request: request.input_sequence, candidate=candidate, on_unfit=on_unfit,
        )

    async def _think(
        self, begin, parse, profile, ref, compile_input, input_sequence, *, question_depth=None,
        candidate=None, binding=None, on_unfit=lambda *_: None,
    ):
        # L2 profiles share SELECT's slot and stop proof. Compile only after admission.
        body = self.context.capability.perception
        epoch = body.body_epoch
        loop = asyncio.get_running_loop()
        view = None
        async with self.acquired_slot() as acquired:
            if (not acquired or epoch != body.body_epoch
                    or not (body.cognitive_available if profile == "THINK_REPLY" else body.body_available)):
                trace.emit("cognition.blocked", profile=profile, run_id=ref.run_id,
                           reason="THINK_SLOT_OR_BODY_UNAVAILABLE", sequence=body.sequence)
                return None
            try:
                if not self._reusable:
                    raise BackendStopUnknown("THINK slot is not reusable")
                if self.stop.is_set() or not self._backend_ready or not callable(begin):
                    return None
                budget = self._budget.think if self._budget else None
                depth = QuestionDepth.LOW if profile == "THINK_IMAGINE" else question_depth
                if profile == "THINK_QUESTION":
                    data = self.context._required_think(candidate, binding)
                    budget = self._question_request_budget(
                        depth, structured=self.context.structured_question_data(data),
                    )
                elif depth is not None:
                    if budget is None:
                        budget = RequestBudget(
                            self.max_chars, QuestionDepth.LOW.limits[1], self.question_inference_timeout,
                        )
                    budget = budget.for_question(depth)
                max_chars = budget.max_input_chars if budget else self.max_chars
                timeout = budget.max_inference_time if budget else None
                deadline = None
                for minimum in (False, True):
                    if minimum and self._rebuild_remaining(view, epoch, deadline) is None:
                        break
                    try:
                        request = compile_input(max_chars, minimum=True) if minimum else compile_input(max_chars)
                        if request is not None and profile == "THINK_QUESTION":
                            # Optional review aliases may fit (or be omitted)
                            # only after compiling. Reserve the envelope for
                            # the actual typed request, never for a guess.
                            budget = self._question_request_budget(
                                depth, structured=request.structured_output,
                            )
                            if len(request.prompt) > budget.max_input_chars:
                                max_chars = min(max_chars, budget.max_input_chars)
                                request = (compile_input(max_chars, minimum=True) if minimum
                                           else compile_input(max_chars))
                                if request is not None:
                                    budget = self._question_request_budget(
                                        depth, structured=request.structured_output,
                                    )
                                    if len(request.prompt) > budget.max_input_chars:
                                        raise ThinkInputBudget
                            timeout = budget.max_inference_time
                    except ThinkInputBudget:
                        on_unfit()
                        trace.emit("context.blocked", profile=profile, run_id=ref.run_id,
                                   reason="THINK_INPUT_BUDGET", compile_seq=body.sequence)
                        return None
                    if request is None:
                        trace.emit("context.blocked", profile=profile, run_id=ref.run_id,
                                   reason="THINK_INPUT_UNAVAILABLE", compile_seq=body.sequence)
                        return None
                    if minimum:
                        if self._rebuild_remaining(view, epoch, deadline) is None:
                            break
                        self._trace_think_result(view)
                    rejection = (self.context.think_rejection(candidate, binding=binding)
                                 if candidate is not None else None)
                    view = self.latest_think = {
                        "profile": profile,
                        "status": "INFERENCE",
                        "characters": len(request.prompt),
                        "run_id": ref.run_id,
                        "input_sequence": input_sequence(request),
                    }
                    if trace.active():
                        view["decision_id"] = uuid4().hex
                        trace.emit("context.result", decision_id=view["decision_id"], profile=profile,
                                   run_id=ref.run_id, compile_seq=view["input_sequence"],
                                   typed_input=request, sensitive=True)
                    if question_depth is not None:
                        view["question_depth"] = question_depth.value
                    if not minimum:
                        deadline = loop.time() + (
                            timeout if timeout is not None else self.inference_timeout
                        )
                    kwargs = {"max_tokens": budget.max_output_tokens} if budget else {}
                    raw = await self._infer(
                        lambda: begin(request, **kwargs), view, timeout=timeout, budget=budget,
                        deadline=(min(deadline, loop.time() + timeout)
                                  if minimum and timeout is not None else deadline if minimum else None),
                    )
                    if view["status"] == THINK_REBUILD_DEADLINE:
                        break
                    if view.get("confirmed_pre_dispatch_timeout"):
                        if not self.stop.is_set() and epoch == body.body_epoch and (body.cognitive_available if profile == "THINK_REPLY" else body.body_available):
                            # Suppress only this unchanged request premise. The
                            # deadline expired, so no smaller request or automatic
                            # replay is attempted. Ordinary SELECT can try others.
                            self.context.reject_adapter_input(candidate, rejection)
                            on_unfit(THINK_PRE_DISPATCH_TIMEOUT)
                        return None
                    if view.get("confirmed_pre_post"):
                        if not minimum and self.context.think_has_optional(request):
                            continue
                        if not self.stop.is_set() and epoch == body.body_epoch and (body.cognitive_available if profile == "THINK_REPLY" else body.body_available):
                            self.context.reject_adapter_input(candidate, rejection)
                            on_unfit()
                        return None
                    result = parse(request, raw)
                    if view["status"] == "INFERENCE":
                        view["status"] = "VALID" if result is not None else "INVALID"
                    if result is not None:
                        if isinstance(result, ReplyResult) and result.shared_utterance is not None:
                            # Operator-side inspection only. This proposal is
                            # neither a delivery receipt nor new experience.
                            view["reply_audit"] = result.shared_utterance.audit_view()
                            if request.shared_relationship is not None:
                                view["reply_audit"]["relationship_evidence"] = request.shared_relationship.view()
                        trace.emit("cognition.parsed", decision_id=view["decision_id"], profile=profile,
                                   run_id=ref.run_id, typed_result=result, sensitive=True)
                    return result
                if not self.stop.is_set() and epoch == body.body_epoch and (body.cognitive_available if profile == "THINK_REPLY" else body.body_available):
                    # The smaller prompt never reached capacity checking. Pass
                    # the unsent premise to terminal selection; it may expose a
                    # different fitted candidate without retrying this request.
                    on_unfit(THINK_REBUILD_DEADLINE, rejection)
                return None
            finally:
                if view is not None:
                    self._trace_think_result(view)
                self.phase = "IDLE" if self._reusable else "STOP_UNKNOWN"

    @staticmethod
    def _trace_think_result(view):
        trace.emit("cognition.result", profile=view["profile"], run_id=view["run_id"],
                   decision_id=view.get("decision_id"), status=view["status"],
                   inference_ms=view.get("inference_ms"))

    async def decide(self, pending=None, *, pick=None, retry_from=None):
        loop = asyncio.get_running_loop()
        requested = loop.time()
        ident = uuid4().hex if trace.active() else None
        profile = "PICK" if pick is not None else "DECISION"
        view = None
        chosen_skill = None
        idle_generation = None
        idle_keys = ()
        cap = self.context.capability
        idle = cap.idle_view if pick is None else None
        if pick is None:
            self.idle_presentation = None
            self._recoverable_decision = None
        body = cap.perception
        epoch = body.body_epoch
        if pending is not None:
            pending.clear()  # Consume only the initiating edge, before any slot wait.
        async with self.acquired_slot() as acquired:
            if epoch != body.body_epoch:
                trace.emit("cognition.blocked", decision_id=ident, profile=profile,
                           reason="BODY_EPOCH_CHANGED", sequence=body.sequence)
                return None  # Do not consume a newly restored body's notification.
            if not acquired or not (body.cognitive_available if pick is None else body.body_available):
                trace.emit("cognition.blocked", decision_id=ident, profile=profile,
                           reason="SLOT_TIMEOUT" if not acquired else "BODY_UNAVAILABLE",
                           sequence=body.sequence)
                return None
            try:
                if not self._reusable:
                    raise BackendStopUnknown("SELECT slot is not reusable")
                if self.stop.is_set():
                    return None
                waited = loop.time() - requested
                if not self._backend_ready:
                    trace.emit("cognition.blocked", decision_id=ident, profile=profile,
                               reason="BACKEND_UNAVAILABLE", sequence=body.sequence)
                    return None
                budget = self._budget.select if self._budget else None
                max_chars = self.select_input_limit()
                if pending is not None:
                    pending.clear()  # This compile includes all observations seen during the wait.
                rejected = None
                deadline = None
                for minimum in (False, True):
                    if minimum and self._rebuild_remaining(view, epoch, deadline) is None:
                        return None
                    self.phase = "COMPILE"
                    with trace.scope(decision_id=ident, profile=profile):
                        compiled = self.context.compile(
                            max_chars, pick, retry_from=retry_from, minimum=minimum,
                        )
                    if compiled is None:
                        if not minimum and pick is None:
                            self.context.note_decision_offer({})
                        return None
                    prompt, options, extracted = compiled
                    if minimum:
                        if prompt == rejected or loop.time() >= deadline:
                            return None  # Rechecking identical rejected input serves no purpose.
                        self._trace_select_result(view)
                        if pending is not None:
                            pending.clear()  # The proven-unsubmitted view was replaced, not issued.
                    presented_novelty = (
                        self.context.note_decision_offer(options) if pick is None else None
                    )
                    novelty_scope = cap.motive_scope() if presented_novelty is not None else None
                    situation = self._decision_situation(options.values()) if pick is None else None
                    deferred_offer = self.context.deferred_offer(options) if pick is None else None
                    motive_presentation = self.context.motive_presentation(options) if pick is None else None
                    if idle is not None:
                        idle_generation = idle.generation
                        rows = [c for c in options.values() if c is not None]
                        idle_keys = tuple(
                            cap.idle_key(c.skill.operation, c.skill.target, c.goal_id)
                            for c in rows if cap.idle_deferrable(c)
                        )
                        if any(c.action_motive == IDLE_VIEW for c in rows):
                            self.idle_presentation = idle_generation
                    presented = json.loads(prompt)
                    view = {
                        "profile": presented["profile"],
                        "candidates": extracted,
                        "presented": presented["options"],
                        "basis": presented["current"],
                        "selected": None,
                        "status": "INFERENCE",
                        "characters": len(prompt),
                        "wait_ms": round(waited * 1000, 2),
                        "input_sequence": body.sequence,
                    }
                    if ident is not None:
                        view["decision_id"] = ident
                        trace.emit(
                            "context.result", decision_id=ident, profile=profile,
                            compile_seq=view["input_sequence"],
                            candidates=[c.skill.skill_id for c in options.values() if c is not None],
                            presented=presented["options"], basis=presented["current"],
                            look_seq=presented.get("recent_look", {}).get("sample_sequence"),
                            sensitive=True,
                            **({"goals": presented["goals"]} if "goals" in presented else {}),
                        )
                    if self.mock_fixture:
                        self._inputs["mock"] = prompt
                    self.latest = view
                    if minimum:
                        timeout = max(0, deadline - loop.time())
                    else:
                        timeout = budget.max_inference_time if budget else None
                        deadline = loop.time() + (timeout if timeout is not None else self.inference_timeout)
                    answer = await self._infer(
                        lambda: self.backend.begin_select(prompt, tuple(options)),
                        view, timeout=timeout, budget=budget,
                    )
                    if view.get("confirmed_pre_post") and not minimum:
                        # _infer already confirmed stop and proved generation
                        # never began; preserve the same single owner/deadline.
                        rejected = prompt
                        self.idle_presentation = None
                        ident = uuid4().hex if ident is not None else None
                        continue
                    if view["status"] != "INFERENCE":
                        if (view["status"] == "TIMEOUT" and situation is not None and not minimum
                                and self._reusable and epoch == body.body_epoch):
                            self._recoverable_decision = situation
                        if view.get("confirmed_pre_post"):
                            self.idle_presentation = None
                        return None
                    if type(answer) is not str or answer not in options:
                        view["status"] = "INVALID_IDENTIFIER"
                        logging.warning("Invalid SELECT identifier")
                        if situation is not None and not minimum and epoch == body.body_epoch:
                            self._recoverable_decision = situation
                        return None
                    if situation is not None:
                        self._failed_decision = None
                    current_scope = cap.motive_scope() if novelty_scope is not None else None
                    selected = options[answer]
                    stale_interest = (
                        selected is not None and selected.goal_id == CURIOSITY_GOAL
                        and cap.current_question(selected) is None
                    )
                    if (not stale_interest and presented_novelty is not None and cap.exploration is not None
                            and epoch == body.body_epoch and body.body_available
                            and (current_scope is None or novelty_scope == current_scope)):
                        # A valid answer (including DEFER/another action)
                        # acknowledges the actual options, but a selected stale
                        # QUESTION did not get its chance to run. It cannot
                        # consume a newer opening. No acknowledgement on
                        # timeout, pick or unsubmitted view.
                        cap.acknowledge_novelty(presented_novelty)
                    if pick is None:
                        self.context.note_question_selected(options[answer])
                        if epoch == body.body_epoch and not self.stop.is_set():
                            self.context.acknowledge_motive_presentation(motive_presentation)
                    view["selected"] = answer
                    view["status"] = "SELECTED" if options[answer] else "DEFER"
                    if view["status"] == "DEFER" and idle is not None:
                        idle.defer(idle_generation, idle_keys)
                    if (view["status"] == "DEFER" and deferred_offer is not None
                            and epoch == body.body_epoch and body.cognitive_available and not self.stop.is_set()):
                        view["defer_acknowledged"] = self.context.note_defer(deferred_offer)
                    chosen_skill = options[answer].skill.skill_id if options[answer] else "DEFER"
                    return answer, options[answer]
            finally:
                if view is not None:
                    self._trace_select_result(view, chosen_skill)
                self.phase = "IDLE" if self._reusable else "STOP_UNKNOWN"

    @staticmethod
    def _trace_select_result(view, chosen=None):
        trace.emit("cognition.result", profile=view["profile"], decision_id=view.get("decision_id"),
                   status=view["status"], selected=view["selected"], selected_skill=chosen,
                   inference_ms=view.get("inference_ms"))
