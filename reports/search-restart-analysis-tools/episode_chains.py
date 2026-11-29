"""Compare archived handoffs and actual wire requests. Emit public metadata only."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import sys


def read(path):
    return json.loads(path.read_bytes())


def payload(request):
    for message in request.get("messages", []):
        if message.get("role") != "user":
            continue
        try:
            value = json.loads(message.get("content", ""))
        except (ValueError, TypeError):
            continue
        if isinstance(value, dict) and "submissions" in value:
            return value
    return {}


def actions(folder):
    return [read(file) for file in sorted(folder.glob("tool-*.json"))]


def describe(record, earlier):
    result = record["result"]
    name = record["name"]
    try:
        arguments = json.loads(record["arguments"])
    except (ValueError, TypeError, RecursionError):
        arguments = {}
    if not isinstance(arguments, dict):
        arguments = {}
    key = "python_code" if name == "run_generator" else "stdin" if name == "test_input" else None
    value = arguments.get(key)
    digest = sha256(value.encode()).hexdigest() if isinstance(value, str) else None
    replayed = bool(record.get("replayed"))
    return {"tool": name, "status": result["status"], "replayed": replayed,
            "new_inputs": 0 if replayed else result.get("tested", 0),
            "duplicates": 0 if replayed else result.get("duplicates", 0),
            "family_seen_in_earlier_episode": (name, digest) in earlier if digest else None,
            "source_or_stdin_sha256": digest,
            "verification": dict(Counter(row["status"] for row in result.get("results", [])))}


THEMES = {
    "числовые границы": r"overflow|underflow|boundar|off.by.one|integer.limit",
    "округление": r"round|precision|floating.point|ceil|floor",
    "равенство и совпадения": r"tie.break|equality|duplicate|equal.value|equal.weight",
    "порядок элементов": r"permut|ordering|sorted|sort order",
    "рекуррентность и состояние": r"recurren|dynamic.programming|state.transition",
    "сложность и ресурсы": r"time.complexity|quadratic|time.limit|resource|large.input|scaling",
    "допустимость и семантика ответа": r"validat|semantic|multiple.correct|alternative.output",
}


def themes(hypotheses):
    prose = " ".join(str(h.get(k, "")) for h in hypotheses for k in ("mechanism", "approach")).lower()
    return [name for name, regex in THEMES.items() if re.search(regex, prose)]


def fallback_category(reason):
    if reason is None:
        return None
    known = {"unknown_target_reference", "unknown_episode_evidence_reference", "hypothesis_lacks_this_episode_evidence",
             "evidence_belongs_to_different_target", "unknown_source_line_reference", "unknown_reference_in_summary_text",
             "invalid_hypothesis_schema", "invalid_summary_schema", "invalid_or_sensitive_summary_json",
             "absent_response", "unexpected_tool_call", "incomplete_summary", "empty_summary", "context_budget"}
    if reason in known:
        return reason
    if reason.startswith(("missing_hypothesis_", "invalid_hypothesis_", "expected nonempty text items")):
        return "invalid_hypothesis_or_note_field"
    return "other_diagnostic"


def reference_shape(ref):
    if not isinstance(ref, str):
        return "non_string"
    if "/" in ref:
        return "artifact_path"
    if ".." in ref or re.search(r"\d[-–]\d", ref):
        return "range"
    if re.fullmatch(r"call:0\d+", ref):
        return "zero_padded_call"
    if re.fullmatch(r"call:\d+", ref):
        return "search_call_not_observed_by_boundary"
    if re.fullmatch(r"(?:case|candidate)-\d+", ref):
        return "case_or_candidate_not_observed_with_exact_id"
    for delim, label in (("-", "hyphen"), ("_", "underscore"), (" ", "space"), ("#", "hash")):
        if re.fullmatch(r"call" + re.escape(delim) + r"\d+", ref, re.I):
            return "call_" + label + "_integer"
    if re.fullmatch(r"call[: #_-]*\d+\s*(?:[,;|/]\s*(?:case|candidate|call)[#:_ -]*\d+)+", ref, re.I):
        return "multiple_refs_in_one_string"
    if re.search(r"\bcall", ref, re.I):
        return "other_call_notation"
    if re.search(r"case|candidate", ref, re.I):
        return "other_case_or_candidate_notation"
    return "other_reference_format"


def analyze_rejected_references(response_file, known):
    if not response_file.is_file():
        return None, None
    response = read(response_file)
    try:
        text = response["choices"][0]["message"]["content"].strip()
        match = re.fullmatch(r"```(?:json)?\s*\n(.*?)\n```", text, re.DOTALL)
        parsed = json.loads(match[1] if match else text)
        groups = [h["evidence_refs"] for h in parsed["hypotheses"]]
        if any(not isinstance(group, list) for group in groups):
            return None, None
    except (AttributeError, TypeError, KeyError, IndexError, ValueError):
        return None, None
    shapes = Counter(reference_shape(ref) for group in groups for ref in group
                     if not isinstance(ref, str) or ref not in known)
    if any(not group for group in groups):
        shapes["no_refs_in_hypothesis"] += sum(not group for group in groups)
    # Post-run diagnostic only: measure how often splitting list items could
    # remove this specific error. Each literal atom must already exist.
    remaining = 0
    repaired = 0
    for group in groups:
        if not group:
            remaining += 1
        for ref in group:
            if isinstance(ref, str) and ref in known:
                continue
            atoms = re.split(r"\s*[,;|]\s*", ref) if isinstance(ref, str) else []
            if len(atoms) > 1 and all(a in known for a in atoms):
                repaired += 1
            else:
                remaining += 1
    return dict(shapes), {"matched_by_literal_split": repaired, "remaining_unknown_or_empty": remaining}


def replay_summary(folder, sources, prior, journal, case_scopes, candidates, validator):
    """Rebuild evidence visibility from the immutable cases and archived actions."""
    parse, strict_json, reply_class = validator
    start, end = journal["first_search_call"], journal["last_search_call"]
    current = {}
    for case_id, (number, outcomes) in case_scopes.items():
        if start <= number <= end:
            current[case_id] = set(outcomes)
            for alias, candidate in outcomes.items():
                if candidate:
                    current[candidate] = {alias}
    for fact in journal["facts"]:
        targets = set()
        current[f"call:{fact['call']}"] = targets
        for action in fact["actions"]:
            targets.update(action.get("outcomes", {}))
            for check in action.get("checks", []):
                if "target" in check:
                    targets.add(check["target"])
                cid = check.get("candidate_id")
                if cid in candidates:
                    case_id, alias = candidates[cid]
                    current[cid] = {alias}
                    current.setdefault(case_id, set()).add(alias)
    for ref, targets in current.items():
        prior.setdefault(ref, set()).update(targets)
    if folder is None or not (folder / "response.json").is_file():
        return None
    choice = read(folder / "response.json")["choices"][0]
    message = choice["message"]

    def verdict(raw):
        reply = reply_class(raw, {}, finish_reason=choice["finish_reason"], has_tool_calls=bool(message.get("tool_calls")))
        try:
            return "accepted", parse(reply, sources, prior, current)
        except ValueError as exc:
            return fallback_category(str(exc)), None

    original, interpretation = verdict(message["content"])
    expected = fallback_category(journal.get("fallback_reason")) or "accepted"
    if original != expected or interpretation != journal["model_interpretation"]:
        raise ValueError("archived summary could not be reproduced by supplied harness")
    result = {"original": original, "after_literal_split": original}
    if original != "unknown_episode_evidence_reference":
        return result
    obj = strict_json(message["content"])
    for hypothesis in obj["hypotheses"]:
        expanded = []
        for item in hypothesis["evidence_refs"]:
            atoms = re.split(r"\s*[,;|]\s*", item)
            expanded.extend(atoms if len(atoms) > 1 and all(atom in prior for atom in atoms) else [item])
        hypothesis["evidence_refs"] = expanded
    result["after_literal_split"] = verdict(json.dumps(obj, ensure_ascii=False))[0]
    return result


def compare_task(task, validator=None):
    ep_root = task / "agent/episodes"
    logs = {}
    for folder in sorted((task / "agent/calls").glob("[0-9]*")):
        if (folder / "metadata.json").is_file():
            meta = read(folder / "metadata.json")
            logs[meta["call_id"]] = (meta, folder)
    initial = payload(read(logs[min(logs)][1] / "request.json")) if logs else {}
    reference_origins = {f"call:{n}": n for n, (meta, _) in logs.items() if meta.get("request_kind") == "search"}
    case_scopes, candidate_scopes, prior_refs = {}, {}, {}
    sources = {k: len(v["source"].splitlines()) for k, v in initial.get("submissions", {}).items()}
    if "reference" in initial:
        sources["reference"] = len(initial["reference"]["source"].splitlines())
    for case in (task / "observations").glob("case-*/origin.json"):
        origin = read(case)
        reference_origins[origin["id"]] = origin["call_origin"]["call_id"]
        if validator:
            outcomes = {alias: d.get("candidate_id") for alias, d in read(case.with_name("comparison.json")).get("outcomes", {}).items()}
            case_scopes[origin["id"]] = (origin["call_origin"]["call_id"], outcomes)
            for alias, candidate in outcomes.items():
                if candidate:
                    candidate_scopes[candidate] = origin["id"], alias
    for path in (task / "candidates").glob("candidate-*.json"):
        candidate = read(path)
        if candidate["case_id"] in reference_origins:
            reference_origins[candidate["candidate_id"]] = reference_origins[candidate["case_id"]]
    journals = []
    reports = []
    for path in sorted(ep_root.glob("*/handoff.json")):
        journal = read(path)
        eid = journal["episode_id"]
        journals.append(journal)
        summary_num = journal.get("summary_call")
        offline = replay_summary(logs[summary_num][1] if summary_num in logs else None, sources, prior_refs, journal,
                                 case_scopes, candidate_scopes, validator) if validator else None
        starts = [n for n, (m, _) in logs.items() if m.get("episode_id") == eid + 1 and
                  m.get("request_kind") == "search"]
        if not starts:
            continue
        start = starts[0]
        request = read(logs[start][1] / "request.json")
        data = payload(request)
        memory = data.get("episode_memory", {})
        wire = memory.get("episodes", [])
        prev = {e["episode"]: e for e in wire}
        retained = [i["episode_id"] for i in journals if i["episode_id"] in prev and
                    i["model_interpretation"] == prev[i["episode_id"]].get("model_interpretation")]
        seen = set()
        for n, (meta, folder) in logs.items():
            if n >= start:
                break
            for rec in actions(folder):
                row = describe(rec, set())
                if row["source_or_stdin_sha256"]:
                    seen.add((row["tool"],row["source_or_stdin_sha256"]))
        first_action = next((n for n in starts if actions(logs[n][1])), None)
        follow = read(ep_root / f"{eid + 1:03}" / "progress.json")
        trigger = journal["trigger"]
        prior = read(path.parent / "progress.json")
        window = set(trigger["window"])
        window_turns = [turn for turn in prior if turn["call_id"] in window]
        model = journal.get("model_interpretation") or {}
        summary_num = journal.get("summary_call")
        summary_request = read(logs[summary_num][1] / "request.json") if summary_num in logs else {}
        invalid_shapes, split_diagnostic = None, None
        if journal.get("fallback_reason") == "unknown_episode_evidence_reference" and summary_num in logs:
            known = {ref for ref, n in reference_origins.items() if n <= journal["last_search_call"]}
            invalid_shapes, split_diagnostic = analyze_rejected_references(logs[summary_num][1] / "response.json", known)
        verification = Counter(row["status"] for turn in follow for fact in turn["actions"]
                               for row in fact["verification"])
        current_wire = prev.get(eid, {})
        wire_fact_ids = [n for row in current_wire.get("facts", []) for n in (row["calls"] if "calls" in row else [row["call"]])]
        state = data.get("state", {})
        reports.append({
            "task": task.name, "from_episode": eid, "to_episode": eid + 1,
            "from_search_calls": [journal["first_search_call"],journal["last_search_call"]],
            "trigger": trigger["reason"], "targets": trigger["targets"], "trigger_window": trigger["window"],
            "window_new_inputs": sum(t["new_inputs"] for t in window_turns),
            "window_action_statuses": dict(Counter(a["tool"] + "/" + a["status"] for t in window_turns for a in t["actions"])),
            "window_signals": dict(sum((Counter(t["signals"]) for t in window_turns), Counter())),
            "summary_call": summary_num, "summary_wire_without_tools": bool(summary_request) and not
            any(k in summary_request for k in ("tools","tool_choice")), "fallback": journal["fallback"],
            "fallback_category": fallback_category(journal.get("fallback_reason")),
            "unrecognized_reference_shapes_in_raw_summary": invalid_shapes,
            "offline_literal_reference_split": split_diagnostic,
            **({"offline_unchanged_validator": offline} if validator else {}),
            "facts_in_archived_handoff": len(journal["facts"]),
            "hypothesis_count": len(model.get("hypotheses", [])), "hypothesis_themes": themes(model.get("hypotheses", [])),
            "hypothesis_evidence_ref_counts": [len(h.get("evidence_refs", [])) for h in model.get("hypotheses", [])],
            "wire": {"call": start, "roles": [m["role"] for m in request["messages"]],
                     "all_prior_ids": [i["episode"] for i in wire], "retained_interpretations": retained,
                     "all_interpretations_equal": retained == [j["episode_id"] for j in journals],
                     "task_and_sources_equal": bool(initial) and all(k in data and data[k] == initial.get(k) for k in
                     ("statement", "reference", "submissions", "limits", "output_comparison")),
                     "view": memory.get("view"), "omitted_fallback_comments": current_wire.get("omitted_fallback_note_count"),
                     "recorded_call_ids_in_current_wire_facts": len(wire_fact_ids),
                     "exact_search_call_ids_retained": wire_fact_ids == [r["call"] for r in journal["facts"]],
                     "fresh_calls_before_first_tool": (starts.index(first_action) if first_action is not None else None),
                     "pending": state.get("pending_count"), "remaining_cases": state.get("remaining_cases"),
                     "remaining_requests": state.get("remaining_physical_requests")},
            "first_action_call": first_action, "first_actions": [] if first_action is None else [
                describe(rec, seen) for rec in actions(logs[first_action][1])],
            "next_episode_last_search_call": starts[-1], "next_episode_new_inputs": sum(t["new_inputs"] for t in follow),
            "next_episode_first_signal": next(({"call":t["call_id"],"signals":t["signals"]} for t in follow if t["signals"]),None),
            "local_confirmations": [{"call": t["call_id"], "targets":[r["target"] for a in t["actions"]
                for r in a["verification"] if r.get("status") == "locally_verified_under_generated_check"]}
                for t in follow if t["signals"].get("newly_verified")],
            "next_episode_signals": dict(sum((Counter(t["signals"]) for t in follow), Counter())),
            "next_episode_verification": dict(verification),
        })
    return reports


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("run", type=Path, nargs="+")
    p.add_argument("--harness", type=Path, help="Pinned hse-agent-v3 directory for offline full summary parser replay")
    args = p.parse_args()
    validator = None
    if args.harness:
        sys.path.insert(0, str(args.harness.resolve()))
        from harness.handoff import parse_interpretation, strict_json
        from harness.runtime.openrouter import Reply
        validator = parse_interpretation, strict_json, Reply
    reports = []
    for run in args.run:
        result = read(run / "result.json")
        rows = [r for task in sorted((run / "tasks").iterdir()) if task.is_dir() for r in compare_task(task, validator)]
        reports.append({"run_id": result["run_id"], "status": result["status"], "boundaries": rows})
    print(json.dumps(reports[0] if len(reports) == 1 else reports, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
