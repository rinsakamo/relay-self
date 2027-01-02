"""CPU-only selection of relevant *current interpretations*, not Memory retrieval.

The index is a disposable read-only projection of one Understanding revision.
No database, LLM, permission creation, persistence or writer. Scope and
permission gates remain with Context. Surface similarity is relevance only.
"""

from collections import defaultdict

from .talk_recall import surface_terms


class UnderstandingIndex:
    """Rebuild only on a changed Understanding owner/revision, not every L1."""

    def __init__(self, entries, *, previous=None):
        self.entries = tuple(entries)
        self.texts = tuple(entry["text"] for entry in self.entries)
        self.by_id = {entry["id"]: pos for pos, entry in enumerate(self.entries)}
        self.words = []
        self.tags = []
        self.refs = []
        self._words = defaultdict(set)
        self._tags = defaultdict(set)
        self._refs = defaultdict(set)
        self._general = set()
        self._initial_general = set()
        for pos, entry in enumerate(self.entries):
            tags = frozenset(v.casefold() for v in entry.get("goal_tags", ()))
            prior = previous.by_id.get(entry["id"]) if previous is not None else None
            # A reviewed_at/status change does not retokenize unchanged text.
            # Recompute selectors, references and position from the current owner.
            words = (previous.words[prior] if prior is not None
                     and previous.texts[prior] == entry["text"]
                     else surface_terms((entry["text"],), prose=True))
            refs = frozenset(v for r in entry.get("refs", ())
                             for v in (r.get("knowledge_id"), *r.get("experience_ids", ()),
                                       *r.get("evidence_ids", ())) if v is not None)
            self.words.append(words)
            self.tags.append(tags)
            self.refs.append(refs)
            for part, index in ((words, self._words), (tags - {"general"}, self._tags),
                                (refs, self._refs)):
                for key in part:
                    index[key].add(pos)
            if "general" in tags:
                self._general.add(pos)
                if entry.get("source") == "INITIAL":
                    self._initial_general.add(pos)

    def select(self, *, tags=(), subjects=(), text=(), evidence_ids=(), allowed_ids=None):
        """Exact provenance/type first, related surface hints next, GENERAL last."""
        keys = {v.casefold() for v in tags + subjects if isinstance(v, str)}
        explicit = surface_terms(subjects, prose=True)
        terms = explicit | surface_terms(text, prose=True)
        evidence = set(evidence_ids)
        # Restrict eligible note IDs before scoring. The index itself is
        # private, and sharing cannot grow from a lexical or semantic match.
        if allowed_ids is not None:
            positions = {self.by_id[ident] for ident in allowed_ids if ident in self.by_id}
        else:
            positions = set(self._general)
            for values, index in ((keys, self._tags), (terms, self._words),
                                  (evidence, self._refs)):
                for key in values:
                    positions.update(index.get(key, ()))
        ranked = []
        for pos in positions:
            if pos in self._initial_general:
                score = (3, 0, 0, pos)
            else:
                matches = bool(evidence & self.refs[pos])
                tagged = bool((self.tags[pos] - {"general"}) & keys)
                anchor = explicit & self.words[pos]
                overlap = terms & self.words[pos]
                if matches or tagged or anchor or len(overlap) >= 2:
                    score = (0 if matches else 1 if tagged else 2, -len(anchor), -len(overlap), pos)
                elif pos in self._general:
                    score = (3, 0, 0, pos)
                else:
                    continue
            ranked.append((score, pos))
        return tuple(self.entries[pos] for _, pos in sorted(ranked))


def related_entries(entries, **query):
    """Pure one-off form; normal Context reuses the revision-local index."""
    return UnderstandingIndex(entries).select(**query)


def select_note(entry):
    """Retain the compact L1 string contract, marking learned interpretation."""
    if entry.get("source") == "INITIAL":
        return entry["text"]
    return f'{"/".join(entry["lenses"])} {entry["epistemic_status"]} (understanding): {entry["text"]}'


def internal_note(entry):
    """Existing mutable L2 projection; IDs name notes, not action authority."""
    return {k: entry[k] for k in ("id", "text", "lenses", "epistemic_status")}


def ranked_dialogue_attributes(attributes, text, *, limit):
    """Already scoped attribute names only; ambiguous words are ranking hints.

    Use existing exact report keys and surface tokens. Preserve recency among
    ties. No fixed name dictionary, actor matching, or extra Memory store.
    """
    query = surface_terms(text, prose=True)
    rows = []
    frequency = defaultdict(int)
    for entry in attributes:
        name, quote = entry[:2] if isinstance(entry, tuple) else (entry, None)
        cues = entry[2] if isinstance(entry, tuple) and len(entry) > 2 else ()
        named = query & surface_terms((name,), prose=True)
        quoted = query & surface_terms((quote,), prose=True)
        hint = query & surface_terms(cues, prose=True)
        # Within the exact same-viewer candidate set, generic words shared
        # by multiple attributes are weaker than a specifically bound cue.
        for term in named | quoted:
            frequency[term] += 1
        rows.append((name, named, quoted, hint))

    def rank(entry):
        _, named, quoted, hint = entry
        strong_name = sum(frequency[term] == 1 for term in named)
        strong_quote = sum(frequency[term] == 1 for term in quoted)
        # No cue can outrank a discriminative direct source match.
        fallback = sum(frequency[term] <= 1 for term in hint) if not (strong_name or strong_quote) else 0
        return (-strong_name, -strong_quote, -fallback, -len(named), -len(quoted))

    ordered = sorted(rows, key=rank)[:limit]
    return tuple(entry[0] for entry in ordered)
