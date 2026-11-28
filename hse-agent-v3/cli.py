#!/usr/bin/env python3
import argparse
import json
from pathlib import Path
import signal
import subprocess
import sys
import time
import uuid

# -I isolates the launcher from PYTHONPATH and the caller's working directory.
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from harness.runtime.artifacts import Artifacts
from harness.runtime.openrouter import OpenRouter, Reply
from agent_v3.pipeline import run
from harness.runtime.storage import StorageError
from agent_v3.task import Task, configuration
from harness.runtime.trace import Trace, utc, sanitize, environment_secrets


class Replay:
    """Explicit offline fixture. No network or credential access."""
    name = "offline-replay"

    def __init__(self, path):
        rows = json.loads(path.read_bytes())
        if not isinstance(rows, list) or not all(isinstance(row, str) for row in rows):
            raise ValueError("replay must be a JSON array of model answer strings")
        self.rows = iter(rows)

    def complete(self, request):
        from harness.runtime.openrouter import ProviderError
        try:
            text = next(self.rows)
        except StopIteration:
            raise ProviderError("offline replay exhausted", http_status=400) from None
        return Reply(text, {}, envelope={"offline_response": text})


def revision():
    if not (ROOT.parent / ".git").exists():
        return None
    try:
        return subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                                       stderr=subprocess.DEVNULL, text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def main(argv=None):
    parser = argparse.ArgumentParser(description="Search a pair of algorithmic programs for a technical discrepancy.")
    for key in ("problem", "statement", "submission", "reference", "runs-dir", "replay"):
        parser.add_argument("--" + key, type=Path)
    parser.add_argument("--config", type=Path, default=ROOT / "config.json")
    parser.add_argument("--problem-id")
    parser.add_argument("--submission-id")
    args = parser.parse_args(argv)
    try:
        config = configuration(args.config)
    except (OSError, ValueError) as exc:
        parser.exit(2, "configuration_error: " + sanitize(str(exc), environment_secrets()) + "\n")
    run_id = uuid.uuid4().hex
    runs_dir = (args.runs_dir or Path(config["tracking"]["runs_directory"])).resolve()
    config["tracking"]["runs_directory"] = str(runs_dir)
    root = runs_dir / run_id
    files = Artifacts(root)
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    trace = Trace(run_id, root, config)
    trace.event("run_started", {}, {})
    files.json("config.json", config)
    meta = {"run_id": run_id, "started_at": utc(time.time()), "pipeline_version": "v3",
            "revision": revision(), "model": config["model"]["model"], "provider": "offline-replay" if args.replay else "OpenRouter",
            "image": config["sandbox"]["image"], "status": "running",
            "enabled_generators": [k for k, v in config["generators"].items() if v["enabled"]]}
    files.json("metadata.json", meta)
    try:
        task = Task.load(args, config["sandbox"])
        for name, data in {"statement.md": task.statement,
                           **{r + "." + task.languages[r]: v for r, v in task.sources.items()}}.items():
            if any(s.encode() in data for s in environment_secrets()):
                raise ValueError("trusted credential found in task data")
            files.bytes(Path("input") / name, data)
        meta.update(problem_id=task.problem_id, submission_id=task.submission_id,
                    languages=task.languages, limits=task.limits)
        files.json("metadata.json", meta)
        trace.event("problem_prepared", {}, meta)
        for resource, limit in task.limits.items():
            if limit["warning"]:
                trace.event("limit_warning", {"resource": resource}, limit)
        provider = Replay(args.replay) if args.replay else OpenRouter(config["model"])
        result = run(task, config, files, trace, provider)
    except StorageError as exc:
        result = {"status": "error", "stop_reason": "tracking_error", "diagnostic": str(exc)}
    except KeyboardInterrupt:
        result = {"status": "cancelled", "stop_reason": "cancelled"}
    except (ValueError, OSError) as exc:
        result = {"status": "error", "stop_reason": "preparation_error", "diagnostic": str(exc)}
    result["run_id"] = run_id
    trace.event("run_finished", {}, result)
    for phase in ("generators/logic", "verification"):
        environment = Path(phase) / "build/environment.json"
        if (root / environment).is_file():
            meta.setdefault("environments", {})[phase] = {
                **json.loads((root / environment).read_bytes()), "build_artifacts": str(environment.parent)}
    meta.update(status=result["status"], stop_reason=result["stop_reason"], finished_at=utc(time.time()))
    files.json("metadata.json", meta)
    result["langfuse"] = {"status": "pending"}
    files.json("result.json", result)
    result["langfuse"] = trace.finish(result["status"])
    files.json("result.json", result)
    print(json.dumps({"run_id": run_id, "status": result["status"], "report": str(root / "result.json")}))
    return 130 if result["status"] == "cancelled" else 2 if result["status"] == "error" else 0


if __name__ == "__main__":
    def cancel(*_):
        raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM, cancel)
    try:
        sys.exit(main())
    except (StorageError, OSError) as exc:
        print("tracking_error: " + sanitize(str(exc), environment_secrets()), file=sys.stderr)
        sys.exit(2)
