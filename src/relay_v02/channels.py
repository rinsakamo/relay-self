"""Typed speech provenance, never a second authority or identity store."""
from dataclasses import dataclass
from hashlib import sha256

from .state import nonempty, require


def _bounded(value, size=512):
    return type(value) is str and nonempty(value) and len(value) <= size


@dataclass(frozen=True)
class ChannelRef:
    """A logical route and independently observed connection incarnation."""

    route: str
    generation: str
    kind: str
    visibility: str

    def __post_init__(self):
        require(_bounded(self.route) and _bounded(self.generation, 128)
                and self.kind in ("WORLD", "EXTERNAL")
                and self.visibility in ("PUBLIC", "PRIVATE"), "invalid speech channel")

    def evidence(self):
        return dict(channel_generation=self.generation, channel_kind=self.kind,
                    channel_visibility=self.visibility)

    def view(self):
        return dict(kind=self.kind, visibility=self.visibility,
                    route=sha256(self.route.encode()).hexdigest()[:12])


@dataclass(frozen=True)
class ActorRef:
    """An adapter-proven account, not a user-provided/display name."""

    namespace: str
    account: str

    def __post_init__(self):
        require(_bounded(self.namespace) and _bounded(self.account), "invalid verified actor")

    @property
    def key(self):
        return sha256(repr((self.namespace, self.account)).encode()).hexdigest()


@dataclass(frozen=True)
class ActorLink:
    """Explicit trusted configuration from the account-binding authority.

    No text, donation, displayed name or LLM can create these links.
    """

    actors: tuple[ActorRef, ...]

    def __post_init__(self):
        require(type(self.actors) is tuple and 2 <= len(self.actors) <= 8
                and all(type(a) is ActorRef for a in self.actors)
                and len(set(self.actors)) == len(self.actors), "invalid verified actor linkage")

    @property
    def key(self):
        return sha256(repr(sorted(a.key for a in self.actors)).encode()).hexdigest()


def relationship_keys(actor, links=()):
    if actor is None:
        return ()  # No account evidence; keep route-scoped legacy identity.
    require(type(actor) is ActorRef, "invalid speech actor")
    return next((tuple(a.key for a in link.actors) for link in links if actor in link.actors), (actor.key,))


def channel_identity(binding):
    """Exact source occurrence. Sequence numbers alone are not comparable."""
    speech = binding.speech
    return (binding.session_id, speech.route,
            binding.channel.generation if binding.channel is not None else None,
            speech.sequence)


def channel_fields_valid(payload):
    fields = {"channel_generation", "channel_kind", "channel_visibility"}
    present = set(payload) & fields
    if not present:
        return True
    if present != fields:
        return False
    try:
        ChannelRef(payload["route"], payload["channel_generation"],
                   payload["channel_kind"], payload["channel_visibility"])
        return True
    except (KeyError, TypeError, ValueError):
        return False
