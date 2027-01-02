"""Bounded compilation of current, recent and retrieved context for selected cognition."""

import asyncio
import json
import logging
import sqlite3
from collections import Counter
from dataclasses import replace
from hashlib import sha256
from string import ascii_uppercase

from . import dev_trace as trace
from .action_learning import ACTION_ALIASES
from .agro import AGRO_OPERATIONS
from .area_exploration import IDLE_VIEW
from .body_facts import (
    _RECIPE_INPUTS,
    THREAT_SIGNALS,
    observed_materials,
    observed_resource,
    subject_move_witness,
    walk_grant,
)
from .budget import QuestionDepth, ThinkInputBudget
from .capability import (
    FOOD_NEED_GOALS,
    FOOD_NEEDS,
    RESERVE_FOOD_NEED,
    Candidate,
    Skill,
    active_target,
    aggregate_candidates,
)
from .chat import (
    accepted_dialogue_input,
    correlated_dialogue_quote,
    current_speech_view,
    recent_dialogue,
)
from .creation import CREATE_GOALS, RECIPES, creation_targets, placement_product, recipe_product
from .dialogue_memory import viewer_fact_views
from .disclosure import SharedContext, grant_digest
from .dream_experience import related_outcome_pair
from .experience_confidence import OBSERVED_HALF_LIFE_MS, decayed_weight
from .external_knowledge import matches_prediction as external_prediction_matches
from .failure_review import FailureEvidence
from .look import LookEntity, focus_prompt
from .memory import RETRIEVED_LIMIT, attributed_scope, experience_topic
from .menu import MENU_OPERATIONS
from .observations import observed_entity_kind, operation_ready
from .prerequisites import RequirementOption
from .recent import remember_recent
from .release import drop_targets
from .route_construction import RouteObstruction, ShelterReview, TerrainChoice
from .schema import (
    CURIOSITY_GOAL,
    EXPERIMENT_GOAL,
    HOME_GOAL,
    INTRINSIC_QUESTION_GOALS,
    LONG_GOAL_REVIEW,
    RETREAT_MOTIVE,
    WORK_GOALS,
    Schema,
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
from .survival import BREATHING_GOAL, COMBAT_GOAL, RECOVERY_GOAL, REST_GOAL, SLEEP_GOAL, THREAT_GOAL
from .talk import talk_perspective, talk_view
from .talk_recall import RecallCandidate, related_candidates, talk_search_terms
from .think import DreamInput, ImagineInput, NeedTargetType, QuestionInput, ReplyInput
from .understanding_recall import UnderstandingIndex, internal_note, select_note
from .walk import ROUTE_START_REFUSALS, SUBJECT_START_REFUSALS, valid_route_key
from .will import WILL_GOAL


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

    def __init__(self, state, capability, *, disclosure=None, chat_expressions=(), world_disclosure=None):
        self.state = state
        self.capability = capability
        if disclosure is not None:
            disclosure.validate(state)
        self.disclosure = disclosure
        self.world_disclosure = world_disclosure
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
        self.decision_screens = {}  # bounded, anonymous latest screen per stage; no authority
        self.unchanged_opportunity_observations = 0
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
        self._dream_dialogue_cache = (None, ())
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
            elif skill.operation == "LOOK":
                basis = cap.look_observation_basis(target)
                if basis is not None:
                    target = (target, basis)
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
            self.unchanged_opportunity_observations += 1
            return None
        self._body_opportunity_input = source
        choices = self.presentable(observe_defer=True)
        # Exhausting a page does not extinguish curiosity. Only a lawful,
        # unspent observation of a related physical premise may reopen it.
        recovered = False
        if (not choices and not occupied and not authority_held and p.cognitive_available
                and cap.reconsider_movement_observation(exhausted=True)):
            choices = self.presentable(observe_defer=True)
            recovered = bool(choices)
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
                           intent_presentable=sum(c.move_intent is not None for c in choices),
                           presentable=len(choices), observation_reopened=recovered)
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
        opened |= recovered or bool(hinted and p.cognitive_available and choices)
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
        self._note_decision_screen("opportunity", dict(
            reason="OPENED" if opened else "NO_FITTED_CHOICE" if not choices else "NO_NEW_EVIDENCE",
            qualified=len(choices), recovered=recovered, body_available=p.body_available,
            authority_held=authority_held,
            directions_unknown=sum(row.status == "UNKNOWN" for row in frame.move_intent_directions),
            directions_blocked=sum(row.status == "BLOCKED" for row in frame.move_intent_directions),
            directions_qualified=len(walk.frontiers) if walk is not None and walk_grant(p) is not None else 0,
            stationary=p.get("Stationary").state.value,
            move_block=self._blocked_reason("MOVE"),
            threat=cap.threat_active()))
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
                                          or self._dream_experiences(dream) or self._dream_dialogue(dream)):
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
            plans = tuple(row for row in cap.long_goals.view() if row["plan_id"] in pending)
            # Preserve priority for an actual Will; an older ordinary plan
            # also requires its exact focus in the required input, not only
            # an optional alias that may disappear in a bounded question.
            focus = next((row for row in plans if row.get("will_mode")), plans[0] if plans else None)
            if focus is not None:
                data.update(long_goal_plans=[focus], long_goal_plan_ids=[focus["plan_id"]])
                if focus.get("will_mode"):
                    data["will_plan_ids"] = [focus["plan_id"]]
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
        # Historical handoff witness is optional and never a current grant.
        if candidate.goal_id == LONG_GOAL_REVIEW and data.get("long_goal_plan_ids"):
            history = cap.long_goals.progress_history(data["long_goal_plan_ids"][0])
            if history and tuple(history[-1]["scope"]) != cap.long_goal_scope():
                last = history[-1]["condition"]
                summary = {"kind":last["kind"], "status":"HISTORICAL_NOT_CURRENT"}
                if last["kind"] != "talk_sent":
                    summary["subject"] = last["subject"]
                progress = dict(count=len(history), last=summary)
                if len(self._think_text(dict(data, prior_goal_progress=progress))) <= max_chars:
                    data["prior_goal_progress"] = progress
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
        action_refs = ()
        analogy_ref = None
        route_review = isinstance(goal.review, RouteObstruction)
        wanted, relevant_cell = self._question_relevance(goal, candidate)
        review_inventory_subject = None
        if candidate.goal_id == LONG_GOAL_REVIEW and data.get("long_goal_plans"):
            # A saved condition is relevance, never a current grant. Do not
            # import its old coordinates. Current Body facts qualify aliases.
            current_condition = data["long_goal_plans"][0]["current"]
            if current_condition and current_condition["kind"] == "inventory":
                review_inventory_subject = current_condition["subject"]
                wanted = wanted | {review_inventory_subject}
        if not minimum and recall_scope is not None:
            # Select only the current question's typed subject or cell before
            # speculative choices/attributed advice absorb optional budget.
            # Broader positively reobserved edited cells stay eligible as a
            # fallback for feature questions without an explicit cell.
            subjects = tuple(pair for pair in cap.action_recall_subjects() if pair[1] in wanted)
            frame = p.body_frame
            wanted_blocks = () if frame is None or frame.observed_objects is None else tuple(
                block.key[:3] for block in frame.observed_objects.blocks if block.block in wanted)
            cells = tuple(cell for cell in cap.action_recall_cells()
                          if cell == relevant_cell or cell in wanted_blocks)
            actions = cap.memory.action_verification_candidates(recall_scope, subjects, cells=cells)
            inspections = (cap.memory.verification_candidates(
                recall_scope, frame.observed_objects) if cells and frame is not None else ())
            related = (*actions, *(row for row in inspections if tuple(row["cell"]) in cells))
            # A positively reobserved edited cell can still inform a broader
            # environment-feature question with no explicit cell/subject.
            # Keep the original exact-cell path after the typed purpose match.
            if not related:
                related = cap.memory.action_verification_candidates(
                    recall_scope, (), cells=cap.action_recall_cells())
            for knowledge in related:
                if len(self._think_text(dict(data, retrieved_verification=knowledge))) <= max_chars:
                    data["retrieved_verification"] = knowledge
                    knowledge_refs = (knowledge["record_id"],)
                    break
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
                **({"review_inventory_subject": review_inventory_subject}
                   if review_inventory_subject is not None else {}),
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
            if first_round and (will_enabled or will_plan_ids or candidate.goal_id == LONG_GOAL_REVIEW):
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
                pertinent = tuple(probe for probe in probes
                                  if probe.subject in wanted or probe.cell is not None
                                  and (probe.cell == relevant_cell or route_review
                                       and probe.operation in {"DIG", "PLACE"}))
                analogues = getattr(cap.memory, "action_analogy_candidates", None)
                if not minimum and not knowledge_refs and recall_scope is not None and callable(analogues):
                    for knowledge, probe in analogues(recall_scope, pertinent):
                        if len(self._think_text(dict(data, retrieved_verification=knowledge))) <= max_chars:
                            data["retrieved_verification"] = knowledge
                            knowledge_refs = (knowledge["record_id"],)
                            analogy_ref = (knowledge["record_id"], probe)
                            break
                # An older Body/session can contribute a related measurement,
                # not a current writable knowledge alias. Keep both positive
                # and contrary evidence ahead of additional optional offers.
                if not minimum and recall_scope is not None:
                    historical = getattr(cap.memory, "related_verified_actions", None)
                    inspections = getattr(cap.memory, "related_verified_inspections", None)
                    focus = dict(goal.view())
                    if goal.observed_kind is not None:
                        focus["observed_nearby_kind"] = goal.observed_kind
                    if candidate.missing_target is not None:
                        focus["missing_target"] = candidate.missing_target.view()
                    prior = historical(recall_scope, pertinent) if callable(historical) else ()
                    if callable(inspections):
                        prior += inspections(recall_scope, focus)
                    for row in prior:
                        if row["record_id"] in knowledge_refs:
                            continue
                        rows = [*data.get("prior_verified_measurements", ()), row]
                        if len(rows) > RETRIEVED_LIMIT:
                            break
                        if len(self._think_text(dict(data, prior_verified_measurements=rows))) <= max_chars:
                            data["prior_verified_measurements"] = rows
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
        understanding = getattr(self.state, "understanding", None)
        pertinent_entries = self._understanding_relevance().select(
            tags=(goal.goal_id, candidate.skill.skill_id, candidate.skill.operation),
            subjects=tuple(wanted) + (candidate.skill.target, candidate.observed_target_kind, goal.observed_kind),
            text=(goal.description,), evidence_ids=tuple(knowledge_refs),
        ) if not minimum and understanding is not None else ()
        if knowledge_refs:
            revision = understanding.revision
            data["understanding"] = []
            for entry in pertinent_entries:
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
            # Related notes are advisory interpretation, not writable aliases.
            # Preserve stronger independently grounded analogies and avoid duplicate notes.
            seen = set(presented) | {row["id"] for row in data.get("related_understanding", ())}
            for entry in pertinent_entries:
                if entry["id"] in seen or entry.get("source") == "INITIAL":
                    continue
                row = dict(internal_note(entry), scope_relationship="HISTORICAL_CURRENT_CONDITIONS_UNVERIFIED")
                new = [*data.get("related_understanding", ()), row]
                if len(new) > RETRIEVED_LIMIT:
                    break
                if len(self._think_text(dict(data, related_understanding=new))) <= max_chars:
                    data["related_understanding"] = new
                    seen.add(entry["id"])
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
        prior = [row for row in data.get("prior_verified_measurements", ())
                 if row["record_id"] not in (*knowledge_refs, *external_knowledge_refs)]
        if prior:
            data["prior_verified_measurements"] = prior
        else:
            data.pop("prior_verified_measurements", None)
        prompt = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        trace.emit("context.question_options", run_id=ref.run_id, request_id=ref.request_id,
                   input_chars=len(prompt), budget_chars=max_chars, minimum=minimum,
                   recent_thought_fitted=bool(data.get("recent_thought")),
                   action_available=len(available_probes), action_eligible=len(probes),
                   action_fitted=len(action_refs),
                   action_budget_misses=len(action_budget_misses-set(dict(action_refs).values())),
                   internal_knowledge_fitted=len(knowledge_refs),
                   prior_verified_measurements_fitted=len(data.get("prior_verified_measurements", ())),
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
            ref, candidate.goal_id, candidate.question_opening,
            cap.will_observation_sequence() if candidate.goal_id in (WILL_GOAL, LONG_GOAL_REVIEW)
            else p.body_sequence, prompt,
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
            prior_verified_measurement_refs=tuple(row["record_id"] for row in prior),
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
            for entry in self._understanding_relevance().select(
                    tags=(goal.goal_id, candidate.skill.skill_id), subjects=(goal.idle_landmark.label,),
                    text=(goal.description,))[:2]:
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

    def _dream_dialogue(self, candidate):
        cap, p = self.capability, self.capability.perception
        key = (p.session_id, p.body_epoch, candidate.skill.target)
        if self._dream_dialogue_cache[0] != key:
            rows = ()
            read = getattr(cap.memory, "dream_dialogue_candidates", None)
            generation = getattr(self.state, "generation", None)
            if callable(read) and type(generation) is int:
                try:
                    rows = tuple(read(p.session_id, generation))[:1]
                except sqlite3.Error:
                    logging.warning("DREAM dialogue projection unavailable")
            # Alternate with actual physical reviews if both kinds are pending.
            # No periodic timer and no second DREAM call per review opening.
            history = getattr(getattr(self.state, "continuity", None), "history", ())
            previous = next((e["payload"] for e in reversed(history)
                             if e["event_type"] == "RUN_ENDED"
                             and e["payload"].get("skill_id") == "DREAM"
                             and e["payload"].get("outcome") == "SUCCESS"), {})
            if rows and previous.get("dream_reviewed_dialogue") and self._dream_experiences(candidate):
                rows = ()
            self._dream_dialogue_cache = key, rows
        return self._dream_dialogue_cache[1]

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
        dialogue = self._dream_dialogue(candidate)
        if dialogue:
            review = dict(data, dialogue={"dialogue:1": dialogue[0].view()})
            if len(self._think_text(review)) <= max_chars:
                return DreamInput(
                    ref, sleep.opening_sequence if sleep is not None else cap.rest_opening,
                    p.body_sequence, self.state.understanding.revision,
                    frozenset(), self._think_text(review), dialogue_ref=dialogue[0])
        experiences = self._dream_experiences(candidate)
        if not entries and not experiences:
            if dialogue:
                raise ThinkInputBudget
            return None

        # The original two-item budget applies to the combined review, not
        # two new experiences in addition to two old notes. Give one unreviewed
        # experience precedence, then combine it with an existing understanding
        # if it fits. No new cognition level or periodic inference.
        raw_rows = [("experience", e) for e in experiences]
        # A related success/failure pair is a useful counterexample candidate,
        # not proof of identical circumstances. Preserve both when their
        # bounded inputs fit; otherwise the ordinary review still works.
        paired = len(experiences) == 2 and related_outcome_pair(*experiences)
        rows = (raw_rows + [("subject", e) for e in entries] if paired else
                raw_rows[:1] + [("subject", e) for e in entries] + raw_rows[1:])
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
        if paired and len(refs) == 2:
            # Give the model related evidence, not a claim of equivalent
            # bodies, contexts, or causal effect.
            comparison = {"support_and_counterexample_candidates":[alias for alias,_ in refs],
                          "applicability":"CONDITIONS_NOT_PROVEN_EQUIVALENT"}
            if len(self._think_text(dict(data, evidence_comparison=comparison))) <= max_chars:
                data["evidence_comparison"] = comparison
        return DreamInput(
            ref, sleep.opening_sequence if sleep is not None else cap.rest_opening,
            p.body_sequence, self.state.understanding.revision,
            frozenset(e["id"] for e in data["subjects"]), self._think_text(data),
            experience_refs=refs,
        )

    def disclosure_for(self, binding):
        channel = binding.channel
        if channel is None or channel.kind == "EXTERNAL":
            return self.disclosure
        # Explicit public World reply configuration authorizes a local line,
        # not the external Studio grant or its private memory. An optional
        # trusted owner policy may supply a grant only for this exact route.
        grant = self.world_disclosure(channel) if self.world_disclosure is not None else None
        if grant is None:
            grant = SharedContext(self.state.self_id, self.state.soul.version)
        if type(grant) is not SharedContext or grant.relationship_scope not in (None, channel.route):
            raise ValueError("invalid World-local speech grant")
        grant.validate(self.state)
        return grant

    def expressions_for(self, binding):
        return () if binding.channel is not None and binding.channel.kind == "WORLD" else self.chat_expressions

    def _live_activity(self, binding=None):
        p = self.capability.perception
        if binding is not None and binding.channel is not None and binding.channel.kind == "WORLD":
            return None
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
        if self.disclosure_for(binding) is not None:
            data = dict(profile="THINK_REPLY", speech=current_speech_view(binding) if binding.talk is not None else binding.speech.text,
                        current=self._shared_current(live_activity), soul=self.state.soul.text,
                        dialogue_scope=dialogue_scope(binding.speech),
                        understanding=[], shared_knowledge=[], shared_experience=[])
            expressions = self.expressions_for(binding)
            if expressions:
                data["available_expressions"] = list(expressions)
            if binding.talk is not None:
                data["talk"] = talk_view(binding.talk, talk_prior, talk_remaining or 1)
                data["perspective"] = talk_perspective(binding.talk, binding.speech.speaker)
                if self._talk_recall_kinds(binding):
                    # Admission estimates reserve the existing result envelope.
                    # Without a snapshot, no evidence has been presented.
                    data["recall"] = dict(available=False,kinds=[],level_filter=False,
                                          kind="RELATED",status="OMITTED")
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
        grant = self.disclosure_for(binding)
        if binding.talk is None or grant is None:
            return ()
        return tuple(kind for kind,refs in (("EXPERIENCE",grant.experience_refs or grant.session_experiences),
                    ("KNOWLEDGE",grant.knowledge_refs),("UNDERSTANDING",grant.understanding_refs),
                    ("WILL",grant.will_refs)) if refs)

    def _state_recall_candidates(self, grant, kind):
        if kind == "UNDERSTANDING":
            refs = dict(grant.understanding_refs)
            for row in self.state.understanding.entries:
                projection = {key:row[key] for key in ("id","text","lenses","epistemic_status")}
                if refs.get(row["id"]) != grant_digest(projection):
                    continue
                fact = SharedRecallFact("UNDERSTANDING",row["text"],row["epistemic_status"],
                                        "CURRENT","Understanding",lenses=tuple(row["lenses"]))
                yield RecallCandidate(kind, fact.view(), (*row["lenses"], *row.get("goal_tags", ())),
                                      (row["text"], *row["lenses"]), timestamp=row["updated_at"],
                                      identity=(row["id"],))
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
                                          generation=getattr(self.state,"generation",None), disclosure=grant)

    def _related_talk_snapshot(self, binding):
        kinds = self._talk_recall_kinds(binding)
        if not kinds:
            return None
        grant = self.disclosure_for(binding)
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
        semantic = (memory.semantic_recall if grant == self.disclosure and getattr(memory,"semantic_recall_ready",False) else None)
        return rows, terms, previous, speech, query, semantic, grant

    def _rank_related_talk(self, binding, snapshot):
        if snapshot is None or isinstance(snapshot,TalkRecall):
            return snapshot
        rows, terms, previous, speech, query, semantic, grant = snapshot
        observations, facts, current_refs = [], [], []
        for candidate in related_candidates(rows, terms, previous, limit=MAX_SHARED_OBSERVATIONS,
                                            source_text=speech, semantic=semantic, semantic_text=query):
            before = len(facts)
            self._append_recall_projection(candidate.projection, observations, facts)
            if len(facts) > before and candidate.kind in ("UNDERSTANDING", "WILL"):
                current_refs.append((before, candidate.identity[0]))
        return TalkRecall("RELATED", tuple(observations), tuple(facts), binding, grant,
                          state_fact_refs=tuple(current_refs))

    def _state_fact_current(self, kind, ident, grant, fact):
        # Validate only the already selected exact state fact by owner digest.
        # A later segment never searches for a replacement or re-ranks Memory.
        view = fact.view()
        view.pop("retrieval_basis", None)
        return any(row.identity == (ident,) and row.projection == view
                   for row in self._state_recall_candidates(grant, kind))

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
            dialogue_inputs = (dict(data, dialogue={"dialogue:1": item.view()})
                               for item in self._dream_dialogue(candidate))
            return min((*subject_inputs, *experience_inputs, *dialogue_inputs),
                       key=lambda row: len(self._think_text(row)), default=None)
        return None

    @staticmethod
    def think_slot(candidate):
        return candidate.skill.skill_id, candidate.goal_id, candidate.question_depth

    @staticmethod
    def think_opening(candidate):
        return (candidate.skill.target, candidate.question_opening,
                candidate.speech.source_key if candidate.speech is not None else None)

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
        if self.parallel_interface and not self.capability.perception.channel_current(binding):
            return None
        grant = self.disclosure_for(binding)
        expressions = self.expressions_for(binding)
        live_activity = self._live_activity(binding) if binding.talk is not None else None
        data = self._reply_data(binding, talk_prior=talk_prior, talk_remaining=talk_remaining,
                                live_activity=live_activity)

        if talk_recall is not None and (type(talk_recall) is not TalkRecall
                or not self._talk_recall_kinds(binding)
                or talk_recall.binding != binding or talk_recall.disclosure != grant):
            raise ValueError("invalid TALK recall context")
        if talk_recall is not None:
            data["recall"]["status"] = (
                "UNAVAILABLE" if talk_recall.unavailable else
                "OMITTED" if (talk_recall.observations or talk_recall.facts) else "NO_MATCH")
        recall_kind = data.get("recall", {}).get("kind")
        recall_status = data.get("recall", {}).get("status")
        self._require_think_input(data, max_chars)

        def render():
            return self._think_text(data)

        included = set()
        if grant is not None:
            observations = []
            recall_facts = []
            relationship = None
            dialogue = []
            quote = None
            facts = []
            source_event = accepted_dialogue_input(binding, self.state.continuity.history)
            scope = grant.relationship_scope
            read_enabled = bool(source_event is not None and scope is not None
                                and grant.self_id == self.state.self_id
                                and scope == binding.speech.route
                                and source_event["payload"].get("relationship") is True
                                and (binding.talk is None or
                                    binding.talk.audience.kind == "INDIVIDUAL"
                                    and binding.talk.audience.actors == (binding.speech.speaker,)))
            # The same exact accepted source keeps its earlier authorized
            # viewer facts during continuation. Only the first segment may
            # propose a new self-report.
            claim_enabled = read_enabled and not talk_prior and (not minimum or binding.talk is not None)
            retrieve = getattr(self.capability.memory, "dialogue_facts", None)
            if read_enabled and callable(retrieve) and (not minimum or binding.talk is not None):
                for fact in retrieve(binding, disclosure=grant, limit=1 if minimum else 4):
                    facts.append(fact)
                    data["viewer_facts"] = (viewer_fact_views(facts) if binding.talk is not None else [item.view() for item in facts])
                    if len(render()) > max_chars:
                        facts.pop()
                        if facts:
                            data["viewer_facts"] = (viewer_fact_views(facts) if binding.talk is not None else [item.view() for item in facts])
                        else:
                            data.pop("viewer_facts")
                        break
            if not minimum:
                # Selected evidence follows the bounded viewer reports and
                # precedes optional conversation history and relationship.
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
                    current_refs = dict(talk_recall.state_fact_refs)
                    for index, row in enumerate(talk_recall.facts):
                        if row.kind in ("UNDERSTANDING", "WILL") and not self._state_fact_current(
                                row.kind, current_refs.get(index), grant, row):
                            # A previously retrieved current interpretation is
                            # not necessarily still current. Omit rather than
                            # invent a fresh reading or perform another search.
                            continue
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
                        grant.experience_refs, session_id=binding.session_id,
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
                    binding, disclosure=grant, recent=self.state.continuity.history,
                )
                if relationship is not None:
                    data["relationship"] = relationship.view()
                    if len(render()) > max_chars:
                        data.pop("relationship")
                        relationship = None
            return ReplyInput(ref, binding, render(), understanding.revision, frozenset(),
                              shared_context=True, shared_observations=tuple(observations),
                              shared_relationship=relationship, chat_expressions=expressions,
                              recent_dialogue=tuple(dialogue), viewer_facts=tuple(facts), dialogue_quote=quote,
                              dialogue_claim_enabled=claim_enabled,
                              dialogue_read_enabled=read_enabled and binding.talk is not None,
                              talk_prior=talk_prior, talk_remaining=talk_remaining,
                              recall_kind=recall_kind,
                              recall_status=recall_status, recall_facts=tuple(recall_facts),
                              live_activity=live_activity)
        if not minimum:
            for entry in self._understanding_relevance().select(tags=("TALK",),
                                         text=(binding.speech.text,)):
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
            or data.get("recent_dialogue") or len(data.get("viewer_facts", ())) > 1 or data.get("dialogue_evidence")
            or (getattr(request, "dialogue_claim_enabled", False) and request.binding.talk is None)
            or data.get("observed_objects")
            or data.get("recent_experience") or data.get("retrieved_experience")
            or data.get("retrieved_verification") or data.get("recent_thought") or data.get("classification_offer") or data.get("observed_inventory")
            or data.get("action_options") or data.get("retrieved_hypotheses") or data.get("external_knowledge")
            or data.get("prior_verified_measurements")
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
                 exclusions=None, respect_defer=False, observe_defer=False, counts=None):
        cap = self.capability
        options = {}
        extracted = []

        def reject(candidate, reason):
            if counts is not None:
                counts[reason] += 1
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
                if counts is not None:
                    counts["GENERATED"] += 1
                # The shared E0 interface only exposes the ordinary bound
                # conversation. Private THINK profiles are not compiled into
                # a shared request; a viewer cannot enable those profiles.
                if self.shared_only and (
                    candidate.speech is None or candidate.skill.operation != "CHAT"
                ) and not (candidate.goal_id in (WILL_GOAL, LONG_GOAL_REVIEW)
                           and candidate.skill.skill_id == "QUESTION"
                           and cap.current_will_channel_scope() is not None):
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
                            or self._dream_experiences(candidate) or self._dream_dialogue(candidate))
                ):
                    reject(candidate, "DREAM_ATTEMPTED_OR_NO_SUBJECT")
                    continue
                if pick is None and (last := self._excluded_repeat(candidate, current, recent)) is not None:
                    reject(candidate, "REPEAT_" + last["reason"])
                    continue
                eligible_options.append(prepare_interrupt(candidate))

        eligible_options = []
        add(candidates)
        before_aggregate = len(eligible_options)
        eligible_options = aggregate_candidates(eligible_options)
        if counts is not None:
            counts["AGGREGATED_DUPLICATE"] += before_aggregate - len(eligible_options)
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
                if counts is not None:
                    counts["DEFERRED_PRESET"] += len(retained) - len(eligible_options)
        if pick is None and goal_limit is not None:
            # Goals with no bound option do not spend an ordinary slot.
            if eligible_options and all(c.speech is not None and c.speech.talk is not None for c in eligible_options):
                goal_limit = max(goal_limit, 4)
            chosen = set(self._ranked_option_goals(eligible_options, basis)[:goal_limit])
            if counts is not None:
                counts["GOAL_LIMIT"] += sum(c.goal_id not in chosen for c in eligible_options)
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
            if counts is not None:
                counts["IDENTIFIER_LIMIT"] += len(eligible_options) - (len(ascii_uppercase) - 1)
            eligible_options = [eligible_options[i] for i in sorted(first[:len(ascii_uppercase) - 1])]
        options.update(zip(ascii_uppercase[:-1], eligible_options, strict=False))
        return options, extracted

    def _note_decision_screen(self, stage, screen):
        if self.decision_screens.get(stage) != screen:
            self.decision_screens[stage] = screen
            trace.emit("context.decision_screen", stage=stage, **screen)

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
        stage = "compile" if report else "observation" if observe_defer else None
        counts = Counter() if stage is not None and pick is None else None

        def screen(reason, eligible, fitted=0):
            if counts is not None:
                self._note_decision_screen(stage, dict(reason=reason,
                    goals=len(cap.goals), candidate_goals=len(basis[0]),
                    generated=counts["GENERATED"], eligible=eligible, fitted=fitted,
                    excluded={key: value for key, value in sorted(counts.items())
                              if key != "GENERATED" and value},
                    frontier=getattr(cap, "frontier", False),
                    area_status=getattr(cap, "area_status", ("DISABLED", ()))[0]))

        options, extracted = self._options(
            cap.current(include_episode=True), pick, recent, active, basis=basis,
            retry_from=retry_from, goal_limit=None, exclusions=exclusions, respect_defer=True,
            observe_defer=observe_defer, counts=counts,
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
            screen("NO_CONTEXT_OPTIONS", 0)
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
            screen("SOUL_INPUT_BUDGET", len(choices))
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
            screen("REQUIRED_CONTEXT_INPUT_BUDGET", len(choices))
            if report:
                logging.warning("Required SELECT context exceeds input budget")
                trace.emit("context.blocked", reason="REQUIRED_CONTEXT_INPUT_BUDGET")
            return None
        screen("FITTED", len(choices), sum(c is not None for c in options.values()))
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

    def prepare_understanding(self):
        """Build the disposable CPU index before normal Body/Reflex processing."""
        self._understanding_relevance()

    def _understanding_relevance(self):
        understanding = self.state.understanding
        cached = getattr(self, "_understanding_index", None)
        if (cached is None or cached[0] is not understanding
                or cached[1] != understanding.revision or cached[2] is not understanding.entries):
            previous = cached[3] if cached is not None and cached[0] is understanding else None
            cached = (understanding, understanding.revision, understanding.entries,
                      UnderstandingIndex(understanding.entries, previous=previous))
            self._understanding_index = cached
        return cached[3]

    def _decision_understanding(self, options, *, shared=False):
        candidates = tuple(c for c in options.values() if c is not None)
        tags, subjects, text = [], [], []
        for candidate in candidates:
            tags.extend((candidate.goal_id, candidate.skill.skill_id, candidate.skill.operation,
                         *candidate.motive_refs))
            if candidate.speech is not None:
                binding = candidate.speech
                if binding.talk is not None:
                    text.extend(binding.talk.topic.terms)
                text.extend(word for _, _, word in getattr(binding.speech, "words", ()))
            else:
                subjects.extend((candidate.observed_target_kind, candidate.skill.target))
            goal = self.capability.goals.get(candidate.goal_id)
            if goal is not None:
                text.append(goal.description)
                subjects.append(goal.observed_kind)
        index = self._understanding_relevance()
        allowed = None
        if shared:
            # L1 selection on a shared-only interface sees no private notes.
            # Permission remains the exact original owner digest, not a name match.
            grants = tuple(self.disclosure_for(candidate.speech) for candidate in candidates
                           if candidate.speech is not None)
            if not grants:
                grants = (self.disclosure,)
            refs = set.intersection(*(set(grant.understanding_refs) if grant is not None else set()
                                      for grant in grants))
            allowed = tuple(ident for ident, digest in sorted(refs) if ident in index.by_id
                            and digest == grant_digest(internal_note(index.entries[index.by_id[ident]])))
        return index.select(tags=tuple(tags), subjects=tuple(subjects), text=tuple(text), allowed_ids=allowed)

    def _fit_select_understanding(self, body, options, render, max_chars, *, shared=False):
        included = []
        relevant = self._decision_understanding(options, shared=shared)
        for entry in relevant:
            body["understanding"].append(select_note(entry))
            if len(render()) > max_chars:
                body["understanding"].pop()
                continue
            included.append(entry["id"])
        trace.emit("context.understanding_projection", profile=body["profile"],
                   revision=self.state.understanding.revision, presented_ids=included,
                   status="MATCHED" if included else "OMITTED" if relevant else "NO_MATCH",
                   omitted=len(relevant) - len(included), sensitive=True)

    def compile(self, max_chars, pick=None, *, retry_from=None, minimum=False):
        prepared = self._prepare_select(max_chars, pick, retry_from=retry_from, minimum=minimum)
        if prepared is None:
            return None
        body, options, extracted = prepared
        cap = self.capability

        def render():
            return json.dumps(body, ensure_ascii=False, separators=(",", ":"))

        if minimum:
            return render(), options, extracted
        if self.shared_only or self.parallel_interface and not cap.perception.body_available:
            self._fit_select_understanding(body, options, render, max_chars, shared=True)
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
            self._fit_select_understanding(body, options, render, max_chars)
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
