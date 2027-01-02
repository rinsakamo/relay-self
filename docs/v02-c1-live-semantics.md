# C1 integrated live-trial follow-up (DEV)

The previous integrated architecture stays one Self and one recognition slot.
These changes address autonomous repetition and conversation/source quality,
without a new inference pass, module, memory store or arbitrary retry timer.

## Autonomous Topic

The existing Social Schema treats a publicly disclosed, witnessed change as
a speaking opportunity, not an instruction. Changes are grouped by the
already observed meter's need/relief/worsening (using the existing Body
limits), or direct environment change. Stationary toggling is movement
implementation detail; it no longer independently creates narration.
A matched terminal of previously shared pending activity can still stimulate
a remark, without disclosing its private details or inventing success.
The Social Schema remembers the topic's equivalent meaning **only after an
actual matching SPEECH_SENT**, for the present session/body epoch. A rejected
or deferred floor cannot become spoken evidence. Repeated equivalent
observations do not prompt continuous new narration; independent new
topics, viewer questions, and safe explicit danger-resumption remain eligible.
The delivery hook records acknowledgement of a selected topic, not semantic
proof of the words generated. No permanent cross-world topic blacklist.

## Conversation and recall

- Bekko's existing digest-keyed index uses typed source meaning as well as
  literal identifiers: existing action display descriptions, experience
  versus attributed knowledge, exact permitted provenance and visible world
  context. There is no query-side keyword translation or new source grant.
  The changed text obtains a new digest; old vectors cannot authorize recall.
  A single cached semantic type facet per supported provenance class retains
  generic source-category requests that would be diluted by document content.
  It is matched using the same one query embedding and can increase content
  similarity by at most the existing comparison window. Only content that
  already meets the original association relevance floor and a category
  score meeting the original semantic floor qualify. Already qualifying
  record rankings remain unchanged. It cannot by itself make an unrelated
  record relevant or establish identity.
- Viewer self-reports remain same-speaker, quote-bound, uncertain statements.
  The actual source sentence matters: an explicitly interrogative clause is
  not a self-report even if the model's substring omits its question mark.
  Separate declarative self-reports in the same message are not discarded.
  The model still must determine subject and speech act; punctuation is only
  a structural safeguard, not semantic verification or a complete parser.
  Rank existing scoped attribute summaries by their accepted quote's surface
  words as a secondary key, so a model's English attribute ID need not match
  a Japanese question. Raw historical quotes do not enter Recent.
- The existing single TALK assertion dimension now distinguishes PAST_SELF
  (exact supplied historical observation refs), UNKNOWN_PAST (no refs;
  naturally express uncertainty about unconfirmed personal history), and
  OPEN (ordinary statements, attributed knowledge, questions, feelings).
  This is not a second generation or a second classification dimension.
  Natural content is not a machine-verified proposition: a misclassified
  free-text OPEN could still contain a false assertion. It cannot create
  physical experience or grant authority. Live semantic accuracy still
  requires the actual model trial.
- Short, complete thoughts are preferred over filling the character limit.
  The schema permits 128 characters of speech, with the existing 256 token
  budget, and asks for around 72 or less. Near the old 96-character limit,
  a proposed truncated clause is not delivered: retain only its actual
  complete sentence prefix or fail closed if no complete sentence exists.
  The raw proposal remains private audit data; only the delivered prefix
  enters Continuity/TALK prior, and a summary of undisclosed omitted text
  is not written into Recent. No synthesized phrase/fixed spoken answer.

The changed TALK schema and prompt require a new calibrated wire revision;
the previous fixed evidence is historical. Existing saved Self and grants
are unchanged. CPU fixture and pinned embedding tests verify the actual
Runtime path; they are not evidence of live Gemma speaking quality.
