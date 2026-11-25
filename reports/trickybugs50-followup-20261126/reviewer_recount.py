"""Recount reviewer failures and syntax checks from saved validator traces."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path


def recount(run):
    meta = json.loads((run / "metadata.json").read_bytes())
    profile = meta["config"]
    totals, errors, failures = Counter(), Counter(), []
    for f in sorted((run / "results").glob("*/*/result.json")):
        result = json.loads(f.read_bytes())
        trace = (f.parent / "events.jsonl").read_bytes()
        if hashlib.sha256(trace).hexdigest() != result["trace_sha256"]:
            raise ValueError(f"trace mismatch {f}")
        totals["terminal_" + result["status"]] += 1
        for event in map(json.loads, trace.splitlines()):
            name, out = event["name"], event.get("output", {})
            if name == "validator.syntax":
                totals["syntax_" + out["status"]] += 1
            if name != "evaluator.review":
                continue
            totals["review_" + out["status"]] += 1
            if out["status"] != "malformed_response":
                continue
            error = out["error"]
            errors[error] += 1
            raw = out["response"]
            entry = dict(task=result["task"], kind=result["kind"], round=event["input"]["iteration"] + 1,
                         finish_reason=out["finish_reason"], error=error, response_bytes=len(raw.encode()))
            if out["finish_reason"] == "stop":
                decoded = json.loads(raw)
                entry["top_level_keys"] = sorted(decoded)
                if isinstance(decoded.get("findings"), list):
                    entry["finding_bytes"] = [len(s.encode()) for s in decoded["findings"] if isinstance(s, str)]
            failures.append(entry)
    return {"source_revision": meta["source_git_revision"], "budget_repairs": profile["repairs"]["validator"],
            "model_max_tokens": profile["model_settings"]["max_tokens"], "totals": totals,
            "review_errors": errors, "failed_reviews": failures}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    print(json.dumps(recount(parser.parse_args().run), indent=2, sort_keys=True))
