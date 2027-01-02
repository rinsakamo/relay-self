"""Goal motives and schema reactions to observation and accepted experience."""

from dataclasses import asdict, dataclass, replace
from enum import StrEnum
from hashlib import sha256

from .action_assessment import ResourceRequirement
from .action_learning import ActionExperiment
from .agro import AGRO_EFFECTS, AGRO_GOALS, agro_targets, agro_views
from .area_exploration import AREA_GOAL, AREA_STRENGTH
from .body_facts import (
    _CROP_BLOCKS,
    _LEGACY_THREAT,
    _RECIPE_INPUTS,
    _SEED_PLANTS,
    adjacent_target,
    approach_openings,
    home_destination,
    move_target,
    observed_materials,
    observed_resource,
    walk_destination,
)
from .chat import SpeechBinding
from .creation import (
    CREATE_GOALS,
    FIXTURE_PRODUCTS,
    PLACE_PRODUCTS,
    creation_intent,
    creation_targets,
    creation_wanted,
)
from .equipment import (
    EQUIPMENT_GOALS,
    EquipmentView,
    confirmed_equipment_basis,
    equipment_intent,
    equipment_targets,
    replacement_targets,
)
from .home_knowledge import HomeMaintenance
from .imagine import IMAGINE_GOAL, IMAGINE_STRENGTH, IdleLandmark, idle_landmarks
from .look import LOOK_GOAL, LookEntity, LookInterest, look_targets
from .menu import MENU_GOALS, current_menu_targets, menu_item
from .observations import LIMITS, EnvironmentChange, EnvironmentFeature, InspectionAnchor
from .prerequisites import RequirementOption
from .recent import remember_recent
from .release import DROP_GOAL, valid_drop_slot
from .route_construction import TerrainChoice
from .subject_appraisal import SubjectAppraisal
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
from .talk import Audience, TalkTarget, Topic
from .think import ReviewEvidence, TargetNeed
from .walk import APPROACH_GOAL, WALK_STRENGTH, ApproachOpening
from .will import WILL_GOAL, WillEvidence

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
    channel_scope: tuple | None = None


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
        self.speech_binding = lambda frame, speech, target=None: SpeechBinding(frame.session_id, speech, target)
        self.speech_target = lambda frame, speech, audience: TalkTarget(Topic.observed(speech.words), audience, speech.route)
        self.speech_can_talk = lambda _frame, _speech: self.talk_enabled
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
        self._look_rechecked = {}
        self._look_basis = {}
        self._look_witnesses = {}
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
                self._look_rechecked.clear()
                self._look_basis.clear()
                self._look_witnesses.clear()
            if view.witness is not None and self._look_witnesses.get(view.target) != view.witness:
                self._look_witnesses[view.target] = view.witness
                self._look_sampled.add(view.target)
        targets = self.available_looks(perception) if view is not None else ()
        if targets == self._look_target:
            return False
        self._look_target = targets
        self.replace(Goal(LOOK_GOAL, 0.08 if targets else 0.0,
                          "まだ見ていない方向の少し遠くを確かめたい", perception.sequence))
        return True

    def look_observation_basis(self, target):
        return self._look_basis.get(target)

    def reconsider_look(self, perception, operations, bases, *, exhausted=False):
        """Reobserve a sampled direction only for a new, related premise.

        A failed/missing route is not permission to move. Keep coverage and
        other directions intact; repeated Perception ticks and the passage
        of time cannot spend another opportunity on identical evidence.
        """
        if "LOOK" not in operations or not bases:
            return False
        self.observe_look(perception, operations)
        if self.available_looks(perception) and not exhausted:
            return False
        for target in look_targets(perception):
            basis = bases.get(target)
            if (basis is None or target not in self._look_sampled
                    or (target, basis) in self._look_rechecked):
                continue
            remember_recent(self._look_rechecked, (target, basis), True, 256)
            self._look_basis[target] = basis
            self._look_sampled.discard(target)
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
            binding = self.speech_binding(frame, speech)
            key = CHAT_GOAL
            if self.speech_can_talk(frame, speech) and speech.speaker is not None:
                audience = Audience("INDIVIDUAL", (speech.speaker,),
                                    (speech.display_name,) if speech.display_name else ())
                target = self.speech_target(frame, speech, audience)
                binding = self.speech_binding(frame, speech, target)
                key = target.key(speech.sequence)
            strength = 0.5 if question else 0.3
            if binding.talk is not None:
                strength = self.talk_strength(binding, strength)
            self.replace(Goal(key, strength, label, frame.sequence, binding))
            notify()
