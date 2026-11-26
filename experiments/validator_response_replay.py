"""Compare response retries on fixed synthetic reviewer failures, without a provider."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from experiments.validator_eval import ROOT, lines, load, trace_metrics
from v2.pipeline import check_config
from v2.provider import Reply, ResponseError
from v2.roles import Agents
from v2.trace import Trace


def exercise():
    cases = {
        "old_fields_and_fixture_labels": ('{"accepted":true,"findings":[],"fixtures":{}}', "stop"),
        "missing_field": ("{}", "stop"), "duplicate_key": ('{"findings":[],"findings":[]}', "stop"),
        "too_many": (json.dumps({"findings": ["concern"] * 87}), "stop"),
        "too_many_utf8_bytes": (json.dumps({"findings": ["я" * 2049]}, ensure_ascii=False), "stop"),
        "length_complete_json": ('{"findings":[]}', "length"),
        "length_incomplete_json": ('{"findings":[', "length"),
        "two_objects": ('{"findings":[]} {"findings":[]}', "stop"),
        "wrong_type": ('{"findings":true}', "stop"),
    }
    comparison = []
    for budget in (0, 2):
        config = check_config(load(ROOT / "profile.json"))
        config["repairs"]["validator_response"] = budget
        config["tracing"]["enabled"] = False
        for case, (bad, finish) in cases.items():
            replies = iter([Reply(bad, {}, finish_reason=finish), Reply('{"findings":[]}', {})])

            class Transport:
                def complete(self, request):
                    return next(replies)

            with TemporaryDirectory() as temp:
                trace = Trace("synthetic", Path(temp), config)
                agents = Agents(config, trace, Transport())
                try:
                    res = agents.review("input", "Read a token.", {"rules": []},
                                        "def validate_input(input): return None\n", 0)
                    assert res == {"findings": []}
                    outcome = "ok"
                except ResponseError:
                    outcome = "malformed_response"
                stats = trace_metrics(lines(trace.path))
            comparison.append({"case": case, "response_budget": budget, "status": outcome,
                               "physical_calls": agents.call_count, "recoveries": stats["retry_recoveries"]})
    return comparison


if __name__ == "__main__":
    print(json.dumps(exercise(), indent=2))
