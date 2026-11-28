"""A scripted provider for checking the production CLI and the real Docker replay."""
from functools import partial
import json
from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness.agent import run_agent
from harness.batch import main
from harness.runtime.openrouter import Reply


STATEMENT = """Read n (1 to 4) and n integers from 0 to 20 on the next line.
Print either the minimum or the maximum of the supplied integers.
Time limit: 1 second
Memory limit: 64 MiB
"""
PROGRAM = "input()\nv=list(map(int,input().split()))\n"
CHECKER = '''def validate_input(stdin):
    rows = stdin.splitlines()
    if len(rows) != 2:
        return False
    try:
        n = int(rows[0])
        v = list(map(int,rows[1].split()))
    except ValueError:
        return False
    return 1 <= n <= 4 and len(v) == n and all(0 <= x <= 20 for x in v)

def compare_outputs(stdin, reference_stdout, submission_stdout):
    values = list(map(int,stdin.splitlines()[1].split()))
    answers = {min(values), max(values)}
    def one_number(output):
        try:
            parts = output.split()
            return int(parts[0]) if len(parts) == 1 else None
        except ValueError:
            return None
    if one_number(reference_stdout) not in answers:
        return 'inconclusive'
    return 'match' if one_number(submission_stdout) in answers else 'wrong_answer'
'''


def prepare_episode_example(directory, enabled):
    dataset = directory / "dataset"
    task = dataset / "extrema"
    task.mkdir(parents=True)
    (task / "statement.md").write_text(STATEMENT)
    for label, output in (("correct", "min(v)"), ("a", "max(v)"), ("b", "sum(v)//len(v)")):
        (task / f"extrema-{label}.py").write_text(PROGRAM + f"print({output})\n")
    cfg = directory / "config.json"
    cfg.write_text(json.dumps({"model": {"request_interval_seconds": 0},
        "restart": {"enabled": enabled, "hard_turns": 2, "soft_turns": 7, "min_episode_turns": 3,
                    "min_remaining_seconds": 1}}))
    return dataset, cfg


class EpisodeProvider:
    name = "scripted-episodes"

    def __init__(self):
        self.summaries = 0
        self.step = 0
        self.number = 0
        self.first = 0

    def complete(self, request):
        self.number += 1
        if not request.get("tools"):
            # A visible, evidence-linked interpretation, with no authority to set a verdict.
            report = {"hypotheses": [{
                "targets": ["shared"], "mechanism": "On equal entries the arithmetic mean equals either extreme.",
                "source_refs": ["reference:1"], "trigger_conditions": "A mixed list can distinguish those values.",
                "approach": f"Run equal entries in episode {self.summaries + 1}.",
                "tested_scope": "Only a constant list.", "observations": "All outputs matched in this small sample.",
                "evidence_refs": [f"call:{self.first}"], "status": "unproductive_within_budget",
                "lesson": "Try a mixed list instead of another constant list."}]}
            self.summaries += 1
            self.step = 0
            text = json.dumps(report)
            envelope = {"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": text}}]}
            return Reply(text, {}, finish_reason="stop", envelope=envelope)
        self.step += 1
        if self.step == 1:
            self.first = self.number
        state = json.loads(request["messages"][1]["content"])["state"]
        if state["pending_count"]:
            name, args = "verify_candidates", {"python_code": CHECKER}
        else:
            samples = ("1\n4\n", "2\n3 3\n", "3\n2 7 13\n")
            name, args = "test_input", {"stdin": samples[min(self.summaries, 2)]}
        call = {"id": f"local-{self.step}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
        envelope = {"choices": [{"finish_reason": "tool_calls", "message": {"role": "assistant", "content": None,
                                                                              "tool_calls": [call]}}]}
        return Reply(None, {}, finish_reason="tool_calls", has_tool_calls=True, tool_calls=[call], envelope=envelope)


if __name__ == "__main__":
    with patch("harness.batch.run_agent", partial(run_agent, provider=EpisodeProvider())):
        sys.exit(main())
