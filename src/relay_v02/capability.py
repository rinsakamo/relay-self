"""Registered Skill definitions, qualified candidates and current Goal space."""

import json
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from itertools import chain
from math import floor

from . import dev_trace as trace
from .action_assessment import ActionAssessment, ResourceCost, ResourceRequirement, RiskFact
from .action_learning import (
    ACTION_OPERATIONS,
    MENU_ACTION_OPERATIONS,
    ActionExperiment,
    ActionProbe,
    action_count,
)
from .agro import (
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
from .body_facts import (
    _LEGACY_THREAT,
    adjacent_target,
    approach_openings,
    calm_stationary,
    fixed_place_interest,
    fixed_places,
    home_destination,
    hostile_target,
    move_target,
    observed_dig_product,
    observed_materials,
    observed_resource,
    rest_site_ready,
    walk_destination,
    walk_grant,
)
from .budget import QuestionDepth, RequestBudget
from .chat import SpeechBinding
from .creation import (
    CREATE_GOALS,
    FIXTURE_PRODUCTS,
    PLACE_PRODUCTS,
    RECIPES,
    creation_evidence_fields,
    creation_targets,
    inventory_recipe,
    placement_product,
    recipe_product,
)
from .equipment import EQUIPMENT_GOALS, EQUIPMENT_OPERATIONS, equipment_targets
from .experience_confidence import confidence_band
from .failure_review import EffectContext, FailureEvidence, FailureReview, Purpose, Strategy
from .goal_conditions import TalkDeliveryCondition, channel_scope
from .home_knowledge import placement_cell
from .imagine import IMAGINE_GOAL, idle_landmarks
from .long_goal import LongGoalBook, LongGoalCondition
from .look import LOOK_GOAL, look_targets
from .memory import attributed_scope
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
    InspectionAnchor,
    observed_entity_kind,
)
from .perception import State, gather_target, gather_targets, surface_water
from .prerequisites import requirements_for, sufficient_ingredients
from .recent import remember_recent
from .release import DROP_GOAL, drop_fields, drop_parts, drop_targets
from .resume_motive import ResumeBook, ResumeTarget
from .route_construction import (
    PROMPT_TERRAIN_CHOICES,
    RouteObstruction,
    ShelterReview,
    TerrainChoice,
    diverse_shelter_choices,
)
from .schema import (
    CHAT_GOAL,
    CONSTRUCTION_GOAL,
    CURIOSITY_GOAL,
    EXPERIMENT_GOAL,
    GATHER_GOAL,
    GATHER_OPERATIONS,
    HOME_GOAL,
    INTRINSIC_QUESTION_GOALS,
    LONG_GOAL_REVIEW,
    MISMATCH_GOAL,
    PREPARE_FOOD_MOTIVE,
    PREPARE_WORK_MOTIVE,
    RESUME_GOAL,
    RETREAT_MOTIVE,
    REVIEW_MOVE_GOAL,
    REVIEW_QUESTION_GOALS,
    ROUTE_REVIEW_GOAL,
    SEARCH_FOOD_MOTIVE,
    SEARCH_REQUIREMENT_MOTIVE,
    STEP_GOAL,
    VERIFY_GOAL,
    Goal,
    Inspection,
    RunningQuestion,
    Schema,
    TargetMatch,
)
from .sleep import SLEEP_FIELDS, SleepDreamScope, sleep_target
from .subject_appraisal import subject_ref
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
    meter_pressure,
)
from .think import NeedTargetType, QuestionInput, TargetNeed
from .walk import (
    APPROACH_GOAL,
    APPROACH_OFFER_LIMIT,
    FRONTIER_DISTANCE,
    WALK_STRENGTH,
    ApproachOpening,
    MoveIntentDirection,
    WalkDestination,
    frontier_target,
    frontier_views,
    retreat_gain,
    valid_route_key,
)
from .will import WILL_GOAL, WillSchema
from .world_expectations import WorldMismatch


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
        self.will_channel_route = None
        self._will_channel_binding = None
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
        if scope is not None:
            _, session, body, (level, epoch) = scope
            return session, body, level, epoch
        return self.current_will_channel_scope()

    def _binding_channel_scope(self, binding):
        """Consume the authenticated binding's scope, never infer audience identity."""
        p = self.perception
        if (binding is None or binding.talk is None or binding.session_id != p.session_id
                or binding.speech.route != self.will_channel_route):
            return None
        channel = getattr(binding, "channel", None)
        if channel is None:
            if not p.interface_ready or not p.presentation_current(p.body_epoch):
                return None
            generation = p.interface_generation or p.session_id
        else:
            current = getattr(p, "channel_current", None)
            if not callable(current) or not current(binding):
                return None
            generation = channel.generation
        return p.session_id, "CHANNEL", binding.speech.route, generation

    def current_will_channel_scope(self):
        p = self.perception
        if (self.will_channel_route is None or not p.body_available
                or self.operations != frozenset({"CHAT"})):
            return None
        for goal in self.goals.values():
            binding = goal.speech
            if binding is not None and self.talk_available(binding):
                scope = self._binding_channel_scope(binding)
                if scope is not None:
                    self._will_channel_binding = binding
                    return scope
        if self._will_channel_binding is not None:
            return self._binding_channel_scope(self._will_channel_binding)
        if p.interface_ready:
            return p.session_id, "CHANNEL", self.will_channel_route, p.interface_generation or p.session_id
        return None

    def _channel_long_goal_offers(self, scope):
        rows = {}
        for goal in tuple(self.goals.values()):
            binding = goal.speech
            if (binding is not None and binding.talk is not None
                    and self._binding_channel_scope(binding) == scope and self.talk_available(binding)):
                condition = TalkDeliveryCondition.from_binding(binding)
                rows.setdefault(condition, []).append(goal)
        return rows

    def will_observation_sequence(self):
        p = self.perception
        if not channel_scope(self.long_goal_scope()):
            return p.body_sequence
        binding = self._will_channel_binding
        # E2 exposes accepted order across independent sources. The legacy
        # standalone World has its single ordinary Perception sequence.
        return (getattr(p, "accepted_order", p.sequence)
                if getattr(binding, "channel", None) is not None else p.sequence)

    def note_talk_delivery(self, binding, event, *, epoch):
        """Existing accepted SPEECH_SENT only. No content/response truth inferred."""
        p = self.perception
        scope = self._binding_channel_scope(binding)
        body = event.get("payload", {})
        target = binding.talk
        if (not channel_scope(scope) or scope != self.long_goal_scope()
                or p.body_epoch != epoch or event.get("session_id") != p.session_id
                or event.get("event_type") != "SPEECH_SENT" or event.get("source") != "Execution"
                or body.get("route") != target.route or body.get("speech_sequence") != binding.speech.sequence
                or body.get("audience_kind") != target.audience.kind
                or tuple(body.get("audience_members", ())) != target.audience.actors
                or body.get("segment_index") != 1):
            return False
        channel = getattr(binding, "channel", None)
        if channel is not None and body.get("channel_generation") != channel.generation:
            return False
        episode, witness = body.get("talk_episode"), event.get("event_id")
        condition = TalkDeliveryCondition.from_binding(binding)
        sequence = self.will_observation_sequence()
        changed = self.long_goals.observe_delivery(scope, condition, episode, witness, sequence)
        self.will.bind(scope)
        self.will.note_delivery(episode, sequence, scope)
        if changed:
            self.will.revision += 1
        before = self.goals.get(WILL_GOAL)
        self._publish_will(sequence)
        return self.refresh_long_goals() or changed or before != self.goals.get(WILL_GOAL)

    def reviewed_goal(self, evidence):
        """A review can describe old evidence even after its original motive ends."""
        if (not isinstance(evidence, FailureEvidence) or evidence.strategy.recipe[0] != "purpose"
                or evidence.strategy.scope != self.motive_scope()):
            return None
        if self.threat_active() or self.witnessed_danger() or not self.purpose_review_current(evidence):
            return None
        return self.goals.get(evidence.strategy.goal_id)

    def long_goal_options(self, *, review_goal=None, wanted_subjects=(), relevant_cell=None,
                          review_inventory_subject=None):
        """Present bounded factual conditions, never inferred execution authority."""
        frame = self.perception.body_frame
        scope = self.long_goal_scope()
        if channel_scope(scope):
            return tuple(self._channel_long_goal_offers(scope))[:32]
        if frame is None or scope is None:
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
                 if r.type == "Inventory" and type(r.value) is int
                 and (r.value > 0 or r.subject == review_inventory_subject)}
        # A prior typed inventory purpose may be empty now. Re-offer its
        # condition only with a current inventory observation or a qualified
        # catalog/rule in this Body, never from the persisted scope alone.
        if review_inventory_subject is not None:
            rules = (*frame.production_rules, *(frame.production_catalog.for_products((review_inventory_subject,))
                      if frame.production_catalog is not None else ()))
            names.update(rule.product for rule in rules if rule.operation in self.operations
                         and rule.product == review_inventory_subject
                         and type(self._current_inventory(rule.product)) is int)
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
        if channel_scope(source.long_goal_scope):
            if any(c not in self._channel_long_goal_offers(source.long_goal_scope)
                   for c in proposal.conditions):
                return False
        else:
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
            if channel_scope(source.long_goal_scope):
                self.will.observe_channel_possibilities(self._channel_long_goal_offers(source.long_goal_scope))
            else:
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
        if channel_scope(scope):
            available = self._channel_long_goal_offers(scope)
            self.will.bind(scope)
            if any(row.get("will_mode") and row["state"] in ("PURPOSE_ONLY", "REVIEW_REQUIRED")
                   for row in self.long_goals.view()):
                self.will.observe_channel_possibilities(available)
            changed = self.long_goals.observe_channel(scope, available)
        else:
            changed = self.long_goals.observe(p.body_frame, scope) if p.body_frame is not None else False
        sequence = self.will_observation_sequence()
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
                self.replace(Goal(key, strength, "長期目的の条件: "+json.dumps(condition.view(),ensure_ascii=False,separators=(",",":")), sequence))
                changed = True
        for key in self._long_goal_keys - keys:
            goal = self.goals.get(key)
            if goal is not None:
                self.replace(replace(goal, strength=0, sequence=sequence))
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
                              "長期目的の現在条件や不足材料を見直したい", sequence))
            changed = True
        return self.refresh_resource_needs() or changed

    def long_goal_review_basis(self):
        """Only a material contradiction or a previously invalidated intention.
        Unknown/while-growing/ACTIVE body competition are not a failed plan.
        """
        p, frame = self.perception, self.perception.body_frame
        scope = self.long_goal_scope()
        if frame is None or frame.body_change is not None or scope is None:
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
            if channel_scope(scope):
                # Loss of a floor is not disproof and must not busy-loop QUESTION.
                continue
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
        scope = self.long_goal_scope()
        if channel_scope(scope):
            rows = []
            offers = self._channel_long_goal_offers(scope)
            for condition in self.long_goals.pending_conditions(scope):
                motive = self.goals.get(self._long_goal_key(condition))
                if motive is None:
                    continue
                for goal in offers.get(condition, ()):
                    rows.append(Candidate(Skill("TALK", "CHAT", "Speech", goal.goal_id,
                                                profile="AUTOMATIC"),
                                          motive.goal_id, motive.strength, goal.speech))
            return tuple(rows)
        if (frame is None or scope is None or not p.body_available
                or p.get("Sleeping").state.value == 1 or p.get("Resting").state.value == 1):
            return ()
        rows = []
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

    def look_observation_basis(self, target):
        return self.exploration.look_observation_basis(target) if self.exploration is not None else None

    def reconsider_movement_observation(self, *, exhausted=False):
        p, frame = self.perception, self.perception.body_frame
        # Reuse supported LOOK and its current exact Body target. No
        # history is discarded and no movement is admitted.
        if (self.exploration is None or not self.frontier or frame is None
                or not p.body_available or self.threat_active() or not self.danger_clear()
                or p.get("Stationary").state.value != 1
                or p.get("Resting").state.value == 1 or p.get("Sleeping").state.value == 1
                or "LOOK" not in self.operations or frame.look_focus is None
                or (not exhausted and walk_grant(p) is not None)):
            return False
        view = frame.look_focus
        # UNKNOWN and independently qualified frontiers have different
        # evidence. A BLOCKED direction is never promoted into an exit.
        by_direction = {row.control: ("unresolved", row.meaning)
                        for row in frame.move_intent_directions if row.status == "UNKNOWN"}
        if (exhausted and self.area is not None and AREA_GOAL in self.goals
                and self.area.has_unexamined_area() and walk_grant(p) is not None):
            for attempt in self.area.move_attempts(frame):
                if (attempt.control not in by_direction
                        and self.area.boundary_distance(attempt) is not None):
                    by_direction[attempt.control] = ("frontier", attempt.heading, attempt.evidence)
        bases = {target: by_direction.get(view.direction_for(target))
                 for target in look_targets(p)}
        return self.exploration.reconsider_look(p, self.operations, bases, exhausted=exhausted)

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

    def _publish_will(self, sequence):
        if not self.question_enabled:
            return
        current = self.goals.get(WILL_GOAL)
        if (current is None or self._interest_closed.get(WILL_GOAL, -1) >= current.sequence):
            evidence = self.will.take()
            if evidence is not None:
                self.replace(Goal(WILL_GOAL, .18, "これからどうなりたいか考えたい",
                                  sequence, will_evidence=evidence))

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
            self._publish_will(frame.sequence)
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
        intent_scope = self.long_goal_scope()
        return RunningQuestion(goal, self.perception.body_epoch, world,
                               opening_sequence=opening, missing_target=missing_target,
                               channel_scope=(intent_scope if goal.goal_id in (WILL_GOAL, LONG_GOAL_REVIEW)
                                              and channel_scope(intent_scope) else None))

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
        if binding.channel_scope is not None:
            if (not self.question_enabled or p.body_epoch != binding.body_epoch
                    or self.long_goal_scope() != binding.channel_scope):
                return "HARD_CONTEXT_CHANGED"
            return None if self._interest_present(binding.goal, frame) else "OBSERVATION_UNSAMPLED"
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
                # Exploration coverage is optional for a retreat. An independently
                # granted Body direction and observed escape vector remain valid
                # even if the area cannot yet attach its local search attempt.
                if attempt is not None and self.area.repeated_search(
                        attempt, goal.goal_id, frame):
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
