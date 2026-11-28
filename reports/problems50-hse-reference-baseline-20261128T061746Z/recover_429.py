"""Repeat only HSE gateway rejections, sequentially and with a request interval."""

from argparse import Namespace
from functools import partial
import json
import os
from pathlib import Path
import sys
import time

from v2.baseline.collector import collect
from v2.baseline.inference import infer
from v2.cli import load_profile
from v2.provider import HSE


class PacedHSE(HSE):
    next_request = 0

    def complete(self, request):
        time.sleep(max(0, self.next_request - time.monotonic()))
        self.next_request = time.monotonic() + 2
        return super().complete(request)


def rejected(directory, row_index):
    case = json.loads((directory / "cases" / f"{row_index:04d}" / "case.json").read_bytes())
    if case["inference_status"] != "provider_error":
        return False
    report = (directory / "cases" / f"{row_index:04d}" / case["inference_report"]).resolve()
    generation, = (event for line in report.with_name("events.jsonl").read_bytes().splitlines()
                   if (event := json.loads(line)).get("kind") == "generation")
    return generation["output"].get("error", "").startswith("HSE returned HTTP 429,")


def main(root):
    os.umask(0o077)
    original = root / "batch"
    saved = json.loads((original / "batch.json").read_bytes())
    if saved["status"] != "complete":
        raise ValueError("The initial batch must be complete")
    manifest = json.loads((root / "manifest.json").read_bytes())
    pending = [row for index, row in enumerate(manifest, 1) if rejected(original, index)]
    config = load_profile(Namespace(config=root / "profile.json", llm="hse-coder-next"))
    config["sandbox"]["image"] = saved["config"]["sandbox"]["image"]
    inference = partial(infer, transport=PacedHSE(config["model_settings"]))

    for attempt in range(1, 4):
        if not pending:
            return
        if attempt > 1:
            time.sleep(15 * (attempt - 1))
        stage = root / f"recovery-{attempt}"
        stage.mkdir(mode=0o700)
        retry_manifest = stage / "manifest.json"
        retry_manifest.write_text(json.dumps(pending, indent=2) + "\n")
        print(f"Recovery {attempt}: {len(pending)} HTTP 429 rejections", flush=True)
        collect(retry_manifest, stage / "observations.jsonl", config, stage / "state",
                inference=inference)
        pending = [row for index, row in enumerate(pending, 1) if rejected(stage, index)]
    if pending:
        print(f"{len(pending)} pairs remain rejected", flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
