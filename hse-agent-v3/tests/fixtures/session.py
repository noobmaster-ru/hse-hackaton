"""Offline native calls and a sandbox double for a synthetic constructive task."""
from contextlib import ExitStack
from itertools import count
import inspect
import json
from pathlib import Path

from harness.agent import run_agent
from harness.dataset import Program, TaskSet
from harness.engine import ExperimentEngine
from harness.generated import ExperimentTools
from harness.runtime.artifacts import Artifacts
from harness.runtime.config import ROOT, configuration
from harness.runtime.limits import limit
from harness.runtime.openrouter import Reply
from harness.runtime.sandbox import Execution
from harness.runtime.trace import Trace
from tests.test_harness_agent import QueueProvider, answer, call


STATEMENT = ("Read one lowercase ASCII word of 1 to 50 letters, followed by a newline. "
             "Print any letter occurring with maximum frequency.\nTime limit: 1 s\nMemory limit: 64 MiB\n")
REFERENCE = b"w = input()\nprint(max(sorted(set(w)), key=w.count))\n"
SUBMISSION = b"print(input()[0])\n"
CORRECT = b"w = input()\nprint(max(sorted(set(w), reverse=True), key=w.count))\n"


def validate_input(stdin):
    word = stdin.removesuffix("\n")
    return stdin.endswith("\n") and 1 <= len(word) <= 50 and all("a" <= c <= "z" for c in word)


def compare_outputs(stdin, reference_stdout, submission_stdout):
    word = stdin.rstrip("\n")
    modes = {c for c in word if word.count(c) == max(map(word.count, word))}
    if reference_stdout.strip() not in modes:
        return "inconclusive"
    return "match" if submission_stdout.strip() in modes else "wrong_answer"


def generate(seed, count):
    return ["a" + chr(98 + (seed + i) % 25) * 2 + "\n" for i in range(count)]


CHECKER = inspect.getsource(validate_input) + "\n" + inspect.getsource(compare_outputs)
GENERATOR = inspect.getsource(generate)


class FixtureBox:
    """Only recognizes this module's three trusted programs and two helper fixtures."""
    sequence = count()

    def __init__(self, *_):
        self.metadata = {"container_id": f"test-box-{next(self.sequence)}", "image_id": "sha256:" + "a" * 64}
        self.programs = {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def perform(self, phase, role, language, data):
        if phase == "build":
            if data in (REFERENCE, CORRECT, SUBMISSION):
                self.programs[role] = data
            elif repr(CHECKER).encode() in data:
                self.programs[role] = {"validate_input": validate_input, "compare_outputs": compare_outputs}
            elif repr(GENERATOR).encode() in data:
                self.programs[role] = {"generate": generate}
            else:
                raise AssertionError("unrecognized source in fixture")
            return Execution("success")
        program = self.programs[role]
        if isinstance(program, dict):
            entry, *args = json.loads(data)
            output = json.dumps(program[entry](*args)).encode()
        else:
            word = data.decode().strip()
            if program == SUBMISSION:
                value = word[0]
            else:
                value = max(sorted(set(word), reverse=program == CORRECT), key=word.count)
            output = f"{value}\n".encode()
        return Execution("success", output, metrics={"cpu_seconds": .01, "peak_memory_bytes": 1024})


def new_session(root, stack, pid="p", submission_ids=("p-bad", "p-good"), statement=STATEMENT, run_id="mock"):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    cfg = configuration(ROOT / "config.json")
    limits = {kind: limit(statement, kind) for kind in ("cpu", "memory")}
    task = TaskSet(pid, statement.encode(), Program(REFERENCE, "py"),
                   {sid: Program(source, "py") for sid, source in zip(submission_ids, (SUBMISSION, CORRECT))},
                   limits)
    files = Artifacts(root)
    task.save(files)
    engine = stack.enter_context(ExperimentEngine(task, cfg, files, Trace(run_id, root, {}), factory=FixtureBox))
    experiments = ExperimentTools(engine, cfg, engine.deadline, factory=FixtureBox)
    stack.enter_context(experiments.helpers)
    return engine, experiments


def scripted_provider(target=None):
    def verify(request):
        tool = request["messages"][-1]
        candidate = json.loads(tool["content"])["new_candidates"][0]["candidate_id"]
        return answer(call("verify-" + tool["tool_call_id"], "verify_candidate",
                           {"candidate_id": candidate, "python_code": CHECKER}))

    return QueueProvider(
        answer(call("malformed", "run_generator", {"python_code": "task_statement", "count": 1, "seed": 0})),
        answer(call("direct", "test_input", {"stdin": "ab\n"})),
        verify,
        answer(call("generated", "run_generator", {"python_code": GENERATOR, "count": 1, "seed": 0})),
        verify,
        Reply("Experiments complete.", {}, finish_reason="stop"),
    )


def scripted_session(root, pid="p", submission_ids=("p-bad", "p-good"), statement=STATEMENT, run_id="mock"):
    with ExitStack() as stack:
        engine, experiments = new_session(root, stack, pid, submission_ids, statement, run_id)
        provider = scripted_provider()
        stats = run_agent(experiments, provider=provider, max_calls=6,
                          model_config={"request_interval_seconds": 0, "max_wall_seconds": 10})
        return engine, experiments, provider, stats
