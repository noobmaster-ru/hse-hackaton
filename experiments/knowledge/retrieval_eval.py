"""Evaluate frozen expert-labeled search profiles without an LLM, Docker or target solutions."""
import argparse
import gc
import hashlib
import json
import math
import os
from pathlib import Path
import platform
from statistics import mean, median
import subprocess
import sys
from time import perf_counter

from experiments.validator_eval import ROOT
from v2.generation import knowledge_config
from v2.knowledge import KnowledgeIndex

DEFAULT_QUERIES = Path(__file__).with_name("queries.jsonl")
MODES = ("tags_only", "bm25_only", "hybrid")


def current_rss_bytes():
    # ps reports resident memory in KiB on Linux and macOS, including allocator slack.
    return int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(os.getpid())])) * 1024


def ranking_metrics(ranks):
    if not ranks:
        return None
    return {**{f"hit@{k}": mean(0 < rank <= k for rank in ranks) for k in (1, 3, 5)},
            "MRR": mean(1 / rank if rank else 0 for rank in ranks)}


def evaluate_mode(kb, mode, probes):
    settings = knowledge_config({"path": str(kb.resolve()), "retrieval_mode": mode})
    rss = current_rss_bytes()
    started = perf_counter()
    idx = KnowledgeIndex(settings)
    build_seconds = perf_counter() - started
    gc.collect()
    memory_delta = current_rss_bytes() - rss
    results = []
    for probe in probes:
        started = perf_counter()
        ranking = idx.retrieve(probe["profile"], "", "")
        retrieval_ms = 1000 * (perf_counter() - started)
        bundle = idx.bundle(ranking, set(), 1)
        ranked = [{**{k: row[k] for k in ("pattern_id", "score", "components", "bm25_raw")},
                   **{k: [v["id"] for v in row[k]] for k in ("cases", "recipes")}}
                  for row in ranking["ranking"]]
        ids = [row["pattern_id"] for row in ranked]
        rank = next((n for n, ident in enumerate(ids, 1) if ident in probe["relevant"]), 0)
        results.append({"id": probe["id"], "scope": probe["scope"], "expected": probe["relevant"],
                        "near_misses": probe["near_misses"], "first_relevant_rank": rank,
                        "near_misses_in_top3": [i for i in ids[:3] if i in probe["near_misses"]],
                        "ranking": ranked, "retrieval_ms": retrieval_ms, "bundle": {k: bundle[k] for k in
                        ("pattern_ids", "case_ids", "recipe_ids", "bytes", "truncated", "dropped")},
                        "excluded": ranking["excluded_counts"], "warnings": ranking["warnings"]})
    labeled = [r for r in results if r["scope"] == "labeled"]
    latencies = sorted(r["retrieval_ms"] for r in results)
    bundles = [r["bundle"] for r in results if r["bundle"]["pattern_ids"]]
    return {"mode": mode, "settings": settings, "snapshot": idx.metadata, "build_seconds": build_seconds,
            "resident_growth_bytes": memory_delta, "queries": len(results), "labeled": len(labeled),
            "ranking_metrics": ranking_metrics([r["first_relevant_rank"] for r in labeled]),
            "negative_with_results": [r["id"] for r in results if r["scope"] == "negative" and r["ranking"]],
            "coverage_gap_with_results": [r["id"] for r in results if r["scope"] == "coverage_gap" and r["ranking"]],
            "labeled_with_empty_result": [r["id"] for r in labeled if not r["ranking"]],
            "median_ms": median(latencies), "p95_ms": latencies[math.ceil(.95 * len(latencies)) - 1],
            "nonempty_bundles": len(bundles), "bundles_with_cases": sum(bool(b["case_ids"]) for b in bundles),
            "bundles_with_recipes": sum(bool(b["recipe_ids"]) for b in bundles),
            "bundle_bytes_median": median([b["bytes"] for b in bundles]) if bundles else 0,
            "bundle_bytes_max": max((b["bytes"] for b in bundles), default=0), "results": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kb", type=Path, required=True)
    parser.add_argument("--queries", type=Path, default=DEFAULT_QUERIES)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--mode", choices=MODES, help="Measure only one retrieval mode")
    args = parser.parse_args()
    raw = args.queries.read_bytes()
    probes = [json.loads(line) for line in raw.splitlines() if line.strip()]
    if not probes or len({r["id"] for r in probes}) != len(probes):
        parser.error("Expected distinct labeled search profiles")
    if args.mode:
        report = evaluate_mode(args.kb, args.mode, probes)
    else:
        # Cold worker for each mode; the loader's process-wide cache would distort load timing.
        command = [sys.executable, "-m", "experiments.knowledge.retrieval_eval", "--kb", str(args.kb.resolve()),
                   "--queries", str(args.queries.resolve()), "--mode"]
        report = {"queries_sha256": hashlib.sha256(raw).hexdigest(), "system": platform.platform(),
                  "python": platform.python_version(), "runs": [json.loads(subprocess.check_output(
                      [*command, mode], cwd=ROOT)) for mode in MODES]}
    encoded = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if args.output:
        args.output.write_text(encoded, encoding="utf-8")
    else:
        print(encoded, end="")


if __name__ == "__main__":
    main()
