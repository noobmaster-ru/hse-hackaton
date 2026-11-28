"""Batch-local admission control. All physical OpenRouter calls go through Agents._complete."""
import json
import os
from pathlib import Path
import signal
import sys
from threading import Lock
import time

root = Path(__file__).resolve().parent
sys.path.insert(0, str(root / "runner"))
from v2 import collector
from v2.dataset_run import collect_entry
from v2.pipeline import run
from v2.provider import ProviderError
from v2.roles import Agents

os.umask(0o077)
signal.signal(signal.SIGTERM, collector.stop)
signal.signal(signal.SIGINT, collector.stop)
physical_call = Agents._complete
lock = Lock()
next_start = 0.0

def throttled(self, request, metadata, *args):
    global next_start
    for attempt in range(1, 8):
        while True:
            with lock:
                delay = next_start - time.monotonic()
                if delay <= 0:
                    next_start = time.monotonic() + 4
                    break
            time.sleep(delay)
        try:
            return physical_call(self, request, {**metadata, "rate_limit_attempt": attempt}, *args)
        except ProviderError as error:
            if "returned HTTP 429," not in str(error) or attempt == 7:
                raise
            with lock:
                self.retry_count += 1
                next_start = max(next_start, time.monotonic() + min(120, 10 * 2**(attempt-1)))

Agents._complete = throttled

previous = {}
for path in sorted((root / "state/runs").glob("*/report.json"), key=lambda p:p.stat().st_mtime):
    report = json.loads(path.read_bytes())
    if report.get("finished_at") and report.get("selected_candidate_id") and (path.parent/"candidate.input").is_file():
        previous[report["target_id"]] = report

def track(*args, **kwargs):
    target = kwargs["target_id"]
    report = previous.get(target)
    reused = report is not None
    def execute(*args, **kwargs):
        nonlocal report
        if report is None:
            report = run(*args, **kwargs)
        return report
    row = collect_entry(*args, pipeline_run=execute, **kwargs)
    info = dict(target_id=target, run_id=report["run_id"], status=report["status"],
                selected=report["selected_candidate_id"], retries=report["provider_retries"], reused=reused)
    with (root/"progress.jsonl").open("a") as f:
        print(json.dumps(info), file=f)
    print(json.dumps(info), flush=True)
    return row

collector.collect_entry = track
sys.exit(collector.main(["manifest.json", "observations.jsonl", "--llm", "openrouter-coder-next",
                        "--config", "profile.json", "--state", "state"]))
