"""Current observed Body facts and exact offer/target witnesses; no policy or writer."""

from .agro import CROPS
from .classification_profiles import minecraft_building_profile, minecraft_materials_profile
from .creation import PLACE_PRODUCTS, RECIPES
from .walk import ApproachOpening, valid_route_key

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
