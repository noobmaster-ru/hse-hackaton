"""Run with PYTHONPATH set to the audited repository; all external work is simulated."""

from contextlib import redirect_stderr
from functools import partial
from io import StringIO
from itertools import product
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from v2 import collector, dataset_run, pipeline
from v2.provider import ProviderError


SWITCHES = ("input_validation", "output_validation", "submission")
STATEMENT = "One integer."
SAMPLE = "1\n"
HYPOTHESIS = "Fixed observation fixture."


class FixedReplies:
    def generate(self, statement, source, previous, rule, iteration):
        if source == "provider_error":
            raise ProviderError("simulated provider outage")
        if source == "no_candidate":
            return {"stdin": None, "hypothesis": None}
        return {"stdin": SAMPLE, "hypothesis": HYPOTHESIS}


class SandboxSpy:
    def __init__(self, calls):
        self.calls = calls

    def validate_input(self, code, stdin):
        return {"status": "accept"}

    def validate(self, code, stdin, stdout):
        return {"status": "accept"}

    def submit(self, source, stdin, limits, directory):
        assert stdin == SAMPLE.encode()
        role = "reference" if directory.name == "reference" else "submission"
        self.calls.append(role)
        if source == "reference_unavailable":
            raise dataset_run.SandboxUnavailable("simulated reference unavailability")
        (directory / "program.stdout").write_bytes(SAMPLE.encode())
        return {"status": "normal", "execution_count": 1, "artifacts": {"program.stdout": "program.stdout"}}


def prepared(kind, *args):
    spec = dict.fromkeys(("time_seconds", "time_clause", "memory_mib", "memory_clause"))
    return {"code": kind, "spec": spec}, {"status": "test double"}


def collect(scenarios, enabled=(True, True, True), *, invalid_manifest=False):
    calls, details = [], []
    def factory(config):
        return SandboxSpy(calls)

    def pipeline_run(statement, source, config, state):
        report = pipeline.run(statement, source, config, state, agent_factory=lambda *_: FixedReplies(),
                              sandbox_factory=factory)
        details.append(report["status"])
        return report

    adapter = partial(dataset_run.collect_entry, pipeline_run=pipeline_run, sandbox_factory=factory)
    with TemporaryDirectory() as temp:
        root = Path(temp)
        config = json.loads((Path(collector.__file__).resolve().parents[1] / "profile.json").read_bytes())
        config["tracing"]["enabled"] = False
        config["modules"].update(zip(SWITCHES, enabled))
        profile, manifest, output = (root / n for n in ("profile.json", "manifest.json", "rows.jsonl"))
        profile.write_text(json.dumps(config))
        (root / "statement").write_text(STATEMENT)
        entries = []
        for scenario in scenarios:
            if scenario != "missing_submission":
                (root / ("sub_" + scenario)).write_text(scenario)
            entry = {"statement": "statement", "submission": "sub_" + scenario}
            if scenario != "missing_reference":
                (root / ("ref_" + scenario)).write_text("reference_" + scenario)
                entry["reference"] = "ref_" + scenario
            entries.append(entry)
        manifest.write_text(json.dumps(entries if not invalid_manifest else {}))
        output.write_text("previous output\n")
        with patch.object(pipeline, "accepted_validator", prepared), patch.object(collector, "collect_entry", adapter):
            try:
                with redirect_stderr(StringIO()):
                    status = collector.main([str(manifest), str(output), "--config", str(profile),
                                             "--state", str(root / "state")])
            except SystemExit as error:
                status = error.code
        content = output.read_text()
        reports = [json.loads(p.read_bytes())["status"] for p in sorted(root.glob("state/runs/*/reference/report.json"))]
    rows = None if content == "previous output\n" else [json.loads(line) for line in content.splitlines()]
    return dict(entry_types=scenarios, exit_code=status, pipeline_statuses=details, calls=calls,
                reference_statuses=sorted(reports), rows=rows, previous_output_preserved=rows is None)


def probe():
    mixed = collect(["normal", "provider_error", "no_candidate", "missing_submission", "missing_reference", "unavailable"])
    failed = collect(["provider_error", "provider_error"])
    invalid = collect([], invalid_manifest=True)
    absent = collect(["no_candidate"])
    assert mixed["exit_code"] == failed["exit_code"] == 0 and invalid["exit_code"] == 2
    assert invalid["previous_output_preserved"] and not mixed["previous_output_preserved"]
    blank = {"statement": STATEMENT, **dict.fromkeys(("candidate_stdin", "hypothesis", "reference_stdout",
                                                     "submission_stdout"))}
    assert mixed["rows"][1:4] == [blank] * 3 and failed["rows"] == [blank] * 2
    assert absent["exit_code"] == 0 and absent["rows"] == [blank] and not absent["calls"]
    assert mixed["rows"][4] == mixed["rows"][5] and mixed["rows"][4]["reference_stdout"] is None
    assert "infrastructure_error" in mixed["reference_statuses"]
    switches = []
    for values in product((False, True), repeat=3):
        result = collect(["normal"], values)
        submitted = values[0] and values[2]
        assert result["calls"] == (["submission", "reference"] if submitted else ["reference"])
        assert result["exit_code"] == 0
        switches.append({**dict(zip(SWITCHES, values)), "calls": result["calls"],
                         "pipeline_status": result["pipeline_statuses"][0], "observation": result["rows"][0]})
    return {"mixed_batch": mixed, "all_provider_errors": failed, "invalid_manifest": invalid,
            "absent_candidate": absent,
            "switches_with_fixed_candidate_and_reference": switches}


if __name__ == "__main__":
    print(json.dumps(probe(), ensure_ascii=False, indent=2))
