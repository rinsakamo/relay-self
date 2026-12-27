#!/usr/bin/env python3
"""Read-only projection from an isolated RelaySelf trace; never copies HTTP bodies."""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path


def uint(x):
    return type(x) is int and x >= 0


def ident(x):
    return isinstance(x, str) and bool(x) and len(x) <= 160


def public_text(x):
    # The producer must already have excluded chat and credentials.
    return x if isinstance(x, str) and len(x) <= 512 else None


def skill_name(x):
    if isinstance(x, dict):
        x = x.get("skill_id") or x.get("skill")
        if isinstance(x, dict):
            x = x.get("skill_id")
    return public_text(x)


def shape(rows, warnings):
    valid = []
    last_index = last_clock = 0
    for line, obj in rows:
        if not isinstance(obj, dict):
            warnings.append(f"line {line}: record is not an object")
            continue
        n, t, kind, data = (obj.get(k) for k in ("index", "t_ns", "event", "data"))
        if (not uint(n) or n == 0 or not uint(t)
                or not ident(kind) or not isinstance(data, dict)):
            warnings.append(f"line {line}: malformed event envelope")
            continue
        if n <= last_index:
            warnings.append(f"line {line}: duplicate/reversed index")
            continue
        if n != last_index + 1:
            warnings.append(f"line {line}: missing index in trace")
        if t < last_clock:
            warnings.append(f"line {line}: clock reversed; not used")
            last_index = n
            continue
        last_index, last_clock = n, t
        valid.append((n, t, kind, data))
    return valid


def convert(records, warnings=None):
    warnings = [] if warnings is None else list(warnings)
    rows = shape(records, warnings)
    if not rows:
        raise ValueError("有効なトレース行がありません")
    if rows[0][2] != "trace.open" or rows[0][0] != 1:
        warnings.append("trace.open missing or not first")
    close = rows[-1][3] if rows[-1][2] == "trace.close" else {}
    if (close.get("complete") is not True or not uint(close.get("dropped"))
            or close["dropped"] != 0):
        warnings.append("trace incomplete, missing close, or dropped rows")
    if any(row[2] in ("trace.open", "trace.close") for row in rows[1:-1]):
        warnings.append("unexpected second trace boundary")

    ready = [r for r in rows if r[2] == "runtime.ready"]
    finished = [r for r in rows if r[2] == "runtime.finished"]
    if len(ready) != 1 or not ident(ready[0][3].get("session_id")):
        raise ValueError("Selfセッションが特定できるruntime.readyが1件必要")
    _, start, _, head = ready[0]
    session = head["session_id"]
    terminal = finished[0] if len(finished) == 1 and finished[0][1] > start else None
    boundaries = [r for r in rows if r[2] == "runtime.stop_requested"]
    stop = boundaries[0] if len(boundaries) == 1 and boundaries[0][1] > start else None
    if stop is not None and terminal is not None and stop[1] > terminal[1]:
        stop = None
    if stop is None:
        warnings.append("runtime.stop_requested missing or inconsistent; finished includes cleanup")
    if terminal is None:
        warnings.append("runtime.finished not established; observed start-to-event span only")
    evidence_times = [
        t for _, t, event, d in rows if t >= start and (
            event in ("context.result", "execution.apply")
            or (event == "http.written" and d.get("phase") == "runtime")
        )
    ]
    end = stop[1] if stop else terminal[1] if terminal else max(evidence_times, default=0)
    cleanup_end = terminal[1] if terminal else rows[-1][1]
    if end <= start:
        raise ValueError("認知開始後の観測時間が確定できません")
    duration = (end - start) / 1e9
    panel = dict(
        format="relay-behavior-evidence-v1", session_id=session, duration_s=duration,
        duration_basis=("runtime_stop_requested" if stop else
                        "runtime_finished_includes_cleanup" if terminal else "last_known_active_event_only"),
        windows=[], decisions=[], runs=[], l2=[], shutdown={},
    )
    if terminal:
        panel["runtime_status"] = public_text(terminal[3].get("status"))
        if stop:
            panel["cleanup_duration_s"] = (terminal[1] - stop[1]) / 1e9

    def for_id(kind, key):
        out = {}
        for row in rows:
            n, _, event, data = row
            if event != kind:
                continue
            val = data.get(key)
            if not ident(val):
                warnings.append(f"index {n}: {kind} missing {key}")
            elif val in out:
                warnings.append(f"index {n}: duplicate {kind} {key}")
            else:
                out[val] = row
        return out

    # A rejected/no-options context may never receive a decision ID by construction.
    context = {}
    for n, t, kind, d in rows:
        if kind != "context.result":
            continue
        key = d.get("decision_id")
        if not ident(key):
            if d.get("candidates"):
                warnings.append(f"index {n}: context with candidates cannot be joined")
        elif key in context:
            warnings.append(f"index {n}: duplicate context decision")
        else:
            context[key] = d
    results = for_id("cognition.result", "decision_id")
    written = for_id("http.written", "http_id")
    replies = for_id("http.response", "http_id")
    counts, l1_counts = Counter(), Counter()
    runtime_sent_ids = set()
    inference_runs = {}
    for key, r in written.items():
        n, t, _, d = r
        if d.get("path") != "/v1/chat/completions" or d.get("method") != "POST":
            continue
        phase, profile, decision = d.get("phase"), d.get("profile"), d.get("decision_id")
        if phase not in ("runtime", "calibration", "backend_check"):
            warnings.append(f"index {n}: completion write has unknown phase")
            continue
        counts[phase] += 1
        resp = replies.get(key)
        fields = ("path", "method", "decision_id", "profile", "run_id", "phase")
        if resp and (resp[1] < t or any(resp[3].get(k) != d.get(k) for k in fields)):
            warnings.append(f"index {n}: response identity/time mismatch")
            resp = None
        if not resp:
            warnings.append(f"index {n}: HTTP response unconfirmed")
        if phase != "runtime":
            continue
        if profile in ("DECISION", "PICK"):
            l1_counts[profile] += 1
        if not ident(decision) or not ident(profile) or not start <= t <= end:
            warnings.append(f"index {n}: runtime write cannot be bound to active window")
            continue
        if decision in runtime_sent_ids:
            warnings.append(f"index {n}: multiple writes for one decision; not merged")
            continue
        runtime_sent_ids.add(decision)
        ctx = context.get(decision)
        result_row = results.get(decision)
        result = result_row[3] if result_row else None
        if ctx and ctx.get("profile") not in (None, profile):
            warnings.append(f"index {n}: context profile mismatch")
            ctx = None
        if result and (result.get("profile") != profile or result_row[1] < t):
            warnings.append(f"index {n}: cognition result profile/time mismatch")
            result = None
        if ctx is None or result is None:
            warnings.append(f"index {n}: context or cognition result JOIN missing")
        when = (t - start) / 1e9
        if profile == "DECISION":
            names, goals = None, None
            if ctx:
                raw = ctx.get("candidates")
                if isinstance(raw, dict):
                    raw = raw.values()
                    names = [skill_name(x) for x in raw]
                elif isinstance(raw, list):
                    names = [skill_name(x) for x in raw]
                if names is not None and any(not x for x in names):
                    warnings.append(f"index {n}: incomplete candidate types")
                    names = None
                if isinstance(ctx.get("goals"), list):
                    goals = [
                        dict(id=g.get("id") or g.get("goal_id"), strength=g.get("strength"),
                             obs_seq=g.get("obs_seq", g.get("sequence")))
                        for g in ctx["goals"] if isinstance(g, dict) and ident(g.get("id") or g.get("goal_id"))
                    ]
            chosen = skill_name(result.get("selected_skill")) if result else None
            if result and result.get("status") == "DEFER":
                chosen = "DEFER"
            elif result and result.get("selected") and not chosen:
                warnings.append(f"index {n}: selected label has no bound Skill")
            if chosen and chosen not in ("DEFER", "NOOP") and names is not None and chosen not in names:
                warnings.append(f"index {n}: selected Skill not in recorded candidate list")
                names = None
            panel["decisions"].append(dict(
                id=decision, sent_s=when,
                compile_seq=ctx.get("compile_seq") if ctx and uint(ctx.get("compile_seq")) else None,
                look_seq_in_prompt=ctx.get("look_seq") if ctx and uint(ctx.get("look_seq")) else None,
                candidates=names, goals=goals, selected=chosen,
                selected_label=result.get("selected") if result else None,
                status=public_text(result.get("status")) if result else None,
            ))
        elif profile != "PICK":
            if not profile.startswith("THINK_") and profile != "DREAM":
                warnings.append(f"index {n}: unrecognized runtime request profile")
                continue
            resp_data = resp[3] if resp else {}
            run_ref = d.get("run_id")
            q = dict(id=decision, kind=profile.removeprefix("THINK_"), sent_s=when,
                     run_id=run_ref if ident(run_ref) else None,
                     finish_reason=public_text(resp_data.get("finish_reason")),
                     http_status=resp_data.get("status") if uint(resp_data.get("status")) else None,
                     outcome=public_text(result.get("status")) if result else None)
            panel["l2"].append(q)
            if q["run_id"]:
                inference_runs.setdefault(q["run_id"], []).append(q)
    for key, rr in replies.items():
        if rr[3].get("path") == "/v1/chat/completions" and rr[3].get("method") == "POST" and key not in written:
            warnings.append(f"index {rr[0]}: response without recorded write")
    panel["completion_writes_observed"] = dict(counts)
    panel["l1_completion_writes_observed"] = dict(l1_counts)
    blocked = {row[3].get("decision_id") for row in rows
               if row[2] == "generation.blocked" and ident(row[3].get("decision_id"))}
    for decision, ctx in context.items():
        if decision in runtime_sent_ids or not ctx.get("candidates"):
            continue
        cr = results.get(decision)
        if decision not in blocked and (cr is None or cr[3].get("submitted") is not False):
            warnings.append("context with candidates has no confirmed write or explicit non-submission")
    for decision, rr in results.items():
        if decision not in runtime_sent_ids and rr[3].get("status") in ("SELECTED", "DEFER", "VALID"):
            warnings.append(f"index {rr[0]}: cognition result with no recorded write")

    shutdown = panel.setdefault("shutdown", {})
    stops = [row for row in rows if row[2] == "native.stop"]
    if len(stops) == 1:
        evidence = stops[0][3].get("evidence", {})
        if isinstance(evidence, dict):
            clean = (
                evidence.get("status") == "CLEAN"
                and uint(evidence.get("ack_seq"))
                and uint(evidence.get("connection_end_seq"))
                and evidence.get("stdin_close_requested") is True
                and evidence.get("stdout_eof") is True
                and evidence.get("exit_code") == 0
                and evidence.get("fallback_attempted") is False
            )
            shutdown["native_normal_exit"] = clean

    applied, ended, body, wal = {}, {}, {}, {}
    for n, _, event, d in rows:
        if event == "execution.apply":
            ref = d.get("ref")
            if not isinstance(ref, dict) or not ident(ref.get("run_id")) or ref.get("session_id") != session:
                warnings.append(f"index {n}: application has no matching session/run")
                continue
            key, dec = ref["run_id"], d.get("decision_id")
            if key in applied:
                warnings.append(f"index {n}: duplicate run application")
                continue
            if dec is not None and (not ident(dec) or dec not in runtime_sent_ids):
                warnings.append(f"index {n}: applied run decision/write JOIN missing")
            applied[key] = (dec if ident(dec) else None, ref, d)
        elif event in ("world.move_settled", "world.move_pose_unknown"):
            ref = d.get("ref")
            idx, obs = d.get("index"), d.get("obs_seq")
            if (not isinstance(ref, dict) or not ident(ref.get("run_id")) or ref.get("session_id") != session
                    or not uint(idx) or not uint(obs) or obs == 0):
                warnings.append(f"index {n}: invalid move settlement witness")
                continue
            if event == "world.move_pose_unknown" and d.get("outcome") != "UNKNOWN":
                warnings.append(f"index {n}: invalid unknown MOVE retirement witness")
                continue
            wal.setdefault(ref["run_id"], []).append((n, idx, obs, ref,
                dict(d, result_kind="SETTLED" if event == "world.move_settled" else "RETIRED_UNKNOWN")))
        elif event == "world.receipt":
            ref = d.get("ref")
            if not isinstance(ref, dict) or not ident(ref.get("run_id")) or ref.get("session_id") != session:
                warnings.append(f"index {n}: Body receipt has no matching session/run")
                continue
            receipt = d.get("receipt")
            receipt = receipt if isinstance(receipt, dict) else {}
            body.setdefault(ref["run_id"], []).append(dict(
                request_id=ref.get("request_id"),
                operation=public_text(d.get("operation")),
                target=public_text(d.get("target")),
                outcome=public_text(receipt.get("outcome")),
                reason=public_text(receipt.get("reason")),
                observation_sequence=receipt.get("sequence") if uint(receipt.get("sequence")) else None,
            ))
        elif event == "continuity.event" and d.get("event_type") == "RUN_ENDED":
            p = d.get("payload")
            if not isinstance(p, dict) or not ident(p.get("run_id")) or d.get("session_id") != session:
                warnings.append(f"index {n}: terminal event has no matching session/run")
                continue
            key = p["run_id"]
            if key in ended:
                warnings.append(f"index {n}: duplicate run terminal")
                continue
            ended[key] = (d, p)
    selection_by_id = {d["id"]: d.get("selected") for d in panel["decisions"]}
    for key in dict.fromkeys((*applied, *ended, *body, *wal)):
        dec, ref, a = applied.get(key, (None, {}, {}))
        ev, b = ended.get(key, ({}, {}))
        origin = public_text(ev.get("source"))
        if key not in ended:
            warnings.append("applied run has no terminal event")
        if key not in applied and origin != "Reflex":
            warnings.append("terminal run has no application JOIN")
        if ref.get("request_id") and b.get("request_id") and ref.get("request_id") != b["request_id"]:
            warnings.append("run request ID mismatched; terminal not joined")
            ev, b = {}, {}
        action = skill_name(a.get("skill")) or skill_name(b.get("skill_id"))
        if dec in selection_by_id and selection_by_id[dec] not in (action, None):
            warnings.append("run Skill differs from selected Skill; decision not joined")
            dec = None
        expected_request = ref.get("request_id") or b.get("request_id")
        seen_receipts = []
        for row in body.get(key, []):
            if expected_request and expected_request != row["request_id"]:
                warnings.append("Body receipt request ID mismatched; not joined")
            else:
                seen_receipts.append(row)
        move_parts = {}
        target = public_text(a.get("target") or b.get("target"))
        for n, idx, obs, wref, part in wal.get(key, []):
            if (action != "MOVE" or not expected_request or wref.get("request_id") != f"{expected_request}:part:{idx}"
                    or (target is not None and part.get("target") != target) or idx in move_parts):
                warnings.append(f"index {n}: settlement not joined to exact MOVE part")
                continue
            move_parts[idx] = dict(index=idx, status=part["result_kind"], obs_seq=obs,
                                   outcome=public_text(part.get("outcome")), reason=public_text(part.get("reason")))
        parts = [move_parts[i] for i in sorted(move_parts)]
        if parts:
            if sorted(move_parts) != list(range(len(parts))):
                warnings.append("missing MOVE settlement part index")
            if any(a["obs_seq"] >= b["obs_seq"] for a, b in zip(parts, parts[1:])):
                warnings.append("non-increasing MOVE settlement observations; parts not joined")
                parts = []
        panel["runs"].append(dict(
            run_id=key, decision_id=dec, origin=origin, skill=action,
            request_id=ref.get("request_id") or b.get("request_id"),
            target=target,
            target_source=public_text(a.get("target_source")),
            target_observation_seq=a.get("target_observation_seq") if uint(a.get("target_observation_seq")) else None,
            parts=parts or None, world_receipts=seen_receipts if seen_receipts else None,
            outcome=public_text(b.get("outcome")), reason=public_text(b.get("reason")),
            native_segment_count=(
                b["native_evidence"].get("segments") if isinstance(b.get("native_evidence"), dict) else None
            ),
        ))
        for q in inference_runs.get(key, []):
            if b:
                q["runtime_outcome"] = public_text(b.get("outcome"))
                q["reason"] = public_text(b.get("reason"))
    saves = [r for r in rows if r[2] == "runtime.final_save" and uint(r[3].get("generation"))]
    if saves:
        mt, doc = saves[-1][1], saves[-1][3]
        if start <= mt <= cleanup_end and doc.get("session_id", session) == session:
            panel["shutdown"]["self_final_save"] = True
            panel["shutdown"]["self_save_generation"] = doc["generation"]
        else:
            warnings.append("final save time or session mismatch")
    panel["ordinary_l1_coverage"] = "partial" if warnings else "complete"
    panel["warnings"] = warnings
    return panel


def open_trace(path):
    rows, warnings = [], []
    with path.open(encoding="utf-8") as src:
        for number, line in enumerate(src, 1):
            try:
                rows.append((number, json.loads(line)))
            except json.JSONDecodeError:
                warnings.append(f"line {number}: invalid JSON; not used")
    return rows, warnings


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("trace", type=Path)
    args = p.parse_args()
    try:
        result = convert(*open_trace(args.trace))
    except (OSError, ValueError) as exc:
        p.exit(2, f"ERROR: {exc}\n")
    for warning in result["warnings"]:
        print(f"WARNING: {warning}", file=sys.stderr)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
