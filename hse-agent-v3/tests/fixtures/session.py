"""Deterministic native calls and a sandbox double for one synthetic word-counting task."""
from contextlib import ExitStack
from itertools import count
import inspect
import json
from pathlib import Path

from harness.agent import run_agent
from harness.dataset import Program, TaskSet
from harness.engine import ExperimentEngine
from harness.generated import ExperimentTools, GeneratedContract
from harness.runtime.artifacts import Artifacts
from harness.runtime.config import ROOT, configuration
from harness.runtime.limits import limit
from harness.runtime.sandbox import Execution
from harness.runtime.trace import Trace
from tests.test_harness_agent import QueueProvider, answer, call


STATEMENT = ("Read one nonempty word of lowercase ASCII letters, at most 50 letters. "
             "Print the number of distinct letters as a decimal integer.\n"
             "Time limit: 1 s\nMemory limit: 64 MiB\n")
REFERENCE = b"print(len(set(input().strip())))\n"
SUBMISSION = b"print(len(input().strip()))\n"
CORRECT = b"print(len(frozenset(input().strip())))\n"


def contract(mode, stdin, ref, out):
    words = stdin.split()
    if mode == "valid":
        return (len(words) == 1 and 1 <= len(words[0]) <= 50
                and all("a" <= ch <= "z" for ch in words[0]))
    expected = len(set(words[0]))
    ref_tokens = ref.split()
    if len(ref_tokens) != 1 or not ref_tokens[0].isascii() or not ref_tokens[0].isdigit() or int(ref_tokens[0]) != expected:
        return {"status": "inconclusive", "detail": "incorrect reference count"}
    tokens = out.split()
    correct = len(tokens) == 1 and tokens[0].isascii() and tokens[0].isdigit() and int(tokens[0]) == expected
    return {"status": "match" if correct else "wrong_answer", "detail": "number of distinct letters"}


def generate(seed, count, scale):
    return [chr(97 + ((seed + i) % 26)) * scale + "\n" for i in range(count)]


CONTRACT_SOURCE = inspect.getsource(contract)
GENERATOR_SOURCE = inspect.getsource(generate)
CONTROLS = [{"stdin": "x\n", "valid": "1\n", "invalid": "2\n"},
            {"stdin": "ab\n", "valid": "02\n", "invalid": "0\n"}]


class FixtureBox:
    """Only recognizes this module's four trusted programs and helper fixtures."""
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
            elif repr(CONTRACT_SOURCE).encode() in data:
                self.programs[role] = contract
            elif repr(GENERATOR_SOURCE).encode() in data:
                self.programs[role] = generate
            else:
                raise AssertionError("unknown source supplied to the synthetic sandbox double")
            return Execution("success")
        program = self.programs[role]
        if callable(program):
            output = json.dumps(program(*json.loads(data))).encode()
        else:
            word = data.decode().strip()
            value = len(word) if program == SUBMISSION else len(set(word))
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
    dynamic = GeneratedContract()
    engine = stack.enter_context(ExperimentEngine(task, cfg, files, Trace(run_id, root, {}),
                                                  factory=FixtureBox, contract=dynamic))
    experiments = ExperimentTools(engine, cfg, dynamic, engine.deadline, factory=FixtureBox)
    stack.enter_context(experiments.helpers)
    return engine, experiments


def scripted_provider(target):
    return QueueProvider(
        answer(call("propose", "register_contract", {"source": CONTRACT_SOURCE, "controls": CONTROLS})),
        answer(call("qualify", "check_contract", {})),
        answer(call("shared", "generate_family", {"source": GENERATOR_SOURCE, "seed": 0, "count": 2})),
        answer(call("read", "read_submission", {"target": target})),
        answer(call("hypothesis", "run_family", {"family": "explicit", "inputs": ["book\n"], "target": target})),
        answer(call("reduce", "shrink_case", {"id": "case-0003", "target": target, "inputs": ["aa\n"]})),
    )


def scripted_session(root, pid="p", submission_ids=("p-bad", "p-good"), statement=STATEMENT, run_id="mock"):
    with ExitStack() as stack:
        engine, experiments = new_session(root, stack, pid, submission_ids, statement, run_id)
        target, _ = submission_ids
        provider = scripted_provider(target)
        stats = run_agent(experiments, provider=provider, max_calls=6,
                          model_config={"request_interval_seconds": 0, "max_wall_seconds": 10})
        return engine, experiments, provider, stats
