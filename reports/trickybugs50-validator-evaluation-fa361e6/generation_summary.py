"""Verify a completed validator run and export a compact, source-free event summary."""
import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def role(directory, entry, kind):
    result = read(directory / "result.json")
    raw = (directory / "events.jsonl").read_bytes()
    if (sha(raw), entry["task"], entry["statement_sha256"], kind) != (
        result["trace_sha256"], result["task"], result["statement_sha256"], result["kind"]
    ):
        raise ValueError(f"identity mismatch: {directory}")
    rounds, counts, failures = {}, Counter(), []
    accepted_rounds, caches, syntax_ok = [], [], []
    for e in map(json.loads, raw.splitlines()):
        name = e["name"]
        if name.startswith(("submission.", "generator.", "reference.", "sandbox.dispatch", "sandbox.result")):
            raise ValueError(f"forbidden stage {name}")
        inp, out = e.get("input", {}), e.get("output", {})
        if name == "validator.cache":
            caches.append(out["status"])
        if name in {"builder.extract", "builder.build", "evaluator.review"}:
            counts["llm/" + name + "/" + out["status"]] += 1
            if out["status"] != "ok":
                failures.append({"operation": name, "round": inp["iteration"] + 1,
                                 "reason": out["error"], "finish_reason": out.get("finish_reason")})
        if name in {"builder.build", "evaluator.review", "validator.construction",
                    "validator.syntax", "validator.fixture", "validator.evaluation"}:
            it = inp["iteration"] + 1
            r = rounds.setdefault(it, {"round": it})
            if name == "validator.construction":
                r["construction"] = out["construction"]
                counts["construction/" + out["construction"]] += 1
            elif name == "validator.syntax":
                counts["syntax/" + out["status"]] += 1
                diagnostic = out.get("error") or {}
                r.setdefault("syntax_checks", []).append(dict(
                    status=out["status"], automatic_repair=inp["automatic_repair"],
                    message=diagnostic.get("message"), line=diagnostic.get("line"), code_sha256=inp["code_sha256"]))
                if out["status"] == "ok":
                    syntax_ok.append(inp["code_sha256"])
                if diagnostic.get("message"):
                    counts["syntax_diagnostic/" + diagnostic["message"]] += 1
                if inp["automatic_repair"]:
                    counts["syntax/automatic_recheck"] += 1
            elif name == "validator.fixture":
                counts["fixture/" + out["observed"]["status"]] += 1
                if kind == "input" and "stdout" in inp["fixture"]:
                    raise ValueError("input fixture includes stdout on one-stream ABI")
            elif name == "validator.evaluation":
                r.update(accepted=out["accepted"], findings=len(out["findings"]),
                         mismatches=len(out["mismatches"]), label_errors=len(out["label_errors"]),
                         fixture_conflicts=len(out["fixture_conflicts"]))
                if out["accepted"]:
                    accepted_rounds.append(it)
        if name == "validator.fixture_relabel":
            counts["fixture/relabel"] += 1
    attempt = result["accepted_iteration"]
    attempt = None if attempt is None else attempt + 1
    if caches != ["miss"] or accepted_rounds != ([attempt] if result["status"] == "accepted" else []):
        raise ValueError(f"unexpected cache or acceptance state for {directory}")
    code_hash = None
    if attempt is not None:
        art = (directory / "accepted-validator.json").read_bytes()
        code_hash = sha(json.loads(art)["code"].encode())
        if sha(art) != result["artifact_sha256"] or code_hash != syntax_ok[-1]:
            raise ValueError(f"accepted candidate differs from checked source: {directory}")
    return dict(row=entry["row"], task=entry["task"], kind=kind, status=result["status"],
                accepted_attempt=attempt, rounds=list(rounds.values()), events=counts, failures=failures,
                result_sha256=sha((directory / "result.json").read_bytes()), trace_sha256=sha(raw),
                code_sha256=code_hash, trace_delivery=result["trace_delivery"]["status"])


def aggregate(rows):
    data = {}
    for kind in ("input", "output"):
        group = [r for r in rows if r["kind"] == kind]
        if len({r["task"] for r in group}) != 50 or len(group) != 50:
            raise ValueError(f"incomplete {kind} group")
        counts = Counter()
        for r in group:
            counts.update(r["events"])
        data[kind] = dict(status=Counter(r["status"] for r in group), events=counts,
                          accepted_by_round=Counter(r["accepted_attempt"] for r in group if r["accepted_attempt"]),
                          delivery=Counter(r["trace_delivery"] for r in group),
                          failures=Counter(f["reason"] for r in group for f in r["failures"]))
    return data


def main(run, output):
    meta = read(run / "metadata.json")
    done = read(run / "completion.json")
    expected = [f"results/{row['task']}/{kind}/result.json" for row in meta["ordered_tasks"]
                for kind in ("input", "output")]
    if sorted(done["results"]) != sorted(expected) or done["records"] != 100:
        raise ValueError("incomplete generation")
    rows = [role(run / "results" / e["task"] / kind, e, kind) for e in meta["ordered_tasks"]
            for kind in ("input", "output")]
    output.mkdir(parents=True, exist_ok=True)
    with (output / "roles.jsonl").open("w", encoding="utf-8") as stream:
        for row in rows:
            print(json.dumps(row, sort_keys=True, ensure_ascii=False), file=stream)
    result = {k: meta[k] for k in ("started_utc", "source_git_revision", "image", "source_sha256",
                                   "prompt_schema_sha256", "manifest_sha256", "provenance_sha256")}
    result.update(finished_utc=done["finished_utc"], roles=aggregate(rows))
    (output / "generation.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    main(args.run, args.output)
