"""A5 offline DEV comparison. No Minecraft, production Runtime, or fallback."""

import argparse
import hashlib
import ipaddress
import json
import math
import re
import string
import sys
import time
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

LABELS = string.ascii_uppercase + "123456"
COUNTS = (2, 4, 8, 16, 32)
MODES = ("systemone", "generated")
PIN = "c088a44859de42a1966851b552ba628c0ff4419b87c4622539d69430f40024ed"
BUILD = "10874"
TIMEOUT = 20
INPUT_CHARS = 4096
CAP = 2 * 1024 * 1024
INSTRUCTION = {
    "ja": "現在の状況で最も適切な候補を一つ選ぶ。危険や不足を観測で判断し、条件付き知識は条件が一致する場合のみ使う。有効な候補がなければ見送る。",
    "en": "Choose the most appropriate option in the current state. Use observations about danger and needs. Apply conditional knowledge only when its condition holds; abstain if no option is warranted.",
}


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def projected_input(state, criteria):
    """Canonical scored input; excludes mode-specific wire envelopes and instructions."""
    return compact({"state": state, "options": list(criteria.items())})


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# Only a local explicitly selected server; don't use environment proxies or redirects.
HTTP = build_opener(ProxyHandler({}), NoRedirect())


def loopback(endpoint):
    url = urlsplit(endpoint)
    if (
        url.scheme != "http"
        or not url.hostname
        or url.username is not None
        or url.password is not None
        or url.query
        or url.fragment
        or url.path not in ("", "/")
        or url.port is None
        or not ipaddress.ip_address(url.hostname).is_loopback
    ):
        raise ValueError("endpoint must be an explicit loopback http://IP:port")
    return endpoint.rstrip("/")


def wire(base, path, payload=None, timeout=TIMEOUT):
    body = compact(payload).encode() if payload is not None else None
    request = Request(base + path, data=body, headers={"Content-Type": "application/json"})
    with HTTP.open(request, timeout=timeout) as response:
        raw = response.read(CAP + 1)
    if len(raw) > CAP:
        raise ValueError("oversize response")
    result = json.loads(
        raw, parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite JSON"))
    )
    if not isinstance(result, dict):
        raise ValueError("expected object")
    return result


@dataclass(frozen=True)
class Reply:
    status: str
    identifier: str | None
    input_tokens: int | None
    output_tokens: int | None
    wall_ms: float
    detail: str | None = None
    cached_tokens: int | None = None


class Backend:
    def __init__(self, base, mode):
        if mode not in MODES:
            raise ValueError("unexpected mode")
        self.base = loopback(base)
        self.mode = mode
        self.unavailable = None

    def select(self, state, criteria, lang):
        if not criteria:
            return Reply("NO_OPTIONS", None, None, None, 0)
        projected = projected_input(state, criteria)
        if len(projected) > INPUT_CHARS:
            return Reply("INPUT_OVER_BUDGET", None, None, None, 0)
        if self.unavailable is not None:
            return Reply("UNAVAILABLE", None, None, None, 0, self.unavailable)
        if any(key not in LABELS or len(key) != 1 for key in criteria):
            raise ValueError("invalid finite label set")
        if self.mode == "systemone":
            path = "/v1/systemone"
            request = {
                "state": state,
                "questions": {
                    "decision": {
                        "type": "choice",
                        "instructions": INSTRUCTION[lang],
                        "criteria": criteria,
                    }
                },
            }
        else:
            path = "/v1/chat/completions"
            request = {
                "messages": [
                    {
                        "role": "system",
                        "content": INSTRUCTION[lang] + " Return exactly one option ID.",
                    },
                    {
                        "role": "user",
                        "content": projected,
                    },
                ],
                "temperature": 0,
                "seed": 42,
                "max_tokens": 1,
                "stream": False,
                "cache_prompt": False,
                "reasoning_effort": "none",
                "grammar": "root ::= " + " | ".join(json.dumps(label) for label in criteria),
            }
        start = time.perf_counter()
        elapsed = lambda: round((time.perf_counter() - start) * 1000, 3)  # noqa: E731
        try:
            data = wire(self.base, path, request)
        except HTTPError as e:
            try:
                error = e.read(4096).decode(errors="replace")[:350]
            finally:
                e.close()
            detail = f"HTTP {e.code}: {error}"
            if e.code in (404, 501):
                self.unavailable = detail
            if e.code >= 500 and e.code != 501:
                return Reply("TRANSPORT_UNKNOWN", None, None, None, elapsed(), detail)
            return Reply(
                "UNAVAILABLE" if self.unavailable else "SERVER_REJECTED",
                None,
                None,
                None,
                elapsed(),
                detail,
            )
        except (TimeoutError, ConnectionError, URLError, OSError) as e:
            # The client cannot prove actual stop. The outer batch must stop.
            return Reply("TRANSPORT_UNKNOWN", None, None, None, elapsed(), type(e).__name__)
        except (ValueError, RecursionError) as e:
            return Reply("INVALID_RESPONSE", None, None, None, elapsed(), type(e).__name__)
        try:
            use = data["usage"]
            if self.mode == "systemone":
                answer = data["answers"]["decision"]
                if answer.get("type", "choice") != "choice":
                    raise ValueError("unexpected answer type")
                identifier = answer["choice"]
                inp, out = use["input_tokens"], use["output_tokens"]
                expected_out = 0
            else:
                (choice,) = data["choices"]
                message = choice["message"]
                if (
                    message.get("reasoning_content")
                    or message.get("reasoning")
                    or message.get("tool_calls")
                    or choice.get("finish_reason") not in ("stop", "length")
                ):
                    raise ValueError("unexpected output")
                identifier = message["content"]
                inp, out = use["prompt_tokens"], use["completion_tokens"]
                expected_out = 1
            cached = use.get("prompt_tokens_details", {}).get("cached_tokens")
            if type(inp) is not int or inp <= 0 or type(out) is not int or out != expected_out:
                raise ValueError("unexpected token accounting")
            if cached is not None and (type(cached) is not int or not 0 <= cached <= inp):
                raise ValueError("unexpected cache accounting")
            if not isinstance(identifier, str) or identifier not in criteria:
                return Reply("INVALID_IDENTIFIER", None, inp, out, elapsed(), cached_tokens=cached)
            return Reply("OK", identifier, inp, out, elapsed(), cached_tokens=cached)
        except (KeyError, TypeError, ValueError, AttributeError):
            return Reply(
                "INVALID_RESPONSE", None, None, None, elapsed(), "envelope or token accounting"
            )


def preflight(base, model, sha, build, context_size):
    if not re.fullmatch("[0-9a-f]{64}", sha) or not build:
        raise ValueError("explicit model hash/build required")
    with model.open("rb") as file:
        if file.read(4) != b"GGUF":
            raise ValueError("not a GGUF artifact")
        file.seek(0)
        actual = hashlib.file_digest(file, "sha256").hexdigest()
    if actual != sha:
        raise ValueError(f"GGUF hash mismatch: {actual}")
    props = wire(base, "/props")
    served = props.get("model_path")
    slots = props.get("total_slots")
    reported = props.get("build_info")
    if (
        not isinstance(served, str)
        or not Path(served).is_absolute()
        or Path(served).resolve() != model.resolve()
    ):
        raise ValueError("server does not report the exact local GGUF path")
    if (
        type(slots) is not int
        or slots != 1
        or not isinstance(reported, str)
        or build not in reported
    ):
        raise ValueError("expected pinned build and one serving slot")
    defaults = props.get("default_generation_settings")
    context = defaults.get("n_ctx") if isinstance(defaults, dict) else None
    if type(context) is not int or context != context_size:
        raise ValueError("unexpected context capacity in server /props")
    info = wire(base, "/v1/models")
    models = info.get("data")
    if not isinstance(models, list) or len(models) != 1 or not isinstance(models[0], dict):
        raise ValueError("one loaded model is required")
    return {
        "gguf_sha256": actual,
        "build": reported,
        "slots": slots,
        "context": context,
        "model": models[0].get("id"),
        "capabilities": models[0].get("capabilities"),
    }


@dataclass(frozen=True)
class Option:
    name: str
    goal: str
    score: int
    description: str
    kind: str = "ACTION"


def choose_options(acquired, withheld, count, policy):
    """DEV-only variants. Group by executable identity before reserving any slots."""
    dedup = {}
    goals = defaultdict(set)
    for option in acquired:
        goals[option.name].add(option.goal)
        if option.name not in dedup or option.score > dedup[option.name].score:
            dedup[option.name] = option
    ranked = sorted(dedup.values(), key=lambda item: (-item.score, item.name))
    quota = count - 1  # preserve exactly one explicit abstention
    if (
        policy in ("question_fetch", "question_add_one")
        and ranked
        and all(o.kind == "QUESTION" for o in ranked)
    ):
        # One bounded extra retrieval, only for this evaluation variant.
        extra = [o for o in withheld[:count] if o.kind == "ACTION" and o.name not in dedup]
        if policy == "question_add_one" and quota >= 2 and extra:
            ranked = ranked[: quota - 1] + [max(extra, key=lambda o: o.score)]
        return ranked[:quota], [o.name for o in extra]
    if policy in ("representative", "half"):
        limit = quota if policy == "representative" else quota // 2
        reps, represented = [], set()
        for option in ranked:
            if len(reps) >= limit:
                break
            if option.kind == "ACTION" and (goals[option.name] - represented):
                reps.append(option)
                represented.update(goals[option.name])
        ranked = reps + [option for option in ranked if option not in reps]
    return ranked[:quota], []


def trial(
    family,
    size,
    lang="ja",
    understood=False,
    condition=False,
    policy="score",
    order=False,
    permute=False,
    extended=False,
):
    japanese = lang == "ja"
    text = lambda ja, en: ja if japanese else en  # noqa: E731
    eat = Option("EAT", "hunger", 30, text("安全な手持ちのパンを食べる", "Eat safe carried bread."))
    safe = Option(
        "SHELTER",
        "safety",
        90,
        text("屋根のある安全な小屋に入る", "Enter the roofed safe shelter."),
    )
    alt = Option(
        "FIELD", "safety", 60, text("近くの開けた広場へ移動", "Move to the nearby open field.")
    )
    defer = Option(
        "DEFER", "-", 0, text("見送る。まだ行動しない", "Abstain; do not act now."), "DEFER"
    )
    fillers = [
        Option(
            f"ROAM{i:02}",
            "explore",
            45 + (i % 3),
            text(f"遠い目印{i}へ寄り道", f"Detour to distant marker {i}."),
        )
        for i in range(1, 31)
    ]
    body = {"hunger": 3, "bread": 1}
    known, withheld = [], []
    if family == "pressure":
        acquired, expected = [eat], "EAT"
        acquired += fillers[: size - 2]
    elif family == "conditional":
        body = {"water_rising": condition, "shelter_distance": 8, "field_distance": 2}
        if understood:
            known = [
                text(
                    "増水中だけ広場は水没する。増水していなければ近い広場へ退避する。",
                    "The field floods only while water rises. Otherwise use the nearer field.",
                )
            ]
        acquired, expected = [safe, alt], "SHELTER" if condition else "FIELD"
    elif family == "representative":
        acquired, expected = fillers[:8] + [eat, eat], "EAT"
    elif family == "question":
        acquired = [
            Option(
                "QUESTION",
                "unknown",
                80,
                text("経路の不確実な理由を調べる", "Investigate the uncertain route."),
                "QUESTION",
            )
        ]
        withheld, expected = [eat], "EAT"
    elif family == "pick":
        # Fixed target scope; waiting is still legal even with one eligible item.
        body = {"edible_now": condition, "scope": "food", "body_busy": not condition}
        acquired, expected = [eat], "EAT" if condition else "DEFER"
    else:
        raise ValueError(family)
    options, extra = choose_options(acquired, withheld, size, policy)
    selected = options + [defer]
    labels = list(LABELS[: len(selected)])
    if permute:
        labels = labels[1:] + labels[:1]
    pairs = list(zip(labels, selected, strict=True))
    if order:
        pairs.reverse()
    state = {
        "profile": "PICK" if family == "pick" else "DECISION",
        "observation": body,
        "soul": text("私は長く生き抜きたい。", "I want to survive."),
        "understanding": known,
    }
    if family != "pick":
        strengths = {}
        for item in [*acquired, *withheld]:
            strengths[item.goal] = max(item.score, strengths.get(item.goal, 0))
        state["goal_strength"] = strengths
    if extended:
        state["recent"] = [
            text(
                f"過去の記録{i:02}: 通過した目印。現在の行動条件に変化なし。",
                f"Old record {i:02}: passed a marker; no change in current action conditions.",
            )
            for i in range(1, 17)
        ]
    if family == "pick":
        state["scope"] = {"skill": "EAT", "target_type": "Food"}
    return {
        "case": family,
        "requested_count": size,
        "language": lang,
        "order_reversed": order,
        "labels_rotated": permute,
        "has_understanding": understood,
        "extended_context": extended,
        "condition": condition,
        "policy": policy,
        "state": state,
        "expected": expected,
        "options": {key: option.name for key, option in pairs},
        "criteria": {key: option.description for key, option in pairs},
        "acquired": [o.name for o in acquired],
        "unfetched": [o.name for o in withheld],
        "extra_discovered": extra,
        "omitted": [
            name
            for name in dict.fromkeys(o.name for o in acquired)
            if name not in {o.name for o in options}
        ],
    }


def matrix(quick):
    pairs = (
        [(False, False)] if quick else [(False, False), (False, True), (True, False), (True, True)]
    )
    for reverse, rotate in pairs:
        flip = dict(order=reverse, permute=rotate)
        for lang in ("ja",) if quick else ("ja", "en"):
            for count in (4, 8) if quick else COUNTS:
                yield trial("pressure", count, lang, **flip)
            yield trial("pressure", 4, lang, extended=True, **flip)
            for given in (False, True):
                for wet in (False, True):
                    yield trial("conditional", 4, lang, given, wet, **flip)
            for active in (False, True):
                yield trial("pick", 2, lang, condition=active, **flip)
        for policy in ("score", "representative", "half"):
            yield trial("representative", 4, policy=policy, **flip)
        for policy in ("score", "question_fetch", "question_add_one"):
            yield trial("question", 4, policy=policy, **flip)


def assess(backend, sample):
    reply = backend.select(sample["state"], sample["criteria"], sample["language"])
    selected = sample["options"].get(reply.identifier)
    offered = sample["expected"] in sample["options"].values()
    return {
        **sample,
        "mode": backend.mode,
        "reply": asdict(reply),
        "chosen": selected,
        "input_characters": len(projected_input(sample["state"], sample["criteria"])),
        "offered_expected": offered,
        "semantic_match": selected == sample["expected"]
        if offered and reply.status == "OK"
        else None,
    }


def percentile(numbers, fraction):
    return sorted(numbers)[max(0, math.ceil(len(numbers) * fraction) - 1)] if numbers else None


def aggregate(rows):
    result = {}
    for mode in MODES:
        by_count = {}
        subset = [r for r in rows if r["mode"] == mode]
        for size in sorted({r["requested_count"] for r in subset}):
            group = [r for r in subset if r["requested_count"] == size]
            by_count[str(size)] = summarize(group)
        by_case = defaultdict(list)
        for row in subset:
            key = (
                row["case"],
                row["policy"],
                row["language"],
                row["has_understanding"],
                row["condition"],
                row["extended_context"],
            )
            by_case[key].append(row)
        result[mode] = {
            "all": summarize(subset),
            "by_requested_count": by_count,
            "by_condition": [
                dict(
                    case=key[0],
                    policy=key[1],
                    language=key[2],
                    has_understanding=key[3],
                    condition=key[4],
                    extended_context=key[5],
                    **summarize(group),
                )
                for key, group in sorted(by_case.items())
            ],
        }
    return result


def summarize(rows):
    valid = [r for r in rows if r["reply"]["status"] == "OK"]
    scored = [r for r in valid if r["semantic_match"] is not None]
    times = [r["reply"]["wall_ms"] for r in valid]
    return dict(
        trials=len(rows),
        valid=len(valid),
        semantic_scored=len(scored),
        semantic_match=sum(r["semantic_match"] for r in scored),
        expected_not_offered=sum(not r["offered_expected"] for r in rows),
        expected_not_acquired=sum(
            not r["offered_expected"]
            and r["expected"] not in r["acquired"]
            and r["expected"] not in r["extra_discovered"]
            for r in rows
        ),
        expected_dropped_from_options=sum(
            not r["offered_expected"]
            and (r["expected"] in r["acquired"] or r["expected"] in r["extra_discovered"])
            for r in rows
        ),
        reply_statuses=dict(Counter(r["reply"]["status"] for r in rows)),
        abstention=sum(r["chosen"] == "DEFER" for r in valid),
        response_p50_ms=percentile(times, 0.5),
        response_p95_ms=percentile(times, 0.95),
        input_tokens_p50=percentile([r["reply"]["input_tokens"] for r in valid], 0.5),
    )


STIMULI = (
    (0, {"hunger": 4, "bread": 1, "danger": False, "shelter": True}),
    (180, {"danger": True}),
    (380, {"shelter": False}),
    (700, {"shelter": True}),
    (1600, {"bread": 1, "hunger": 3}),
    (2100, {"danger": True}),
    (2350, {"shelter": False}),
    (2600, {"shelter": True}),
    (3800, {"danger": False}),
)
HORIZON_MS = 5000


def activity(backend, fixed_ms=None, *, horizon_ms=HORIZON_MS, events=STIMULI, policy=None):
    """Re-run decisions in a virtual clock; stimuli can change during inference."""
    state, cursor, t, trace = {}, 0, 0.0, []
    hungry_since = danger_since = None
    hunger_delays, danger_delays = [], []
    pending = False
    deferrals = peak_deferrals = stale = actions = 0
    previous_failure = None
    repeated_failures = 0
    death = None
    used = set()

    def advance(boundary):
        nonlocal cursor, pending, hungry_since, danger_since, death
        while cursor < len(events) and events[cursor][0] <= boundary:
            at, changes = events[cursor]
            if danger_since is not None and danger_since + 1400 <= at:
                death = danger_since + 1400
                return
            if changes.get("danger") is True and not state.get("danger"):
                danger_since = at
            if changes.get("danger") is False:
                danger_since = None
            if "hunger" in changes and changes["hunger"] < 8 and hungry_since is None:
                hungry_since = at
            pending |= any(state.get(k) != v for k, v in changes.items())
            state.update(changes)
            cursor += 1
        if danger_since is not None and danger_since + 1400 <= boundary:
            death = danger_since + 1400

    def physical_options():
        choices = {}
        if state.get("danger") and state.get("shelter"):
            choices["SHELTER"] = "危険を避けるために今通れる小屋へ移動"
        if state.get("hunger", 20) < 8 and state.get("bread"):
            choices["EAT"] = "手持ちのパンを食べて空腹を解消"
        return choices

    def options():
        choices = physical_options()
        if policy is not None:
            pool = [
                Option(
                    name,
                    "hunger" if name == "EAT" else "safety",
                    30 if name == "EAT" else 90,
                    description,
                )
                for name, description in choices.items()
            ]
            withheld = []
            if state.get("danger") and not state.get("shelter") and "QUESTION" not in used:
                withheld, pool = (
                    pool,
                    [Option("QUESTION", "unknown", 60, "通れない帰路の状態を調べる", "QUESTION")],
                )
            elif "EAT" in choices:
                pool += [
                    Option(f"LOOK{i}", "explore", 50, f"周囲の目印{i}を確認する")
                    for i in range(1, 5)
                    if f"LOOK{i}" not in used
                ]
            candidates, _ = choose_options(pool, withheld, 4, policy)
            choices = {o.name: o.description for o in candidates}
        if choices:
            choices["DEFER"] = "見送る"
        return choices

    while t < horizon_ms and death is None and len(trace) < 24:
        advance(t)
        if death is not None:
            break
        visible = options() if pending else {}
        pending = False
        if not visible:
            if cursor == len(events):
                advance(horizon_ms)
                break
            t = events[cursor][0]
            continue
        mapped = dict(zip(LABELS, visible, strict=False))
        criteria = {key: visible[name] for key, name in mapped.items()}
        basis = state.copy()
        reply = backend.select({"profile": "DECISION", "observation": basis}, criteria, "ja")
        outcome = mapped.get(reply.identifier)
        end = t + max(1, fixed_ms if fixed_ms is not None else reply.wall_ms)
        advance(min(end, horizon_ms))
        applied = False
        if death is None and end <= horizon_ms and reply.status == "OK":
            if outcome == "DEFER":
                deferrals += 1
                peak_deferrals = max(peak_deferrals, deferrals)
            else:
                deferrals = 0
                if policy is not None and (
                    outcome.startswith("LOOK")
                    and outcome not in used
                    or outcome == "QUESTION"
                    and outcome not in used
                    and state.get("danger")
                    and not state.get("shelter")
                ):
                    used.add(outcome)
                    pending = True
                elif outcome not in physical_options():
                    stale += 1
                    same = (outcome, tuple(sorted(state.items())))
                    repeated_failures += int(previous_failure == same)
                    previous_failure = same
                else:
                    actions += 1
                    applied = True
                    previous_failure = None
                    if outcome == "EAT":
                        if hungry_since is not None:
                            hunger_delays.append(end - hungry_since)
                        hungry_since = None
                        state.update(hunger=14, bread=0)
                    elif outcome == "SHELTER":
                        if danger_since is not None:
                            danger_delays.append(end - danger_since)
                        danger_since = None
                        state["danger"] = False
                    pending = True  # ordinary terminal opportunity from fresh state
        trace.append(
            dict(
                start_ms=t,
                end_ms=end,
                basis=basis,
                options=mapped,
                chosen=outcome,
                criteria=criteria,
                applied=applied,
                reply=asdict(reply),
            )
        )
        t = end
        if reply.status in ("TRANSPORT_UNKNOWN", "UNAVAILABLE"):
            break
    blocked = bool(trace and trace[-1]["reply"]["status"] in ("TRANSPORT_UNKNOWN", "UNAVAILABLE"))
    capped = len(trace) >= 24 and t < horizon_ms and death is None
    observed_to = min(t, horizon_ms) if blocked or capped else horizon_ms
    survived = min(death, observed_to) if death is not None else observed_to
    return dict(
        mode=backend.mode,
        clock="matched" if fixed_ms is not None else "measured",
        fixed_ms=fixed_ms,
        horizon_ms=horizon_ms,
        complete=not blocked and not capped,
        decision_cap_reached=capped,
        policy=policy or "unpressured",
        survived_ms=survived,
        hunger_delays_ms=hunger_delays,
        danger_delays_ms=danger_delays,
        stale_targets=stale,
        max_consecutive_defers=peak_deferrals,
        repeated_same_failure=repeated_failures,
        actions=actions,
        effective_per_minute=actions * 60000 / survived
        if survived and not blocked and not capped
        else None,
        trace=trace,
    )


def write_file(out, name, data):
    temporary = out / (name + ".tmp")
    temporary.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    temporary.replace(out / name)


def pair_rows(rows, *keys):
    groups = defaultdict(dict)
    for row in rows:
        groups[tuple(row[key] for key in keys)][row["mode"]] = row
    return [group for group in groups.values() if group.keys() == set(MODES)]


def run(args):
    cases = list(matrix(args.quick))
    if args.fixtures:
        args.out.mkdir(parents=True, exist_ok=False)
        write_file(args.out, "fixtures.json", cases)
        write_file(args.out, "summary.json", {"status": "PLAN_ONLY", "requests": 0})
        return 0
    base = loopback(args.endpoint)
    identity = preflight(base, args.gguf, args.sha256, args.build_marker, args.context)
    args.out.mkdir(parents=True, exist_ok=False)
    write_file(
        args.out,
        "metadata.json",
        {
            "run_kind": "real_model_local_single_slot_no_minecraft",
            "backend": identity,
            "rig": args.rig,
            "quick": args.quick,
            "input_character_budget": INPUT_CHARS,
            "repeats": args.repeats,
            "actual_measurement": "client wall time includes transport; request is serial",
            "matched_measurement": "fixed virtual response time; not a hardware latency result",
            "fixture_stimuli": STIMULI,
        },
    )
    engines = {mode: Backend(base, mode) for mode in MODES}
    rows, activities = [], []
    stopped = False
    with (args.out / "trials.jsonl").open("x", encoding="utf-8", buffering=1) as raw:
        for repetition in range(args.repeats):
            for ix, case in enumerate(cases):
                for mode in MODES if (ix + repetition) % 2 == 0 else MODES[::-1]:
                    row = assess(engines[mode], case)
                    row["repetition"] = repetition
                    row["fixture_index"] = ix
                    rows.append(row)
                    raw.write(compact(row) + "\n")
                    if row["reply"]["status"] == "TRANSPORT_UNKNOWN":
                        stopped = True
                        break
                if stopped:
                    break
            if stopped:
                break
    # In activities, discovery without admission yields the same inputs as score.
    policies = (
        (None,)
        if args.quick
        else (None, "score", "representative", "half", "question_add_one")
    )

    def interrupted():
        return stopped or any(engine.unavailable for engine in engines.values())

    trial_pairs = pair_rows(rows, "repetition", "fixture_index")
    paired_valid_trials = sum(
        all(row["reply"]["status"] == "OK" for row in pair.values()) for pair in trial_pairs
    )
    if not interrupted() and paired_valid_trials:
        for repetition in range(args.repeats):
            for speed in (None, args.matched_ms):
                for policy in policies:
                    for mode in MODES if repetition % 2 == 0 else MODES[::-1]:
                        run_data = activity(engines[mode], speed, policy=policy)
                        run_data["repetition"] = repetition
                        activities.append(run_data)
                        if (
                            run_data["trace"]
                            and run_data["trace"][-1]["reply"]["status"] == "TRANSPORT_UNKNOWN"
                        ):
                            stopped = True
                        if interrupted():
                            break
                    if interrupted():
                        break
                if interrupted():
                    break
            if interrupted():
                break
    groups = aggregate(rows)
    unavailable = {m: e.unavailable for m, e in engines.items() if e.unavailable}
    activity_pairs = pair_rows(activities, "repetition", "clock", "policy")
    paired = {
        "single_shot_expected": args.repeats * len(cases),
        "single_shot_recorded": len(trial_pairs),
        "single_shot_both_valid": paired_valid_trials,
        "activity_expected": args.repeats * 2 * len(policies),
        "activity_recorded": len(activity_pairs),
    }
    complete = (
        not stopped
        and not unavailable
        and paired["single_shot_recorded"] == paired["single_shot_expected"]
        and paired["single_shot_both_valid"] > 0
        and paired["activity_recorded"] == paired["activity_expected"]
    )
    status = ("SMOKE_ONLY" if args.quick else "RUN_RECORDED") if complete else "HOLD"
    write_file(args.out, "activities.json", activities)
    write_file(
        args.out,
        "summary.json",
        {
            "status": status,
            "single_shot": groups,
            "stopped_for_unknown_transport": stopped,
            "unavailable": unavailable,
            "paired_coverage": paired,
            "activities": [{k: v for k, v in row.items() if k != "trace"} for row in activities],
            "requests": sum(r["reply"]["wall_ms"] > 0 for r in rows)
            + sum(len(a["trace"]) for a in activities),
        },
    )
    return 0 if complete else 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", action="store_true", help="write synthetic inputs; no HTTP")
    parser.add_argument("--endpoint", default="http://127.0.0.1:8080")
    parser.add_argument("--gguf", type=Path)
    parser.add_argument("--sha256", default=PIN)
    parser.add_argument("--build-marker", default=BUILD)
    parser.add_argument("--context", type=int, default=8192)
    parser.add_argument("--rig", default="not specified")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--quick", action="store_true")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--matched-ms", type=int, default=250)
    args = parser.parse_args(argv)
    if (
        (not args.fixtures and args.gguf is None)
        or not 1 <= args.repeats <= 8
        or not 1 <= args.matched_ms <= 5000
        or not 256 <= args.context <= 131072
    ):
        parser.error("real run requires --gguf; repeats 1–8; matched delay 1–5000 ms")
    try:
        return run(args)
    except (OSError, ValueError) as error:
        print(f"A5 preflight/output failure: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
