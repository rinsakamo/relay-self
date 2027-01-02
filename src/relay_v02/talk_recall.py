"""Typed, bounded L2 recall over explicitly authorized projections only."""
from dataclasses import dataclass, replace
from unicodedata import category, normalize

from .talk import surface_words

RECALL_KINDS = frozenset(("EXPERIENCE", "KNOWLEDGE", "UNDERSTANDING", "WILL"))
RECALL_FIELDS = ("kind", "topic", "subject", "skill", "world", "outcome")
_KANA_TRANSLATION = {code: code-0x60 for code in range(0x30a1, 0x30f7)}


def _selector(value):
    return value is None or (type(value) is str and 1 <= len(value) <= 128
                             and value.strip() == value
                             and all(category(ch)[0] != "C" and ch not in "\r\n\t" for ch in value))


@dataclass(frozen=True)
class RecallQuery:
    kind: str
    topic: str | None = None
    subject: str | None = None
    skill: str | None = None
    world: str | None = None
    outcome: str | None = None

    def __post_init__(self):
        if (type(self.kind) is not str or self.kind not in RECALL_KINDS
                or not all(_selector(getattr(self, field)) for field in RECALL_FIELDS[1:])
                or (self.kind in ("EXPERIENCE", "KNOWLEDGE")
                    and not any((self.topic, self.subject, self.skill, self.world)))
                or self.outcome not in (None, "SUCCESS", "FAILED")
                or self.kind != "EXPERIENCE" and (self.skill is not None or self.outcome is not None)):
            raise ValueError("invalid recall query")

    @classmethod
    def parse(cls, row):
        if type(row) is not dict or set(row) != set(RECALL_FIELDS):
            raise ValueError("invalid recall query shape")
        return cls(**row)

    def as_dict(self):
        return {field: getattr(self, field) for field in RECALL_FIELDS}

    def matches(self, *, kind, topic=None, subjects=(), skill=None, world=None, outcome=None):
        # All supplied selectors must agree. A category-only query is legal
        # only for explicitly authorized state categories, not broad history.
        return (kind == self.kind
                and (self.topic is None or self.topic == topic)
                and (self.subject is None or self.subject in subjects)
                and (self.skill is None or self.skill == skill)
                and (self.world is None or self.world == world)
                and (self.outcome is None or self.outcome == outcome))


@dataclass(frozen=True)
class RecallCandidate:
    """An already authorized projection and its internal typed search metadata.

    Identity and label provenance stay local; only projection may enter Context.
    """
    kind: str
    projection: dict
    topics: tuple[str, ...] = ()
    subjects: tuple[str, ...] = ()
    skill: str | None = None
    world: str | None = None
    outcome: str | None = None
    timestamp: str = ""
    identity: tuple[str, ...] = ()
    labels: tuple[tuple[str, str, tuple[str, ...]], ...] = ()
    label_level: str | None = None
    # Same-session public type names bound to this exact granted subject.
    local_subject_labels: tuple[tuple[str, tuple[str, ...]], ...] = ()

    def matches(self, query):
        return any(query.matches(kind=self.kind, topic=topic, subjects=self.subjects, skill=self.skill,
                                 world=self.world, outcome=self.outcome)
                   for topic in self.topics or (None,))


def _surface_normalize(value):
    # Script equivalence is only orthographic. No dictionary, synonym,
    # morphological stem, translation or new subject identity.
    return normalize("NFKC", value).casefold().translate(_KANA_TRANSLATION)


def surface_terms(values, *, prose=False):
    """Language-neutral normalized surface evidence, not semantic translation.

    Prose is weaker than an explicit typed label. Short ASCII fragments and
    hiragana-only particles cannot by themselves make a prose match.
    """
    return frozenset(_surface_normalize(word) for value in values if type(value) is str
                     for _, _, word in surface_words(normalize("NFKC", value).casefold())
                     if any(ch.isalnum() for ch in word)
                     and (len(word) > 1 or not word.isascii())
                     and (not prose or not all(0x3040 <= ord(ch) <= 0x309f for ch in word)))


def _label_terms(forms):
    return surface_terms(forms, prose=True) | frozenset(
        _surface_normalize(form) for form in forms
        if len(form) > 1 and all(0x3040 <= ord(ch) <= 0x309f for ch in _surface_normalize(form)))


def talk_search_terms(binding, history):
    """Current selected source is primary. Only a correlated same-viewer reply
    may supply secondary words; never search solely from a previous message.
    """
    target = binding.talk
    speech = binding.speech
    direct = surface_terms((*target.topic.terms, *(word for _, _, word in getattr(speech, "words", ()))))
    previous = frozenset()
    if getattr(speech, "response_to", None):
        # Reuse the accepted same-viewer dialogue projection, whose identity,
        # receipt and route have already been checked by the chat contract.
        from .chat import recent_dialogue

        delivered = next((event for event in reversed(history[-256:])
                          if event.get("session_id") == binding.session_id
                          and event.get("event_type") == "SPEECH_SENT"
                          and event.get("source") == "Execution"
                          and event.get("payload", {}).get("request_id") == speech.response_to
                          and event.get("payload", {}).get("route") == speech.route
                          and event.get("payload", {}).get("target") == speech.speaker), None)
        if delivered is not None:
            sequence = delivered["payload"].get("speech_sequence")
            for exchange in recent_dialogue(binding, history):
                if exchange.speech_sequence == sequence and exchange.output_event_id is not None:
                    previous = surface_terms((exchange.viewer_text,))
                    break
    return direct, previous


def _exact_display_mentions(rows, source_text):
    """Match complete observed names in the selected source, not standalone
    fragments of compound labels. Nested names lose to the longer mention.
    Boundary checks use the existing Unicode surface segmentation only.
    """
    if type(source_text) is not str or not source_text:
        return {}
    surface = normalize("NFKC", source_text).casefold()
    text = _surface_normalize(surface)
    boundaries = {0, len(text)}
    # Preserve the original script boundaries, not the merged kana run.
    for start, stop, _ in surface_words(surface):
        boundaries.update((start, stop))
    spans = {}
    for index, row in enumerate(rows):
        # Canonical multi-part type identifiers provide complete names as
        # well (e.g. identifier components separated by underscores). They
        # are not a translated name, and never merge World identities.
        canonical = tuple((key, (key, key.replace("_"," "))) for key in row.subjects
                          if row.kind in ("EXPERIENCE","KNOWLEDGE"))
        for key, forms in (*canonical, *row.local_subject_labels):
            if key not in row.subjects:
                continue
            for form in forms:
                label = _surface_normalize(form)
                if not label or not any(c.isalnum() for c in label):
                    continue
                start = text.find(label)
                while start != -1:
                    end = start + len(label)
                    if start in boundaries and end in boundaries:
                        spans.setdefault((start, end), set()).add((key, index))
                    start = text.find(label, start+1)
    result = {}
    for (start, end), entries in spans.items():
        if any(a <= start and end <= b and (a, b) != (start, end) for a, b in spans):
            continue
        if len({key for key, _ in entries}) != 1:
            continue
        for key, index in entries:
            result.setdefault(index, set()).add(key)
    return result


def related_candidates(rows, terms, previous=(), *, limit=2, source_text=None,
                       semantic=None, semantic_text=None):
    """Bounded lexical shortlist across typed, granted projections only.

    Explicit type/skill/outcome selectors are real metadata, not words mapped
    to game-specific rules. A subject or a corroborated prose overlap is
    required for natural queries; weak common words never authorize recall.
    """
    if not terms or not rows:
        return ()
    terms = frozenset(terms)
    exact = _exact_display_mentions(rows, source_text)
    # A source label is a search hint for the same typed selector, never
    # a new identity, disclosure grant, truth claim or cross-World proof.
    labels = {}
    owners = {}

    def values(row):
        return {"kind": (row.kind,), "topic": row.topics, "subject": row.subjects
                if row.kind in ("EXPERIENCE", "KNOWLEDGE") else (),
                "skill": (row.skill,), "world": (row.world,), "outcome": (row.outcome,)}

    for row in rows:
        for field, keys in values(row).items():
            for key in keys:
                for word in surface_terms((key,)):
                    owners.setdefault((field, word), set()).add(key)
        for key, forms in row.local_subject_labels:
            for word in _label_terms(forms):
                owners.setdefault(("subject", word), set()).add(key)
        for field, key, forms in row.labels:
            words = _label_terms(forms)
            labels.setdefault((field, key), []).append((row, words))
            for word in words:
                owners.setdefault((field, word), set()).add(key)

    def field_terms(row, field, keys):
        found = surface_terms(keys)
        if field == "subject":
            for key, forms in row.local_subject_labels:
                if key in keys:
                    found |= frozenset(word for word in _label_terms(forms)
                                       if len(owners[field, word]) == 1)
        for key in keys:
            for source, forms in labels.get((field, key), ()):
                if source.label_level is not None and source.label_level != row.world:
                    continue
                if (source.world and row.world
                        and source.world.partition(":")[0] != row.world.partition(":")[0]):
                    continue
                found |= frozenset(word for word in forms if len(owners[field, word]) == 1)
        return found

    candidates = [(row, {field: field_terms(row, field, keys)
                         for field, keys in values(row).items()}) for row in rows]
    kinds = {kind for kind in RECALL_KINDS if surface_terms((kind,)) & terms}
    kinds |= {row.kind for row, fields in candidates if fields["kind"] & terms}
    skills = {row.skill for row, fields in candidates if row.skill and fields["skill"] & terms}
    outcomes = {row.outcome for row, fields in candidates if row.outcome and fields["outcome"] & terms}
    worlds = frozenset().union(*(fields["world"] for _, fields in candidates)) & terms
    topics = frozenset().union(*(fields["topic"] for row, fields in candidates
                                 if row.kind in ("EXPERIENCE", "KNOWLEDGE"))) & terms
    recognized = frozenset().union(surface_terms(RECALL_KINDS), *(terms_ for _, fields in candidates
                       for key, terms_ in fields.items() if key != "subject"))
    ranked, eligible = [], []
    for index, (row, fields) in enumerate(candidates):
        if (kinds and row.kind not in kinds
                or row.kind == "EXPERIENCE" and skills and row.skill not in skills
                or row.kind == "EXPERIENCE" and outcomes and row.outcome not in outcomes
                or row.kind in ("EXPERIENCE", "KNOWLEDGE") and worlds and not worlds <= fields["world"]
                or row.kind in ("EXPERIENCE", "KNOWLEDGE") and topics and not topics & fields["topic"]):
            continue
        eligible.append(row)
        subject = fields["subject"]
        selectors = frozenset().union(*(words for field, words in fields.items()
                                       if field not in ("subject", "kind")))
        subject_hits = terms & subject
        selector_hits = terms & selectors
        text_hits = terms & surface_terms((row.projection.get("text"),), prose=True)
        concrete_subject = (row.kind == "KNOWLEDGE"
            or bool(set(row.projection.get("subject", {})) & {"item", "material", "product"}))
        if index in exact:
            tier = 4
            subject_hits |= frozenset(exact[index])
        elif subject_hits:
            tier = 3
        elif (len(text_hits) >= 2
              or row.kind in ("UNDERSTANDING", "WILL") and fields["topic"] & terms
              or row.kind == "EXPERIENCE" and not concrete_subject and fields["skill"] & terms
              or row.kind in ("UNDERSTANDING", "WILL") and row.kind in kinds):
            tier = 2
        elif terms <= recognized and selector_hits:
            tier = 1
        else:
            continue
        # A correlated previous source can break a tie only around a current
        # matching anchor. An unrelated prior topic cannot create a candidate.
        anchors = subject_hits | selector_hits | text_hits
        continuity = len(frozenset(previous) & subject) if anchors & frozenset(previous) else 0
        score = (tier, len(subject_hits), len(selector_hits), len(text_hits), continuity)
        ranked.append((score, row.timestamp, row.identity, row))
    strongest = max((score[0] for score, *_ in ranked), default=0)
    ranked.sort(key=lambda item: item[:3], reverse=True)
    lexical = tuple(row for score, _, _, row in ranked if score[0] == strongest)[:limit]
    # Exact typed evidence takes priority over an approximate candidate.
    # Both paths have the same preceding kind/skill/outcome/world/topic
    # filters. Unrelated recent words never seed semantic search.
    def contextual_lexical():
        if type(source_text) is not str:
            return lexical
        whole = _surface_normalize(source_text.strip())
        result = []
        for row in lexical:
            names = tuple(row.subjects) + tuple(key.replace("_"," ") for key in row.subjects)
            names += tuple(form for key, forms in row.local_subject_labels if key in row.subjects
                           for form in forms)
            names += tuple(form for field,key,forms in row.labels
                           if field == "subject" and key in row.subjects for form in forms)
            # A known name embedded in a sentence may have an unknown
            # modifier. Without morphology we cannot certify query identity.
            complete = whole in {_surface_normalize(name) for name in names}
            result.append(row if complete else replace(row,projection={
                **row.projection,"retrieval_basis":"LEXICAL_CANDIDATE"}))
        return tuple(result)

    if strongest >= 3 or lexical and terms <= recognized or semantic is None or not eligible:
        return contextual_lexical()
    approximate = semantic(tuple(eligible), semantic_text or source_text, limit=limit)
    if lexical and approximate and approximate[0].projection.get("retrieval_basis") == "DREAM_CUE_CANDIDATE":
        return contextual_lexical()
    return approximate or contextual_lexical()
