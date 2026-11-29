"""Summarize frozen per-arm study directories; publish counts, never inputs or prompts."""
import argparse
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import sqlite3


CORE = ("direct_one", "direct_multi", "basic_agent", "full", "no_fewshot", "no_restart", "no_target")
INFO = ("ru_translation", "black_box", "hidden_reference")
OPTIONAL = ("no_computational", "reference_free", "no_statement", "minimal_information")
TASKS = ("agc034_a", "abc156_c", "abc127_e")
UNKNOWN = {"unsupported", "reference_failure", "execution_unconfirmed"}
VALID = {"reference_failure", "semantic_match", "accepted", "execution_unconfirmed"}
FIELDS = ("task arm scheduled status stop_reason physical_calls http_429 provider_errors "
          "prompt_tokens_known completion_tokens_known total_tokens_known token_usage_missing "
          "search_seconds audit_items saved_items classified_inputs outside_domain parse_errors unknown_semantics "
          "accepted_items unique_inputs repeated_inputs search_reference_exec search_submission_exec "
          "verification_pairs generator_calls target_calls restarts search_calls summary_calls retry_calls "
          "selected_key selected_outcome local accepted oracle false_confirmation first_oracle_call "
          "first_accepted_final_call outcome_counts").split()


def read(path, default=None):
    return json.loads(path.read_bytes()) if path.exists() else default


def reserved_calls(folder):
    path = folder / "ledger.sqlite"
    if not path.exists():
        return {}
    with sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True) as db:
        return {(task, arm): n for task, arm, n in db.execute(
            "select task, arm, count(*) from calls group by task, arm")}


def direct_input(folder, index):
    raw = read(folder / "wire" / f"{index:03}" / "response.json")
    if not raw:
        return None
    try:
        item = json.loads(raw["choices"][0]["message"]["content"])
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    return item["stdin"].encode() if (isinstance(item, dict) and set(item) == {"stdin"}
                                      and isinstance(item["stdin"], str)) else None


def origins(folder, outcomes, direct):
    seen = set()
    repeats = 0
    call_by_key = {}
    for key in outcomes:
        data = None
        if direct:
            call_by_key[key] = int(key)
            data = direct_input(folder, int(key))
        elif key.startswith("rejected-"):
            item = read(folder / "search/domain_rejected" / (key.split("-", 1)[1] + ".json"), {})
            call_by_key[key] = (item.get("origin") or {}).get("call_id")
            if isinstance(item.get("stdin"), str):
                data = item["stdin"].encode()
        else:
            case = folder / "search/observations" / key
            call_by_key[key] = (read(case / "origin.json", {}).get("call_origin") or {}).get("call_id")
            if (case / "input.txt").exists():
                data = (case / "input.txt").read_bytes()
        if data is not None:
            digest = hashlib.sha256(data).digest()
            repeats += int(digest in seen)
            seen.add(digest)
    return call_by_key, len(seen), repeats


def scheduled(task, arm):
    return (task in TASKS and arm in CORE) or (task in TASKS[:2] and arm in INFO)


def row_for(root, task, arm, ledger):
    share = arm == "direct_one"
    direct = arm in ("direct_one", "direct_multi")
    source = "direct_multi" if share else arm
    folder = root / task / source
    is_scheduled = scheduled(task, arm)
    row = dict.fromkeys(FIELDS)
    row.update(task=task, arm=arm, scheduled=int(is_scheduled), status="not_run",
               stop_reason="outside_scheduled_slice" if not is_scheduled else "not_started", physical_calls=0)
    if not folder.is_dir():
        return row
    outcome = read(folder / "result.json", {})
    report = read(folder / "search.json", {})
    usage = read(folder / "requests.json", outcome.get("calls", []))
    calls = ledger.get((task, source), len(usage))
    if share:
        calls = min(calls, 1)
        usage = usage[:1]
    token_fields = ("prompt_tokens", "completion_tokens", "total_tokens")
    row.update(status="partial", stop_reason="interrupted_before_result", physical_calls=calls,
               http_429=sum(c.get("http") == 429 for c in usage),
               provider_errors=sum(c.get("http") != 200 for c in usage),
               token_usage_missing=calls - sum(all(f in (c.get("usage") or {}) for f in token_fields) for c in usage))
    for key in token_fields:
        row[key + "_known"] = sum((c.get("usage") or {}).get(key, 0) for c in usage)
    if not outcome:
        return row
    outcomes = outcome["outcomes"]
    chosen = outcome["chosen"]
    if share:
        outcomes = {k: v for k, v in outcomes.items() if k == "1"}
        chosen = "1" if "1" in outcomes and outcomes["1"] != "parse_error" else None
    if direct:
        saved = {str(i) for i, item in enumerate(usage, 1) if item.get("http") == 200}
    else:
        saved = {p.parent.name for p in (folder / "search/observations").glob("*/input.txt")}
        saved.update("rejected-" + p.stem for p in (folder / "search/domain_rejected").glob("*.json"))
    if saved != set(outcomes):
        raise ValueError(f"{task}/{arm}: saved proposals and replay outcomes differ")
    selected = outcomes.get(chosen)
    counts = Counter(outcomes.values())
    local = outcome["local"]
    stats = outcome.get("agent", {})
    call_by_key, unique, repeated = origins(folder, outcomes, direct)
    accepted_keys = [k for k, v in outcomes.items() if v == "accepted"]
    if any(call_by_key[k] is None for k in accepted_keys):
        raise ValueError(f"{task}/{arm}: accepted case lacks origin")
    verification = None
    if selected == "accepted":
        if direct:
            verification = call_by_key[chosen]
        else:
            solution, = report["solutions"].values()
            proof = read(folder / "search" / solution["verification"])
            if not proof["verified"] or proof["case_id"] != chosen:
                raise ValueError(f"{task}/{arm}: verification mismatch")
            verification = proof["origin"]["call_id"]
    calls_meta = [read(p) for p in (folder / "search/agent/calls").glob("*/metadata.json")]
    tools = [read(p) for p in (folder / "search/agent/calls").glob("*/tool-*.json")]
    seconds = outcome["seconds"]
    if share:
        seconds = (usage[0]["finished_at"] - outcome["started_at"]) if usage else None
    row.update(status="finished", stop_reason=("first_response" if share and outcomes else outcome["stop"]),
               search_seconds=round(seconds, 3) if seconds is not None else None, audit_items=len(outcomes), saved_items=len(saved),
               classified_inputs=sum(counts[k] for k in VALID), outside_domain=counts["outside_domain"],
               parse_errors=counts["parse_error"], unknown_semantics=sum(counts[k] for k in UNKNOWN),
               accepted_items=len(accepted_keys), unique_inputs=unique,
               repeated_inputs=repeated + (report.get("counts", {}).get("duplicates", 0) if not direct else 0),
               search_reference_exec=report.get("reference_executions", 0),
               search_submission_exec=report.get("submission_executions", 0),
               verification_pairs=report.get("verification_pairs", 0),
               generator_calls=sum(t.get("name") == "run_generator" for t in tools),
               target_calls=sum(m.get("search_mode") == "target" for m in calls_meta),
               restarts=stats.get("restarts", 0), search_calls=calls if direct else stats.get("search_calls", 0),
               summary_calls=stats.get("summary_calls", 0), retry_calls=stats.get("retry_calls", 0),
               selected_key=chosen, selected_outcome=selected, local=int(local) if local is not None else None,
               accepted=int(selected == "accepted"), oracle=int(bool(accepted_keys)),
               false_confirmation=int(bool(local) and selected in ("semantic_match", "invalid_input", "outside_domain")),
               first_oracle_call=min((call_by_key[k] for k in accepted_keys), default=None),
               first_accepted_final_call=verification,
               outcome_counts=json.dumps(dict(sorted(counts.items())), separators=(",", ":")))
    return row


def totals(rows):
    finished = [r for r in rows if r["status"] == "finished"]
    return dict(planned=len(rows), scheduled=sum(r["scheduled"] for r in rows),
                started=sum(r["status"] != "not_run" for r in rows), finished=len(finished),
                accepted=sum(r["accepted"] for r in finished), oracle=sum(r["oracle"] for r in finished),
                final_hsr_pct=round(100 * sum(r["accepted"] for r in finished) / len(rows), 2) if finished else None,
                oracle_hsr_pct=round(100 * sum(r["oracle"] for r in finished) / len(rows), 2) if finished else None,
                inconclusive_semantics=sum(r["unknown_semantics"] for r in finished))


def paired(rows, left, right):
    rows_left = {r["task"]: r for r in rows if r["arm"] == left and r["status"] == "finished"}
    rows_right = {r["task"]: r for r in rows if r["arm"] == right and r["status"] == "finished"}
    ids = sorted(rows_left.keys() & rows_right.keys())
    data = {"left": left, "right": right, "tasks": ids, "matched": len(ids)}
    for metric in ("accepted", "oracle"):
        diffs = Counter(rows_left[k][metric] - rows_right[k][metric] for k in ids)
        data[metric] = dict(wins=diffs[1], losses=diffs[-1], ties=diffs[0],
                            delta_pp=round(100 * (diffs[1] - diffs[-1]) / len(ids), 2) if ids else None)
    return data


def write_csv(path, columns, rows):
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def plot(path, curve):
    import xml.etree.ElementTree as ET
    root = ET.Element("svg", xmlns="http://www.w3.org/2000/svg", width="920", height="460",
                      viewBox="0 0 920 460", role="img")
    def label(x, y, text, size=14):
        node = ET.SubElement(root, "text", x=str(x), y=str(y), **{"font-family":"sans-serif","font-size":str(size)})
        node.text = str(text)
    ET.SubElement(root, "rect", width="920", height="460", fill="white")
    label(14, 26, "TrickyBugs · Независимая проверка по числу физических запросов", 22)
    label(14, 52, "Ячейка: число принятых финалов / число пар с принятым кандидатом в корпусе.")
    label(14, 74, "Знаменатель указан у строки. После остановки учитывается последнее достигнутое значение.")
    label(16, 102, "Режим (запланировано)")
    for cut in range(5):
        label(292 + cut * 120, 102, str(cut))
    for index, arm in enumerate(CORE + INFO):
        for value in (r for r in curve if r["arm"] == arm):
            cut, y = value["physical_cap"], 128 + index * 29
            if cut == 0:
                label(16, y, f"{arm} ({value['scheduled']})")
            ET.SubElement(root, "rect", x=str(268 + cut * 120), y=str(y - 18), width="90", height="24",
                          fill="#e8f2ec" if value["oracle"] else "#f3f4f5")
            label(291 + cut * 120, y, f"{value['accepted']} / {value['oracle']}")
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


def analyze(root, manifest, report):
    tasks = [item["task"] for item in read(manifest)["pairs"]]
    root = root.resolve()
    ledger = reserved_calls(root)
    rows = [row_for(root, task, arm, ledger) for task in tasks for arm in CORE + INFO + OPTIONAL]
    report.mkdir(parents=True, exist_ok=True)
    figures = report / "figures"
    figures.mkdir(exist_ok=True)
    write_csv(report / "results.csv", FIELDS, rows)
    summary = {"units":"one problem, one target, one arm", "arms": {}, "paired": [],
               "route":"hse-coder-next", "price_usd":None,
               "direct_one":"First physical attempt of direct_multi, shares calls and billing.",
               "prefix":"Separate per-pair physical call budgets. Oracle credits first issued case that later passed offline replay. Agent finals require local verification by cutoff. Independent replay occurs afterwards.",
               "coverage":"All saved proposals in finished rows receive outcomes. Outside-domain/parse items are not semantic trials. Manifest rates count accepted or oracle hits over the full declared denominator and are coverage-aware yields. Unstarted/partial outcomes are unknown."}
    curve = []
    for arm in CORE + INFO + OPTIONAL:
        group = [r for r in rows if r["arm"] == arm]
        planned = [r for r in group if r["scheduled"]]
        summary["arms"][arm] = {"manifest":totals(group), "scheduled":totals(planned)}
        for cut in range(5):
            curve.append(dict(arm=arm, physical_cap=cut, scheduled=len(planned),
                started=sum(r["status"] != "not_run" and (cut > 0 or r["physical_calls"] == 0) for r in planned),
                active=sum(cut > 0 and (r["physical_calls"] > cut or r["status"] == "partial") for r in planned),
                unstarted=sum(r["status"] == "not_run" or (cut == 0 and r["physical_calls"] > 0) for r in planned),
                accepted=sum(r["first_accepted_final_call"] is not None and r["first_accepted_final_call"] <= cut for r in planned),
                oracle=sum(r["first_oracle_call"] is not None and r["first_oracle_call"] <= cut for r in planned)))
    comparisons = [("full", other) for other in CORE + INFO if other != "full"]
    comparisons += [("basic_agent","direct_one"), ("no_target","no_restart"), ("direct_multi","direct_one")]
    summary["paired"] = [paired(rows, a, b) for a, b in comparisons]
    actual = [r for r in rows if r["arm"] != "direct_one" and r["status"] != "not_run"]
    summary["measured_usage"] = {k:sum(r[k] or 0 for r in actual) for k in (
        "physical_calls","http_429","provider_errors","prompt_tokens_known","completion_tokens_known",
        "total_tokens_known","token_usage_missing","audit_items","accepted_items","unknown_semantics")}
    (report / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    write_csv(figures / "study_prefixes.csv", curve[0].keys(), curve)
    plot(figures / "study_prefixes.svg", curve)
    return rows, summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("report_dir", type=Path)
    args = parser.parse_args()
    analyze(args.run_dir, args.manifest, args.report_dir)
