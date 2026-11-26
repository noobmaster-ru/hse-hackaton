# hackathon_v2

Explore multiple legal inputs for one programming problem and C++ submission, then export the input chosen by Qwen. The run records what the submitted program actually did. A normal exit with structurally valid output gives `semantic_unknown`. The official judge determines whether the proposed input exposes a wrong answer.

The TrickyBugs50 baseline produced one confirmed wrong answer across 50 tasks. See the [baseline results and recommendations](reports/trickybugs50-20261124T212259Z-ykm09fx_/README.md) and the [pipeline verification checklist](openspec/changes/first-pipeline/tasks.md) for completed and pending checks.

## Run one pair on the work server

```sh
ssh root@work-server.example
cd /root/hackathon_v2
sh run.sh acceptance/1423B/statement.txt acceptance/1423B/submission.cpp
```

From Windows, use `wsl -- ssh root@work-server.example`. Replace the two arguments with the paths to your own UTF-8 files. The command prints one JSON object with the run ID, status, report, log, candidate path and trace URL or delivery error. A null candidate means there is no answer file. Each invocation starts a fresh run. The CLI returns 0 for completed dispositions (including a compile error) and 2 for an operational failure.

The default state directory is `.state` in the project. Use `--state DIRECTORY` or `--config PROFILE` to override the locations. Each `.state/runs/<run_id>/report.json` points to the exact input files, validator artifacts, draft files and applicable compiler and program streams. Paths within a report are relative to that report. A hard interruption during Docker dispatch leaves an intermediate report marked `interrupted` with an unknown execution count. Check the report and journal for the last completed phase.

## Collect a dataset

Run the collector from `/root/hackathon_v2` on the work server.

```sh
sh run.sh --collect manifest.json observations.jsonl
```

The manifest is a UTF-8 JSON array. Relative paths are resolved from the manifest directory. Supply a C++ reference compatible with the project's GNU C++17 sandbox.

```json
[
  {
    "statement": "cases/01/statement.txt",
    "submission": "cases/01/incorrect.cpp",
    "reference": "cases/01/reference.cpp"
  }
]
```

The JSONL contains one row per entry, in order, with `statement`, `candidate_stdin`, `hypothesis`, `reference_stdout` and `submission_stdout`. The submission runs through the usual pipeline. The collector takes its recorded stdout and runs the reference in a separate sandbox on the exact final stdin. The row uses the selected attempt's original English hypothesis and its own captured stdout and execution count. Reports predating candidate IDs retain their final-draft interpretation. Reference diagnostics stay in the run's `reference/` directory.

JSON strings preserve whitespace, including CRLF and missing final newlines. A stream containing invalid UTF-8 becomes `{"encoding":"base64","data":"..."}`. A captured empty stream is `""` and unavailable data is `null`. An entry without a final candidate retains its statement and has four nulls. A missing reference leaves the submission observation available. The writer replaces the output file after the complete manifest succeeds. The `--config` and `--state` options also work in collection mode.

See the [dataset collector specification](openspec/changes/collect-dataset/specs/dataset-collector/spec.md) for the observation contract and edge cases.

### Full TrickyBugs50 benchmark without the validator reviewer

Run this experiment from a checkout of the experiment branch on the Linux work server. The runner wraps the full agent from `main`. It replaces the validator review callback with public input/output samples from the statement. The original builder, Python syntax check, fixture sandbox, feedback on failed checks and repair budget still apply. In the standard mode the reviewer also proposes negative fixtures and code findings. This experiment uses the published positive examples only. Sample acceptance documents the checks exercised on a validator.

```sh
export OPENROUTER_API_KEY
OPENROUTER_API_KEY=$(cat /etc/codehacker/openrouter.key)
. ./deploy/load-tracing-env.sh
image_id=$(docker image inspect --format '{{.Id}}' hackathon-v2-sandbox:1)
series=/root/hackathon_experiments/trickybugs50-main-no-review-$(date -u +%Y%m%dT%H%M%SZ)
python3 -m experiments.full_eval --dataset /root/hackathon_v2/datasets/trickybugs50 \
  --output "$series/run" --image "$image_id" --workers 4
```

The run on 26 November exported six inputs, all with matching answer tokens, and traced zero LLM reviewer calls. [Report and per-task evidence](reports/trickybugs50-main-no-review-20261126T171936Z/REPORT.md)

Use a new output directory to start with an empty validator cache. The normal generation strategies and selection judge run under the checked-in profile. The collector sends the selected bytes to a separate sandbox for the reference program. Use `observations.jsonl` for the ordered five-field export, `pairs/<task>/result.json` to find the corresponding run, and `state/runs/<run_id>/events.jsonl` to audit model calls.

## Runtime setup

The deployment uses Python 3.11+, Docker Engine on Linux with cgroup v2, and the Docker Compose plugin. On the designated server:

```sh
cd /root/hackathon_v2
docker build -t hackathon-v2-sandbox:1 sandbox
python3 deploy/init-tracing.py
docker compose --env-file /etc/hackathon-v2/langfuse.env -f deploy/compose.yaml up -d
```

The launch script reads the OpenRouter credential from `/etc/codehacker/openrouter.key`. The work server's SSH forward through `relay.example:22` must be listening on `127.0.0.1:18443` and forwarding to `openrouter.ai:443`. The client connects to the local socket with HTTP Host, TLS SNI and CA verification for `openrouter.ai`. Docker receives an allowlisted environment. Langfuse credentials are generated in `/etc/hackathon-v2` and the trusted process loads the client credentials at startup.

Langfuse listens on the server's loopback interface. To open a report's trace link from your computer, keep this SSH forward running and sign in as `owner@hackathon-v2.local` with the generated `UI_PASSWORD` in the protected server configuration.

```sh
ssh -N -L 3137:127.0.0.1:3137 root@work-server.example
```

## Profile and decisions

`profile.json` configures the validator builder, evaluator, four generation strategies and the selection judge and application-owned dispatch. Each operation requests a strict JSON Schema. The local parser validates the response against the operation's contract and can recover a single complete JSON object surrounded by text. Ambiguous, incomplete or invalid responses produce `malformed_response`.

The builder extracts rules and constructs one validator at a time. A single unrestricted integer output has a built-in decimal-syntax implementation. The sandbox compiles each new Python validator without executing it before review. A standalone unmatched `}` on the final nonblank line is removed and the module is compiled again. Any remaining syntax error goes back to the builder within the existing repair budget. The evaluator independently labels fixtures against numbered statement lines. The orchestrator runs all retained fixtures, returns disagreements to the builder and caches only accepted validators. A second source for the same statement starts a fresh search. Passing the review and its finite fixture set does not prove a generated validator covers every legal input.

Input review and the live input check both call `validate_input(stdin)`. The input fixture schema and the input sandbox job carry only stdin. Output review and the live output check call `validate(stdin, stdout)` so the checker can use input fields to determine output shape. The cache key includes the validator interface, prompt/schema fingerprint and sandbox image ID. The new prompt/schema fingerprint and sandbox image cause a one-time rebuild of older cache entries. Changing only strategy flags reuses the accepted validators.

The evaluator can correct a retained fixture by repeating its exact streams with a new expectation. Two opposite labels for the same streams in one reply require the evaluator to resolve the conflict within the existing repair budget. A pending conflict blocks acceptance until the evaluator returns a single expectation for those exact streams.

| Setting | Development profile |
| --- | --- |
| Validator repair budget | 2 per validator |
| Rejected input repair budget | 1 per rejected original, using spare round quota |
| Compiler | GNU C++17, -O2, 30 s, 768 MiB |
| Submission | 1 CPU, 5 s wall time and 256 MiB local ceilings. Smaller statement limits apply. |
| Validator | 3 s, 128 MiB per call |
| Process and output caps | 32 processes per container, 65,536 bytes per stream. Stress generator stdout has a separate 1 MiB cap. |
| Executable and file size cap | 16 MiB |
| Tracing | One private Langfuse trace per run and a local events.jsonl |

The sandbox reserves one job per accepted input in its own attempt directory before compilation. Compilation and execution use separate containers pinned to the same image ID. Only the compiled binary and the exact accepted stdin enter its execution container. Docker control calls have a 60-second timeout independent of the statement's execution deadline. The report records limit sources and subprocess timing. Local wall time and cgroup memory include the overhead documented by the runner. A bounded stream records truncation when a cap trips. A disabled input check prevents execution. Disabling output checks leaves a normal execution semantically inconclusive. Cache and remote tracing can also be switched off.

| Status | Evidence |
| --- | --- |
| `semantic_unknown` | Normal exit with accepted structural output, or with output checking explicitly skipped |
| `structural_failure` | Actual stdout was rejected by the accepted output validator |
| `runtime_error` / `contest_limit` | Observed process failure / enforced statement limit on accepted stdin |
| `local_limit` | A local cap tripped |
| `no_candidate` / `input_rejected` | Empty pool with no proposed bytes / only rejected inputs |
| `unexecuted` | Proposal available with the required input gate or submission stage disabled |
| `compile_error` | Compiler diagnostic or compiler resource limit, zero program executions |
| `validator_failure` | Validator crashed on a live check, its syntax check could not complete, or syntax or review repairs were exhausted |
| `provider_error` / `malformed_response` | Transport/provider failure / invalid model response |
| `infrastructure_error` / `interrupted` | Infrastructure failure / incomplete or uncertain observation |

## Generation profile

The shipped profile contains this section.

```json
"generation": {
  "strategies": {"logic": true, "boundary": true, "compiler_guided": true, "stress": true},
  "max_rounds": 3,
  "max_unique_inputs": 12
}
```

Logic proposes one small input and a hypothesis. Boundary proposes up to three complete inputs with separate hypotheses. Compiler-guided runs the `gcc_warnings` and `gcc_analyzer` builds once, then proposes small inputs only for `-Wduplicated-cond` or `-Wbool-compare` diagnostics in the submission. Raw GCC output stays in `diagnostics/`. Stress returns a deterministic Python data generator and an `answer` or `time_complexity` target. Its isolated materialization phase enforces `sandbox.generated_input_bytes` (default 1048576) on stdout. Logic, Boundary and Compiler-guided accept up to 65536 UTF-8 bytes per proposed stdin.

Each round shares a snapshot of completed earlier attempts. Its quota is the remaining unique-input budget divided by remaining rounds, rounded up. Each available strategy gets one reserved slot. Extra Boundary variants and repairs use spare capacity. When capacity is scarce the starting strategy rotates. An abstention, failed generator or duplicate consumes no unique slot. Rejected inputs and distinct repairs do consume slots. Exact byte equality includes line endings and trailing whitespace. Search continues after successful jobs and observed failures until a budget ends. A profile without `generation` enables Logic and Boundary with the same budgets. A two-switch strategy map keeps those two switches and disables the other strategies.

To disable just Stress, copy `profile.json`, change `generation.strategies.stress` to `false` and pass the copy with `--config`. The following command creates eight complete profiles from the shipped one, covering each strategy alone and each strategy individually disabled.

```sh
python3 - <<'PY'
import json
from pathlib import Path

base = json.loads(Path('profile.json').read_bytes())
for name in base['generation']['strategies']:
    for mode in ('only', 'without'):
        profile = {**base, 'generation': {**base['generation'], 'strategies': {
            key: (key == name if mode == 'only' else key != name)
            for key in base['generation']['strategies']}}}
        Path(f'profile-{mode}-{name}.json').write_text(json.dumps(profile, indent=2) + '\n')
PY
sh run.sh --config profile-without-stress.json --state .state acceptance/1423B/statement.txt acceptance/1423B/submission.cpp
```

| Strategy | Individual profile | Profile with the other three enabled |
| --- | --- | --- |
| Logic | `profile-only-logic.json` | `profile-without-logic.json` |
| Boundary | `profile-only-boundary.json` | `profile-without-boundary.json` |
| Compiler-guided | `profile-only-compiler_guided.json` | `profile-without-compiler_guided.json` |
| Stress | `profile-only-stress.json` | `profile-without-stress.json` |

With all switches false the run records `no_candidate` and `all_strategies_disabled` before preparing validators. A nonempty eligible pool goes through one judge call, including a singleton. Each judge card contains the hypothesis and observations from its own attempt. A generated input over 4096 bytes is represented by its exact generator, byte count, SHA-256 and two base64-encoded 512-byte excerpts. The full bytes remain available to the validators, C++ and collector.

### Find the chosen attempt

On the work server, substitute the ID printed by the CLI.

```sh
RUN_ID=your_run_id
cd "/root/hackathon_v2/.state/runs/$RUN_ID"
python3 - <<'PY'
import json
from pathlib import Path

r = json.loads(Path('report.json').read_bytes())
print(r['status'], r['selected_candidate_id'], r['submission_jobs'], r['execution_count'])
for d in r['drafts']:
    if d['candidate_id'] == r['selected_candidate_id']:
        print(d['result_path'], d['call_id'], d['hypothesis'], d['sha256'])
        assert Path('candidate.stdin').read_bytes() == Path(d['path']).read_bytes()
PY
```

`attempts/<candidate_id>/result.json` contains the originating call, round, strategy, input decision, execution evidence and output check. The root-level program and compiler streams belong to the selected attempt. `completed_executions` counts known executions if a later dispatch was interrupted and the total is null. The report records `diagnostic_builds`, `python_jobs`, `submission_jobs` and `judge_calls` separately. See the [trace walkthrough](deploy/README.md#follow-a-selected-attempt).

## Verification

```sh
cd /root/hackathon_v2
V2_DOCKER_TESTS=1 python3 -m unittest discover -s tests -v
```

The repeatable suite uses model doubles, a second process for persistent cache reuse, and live Docker tests for subprocess and resource observations. The public live pair and provenance are in [acceptance/1423B](acceptance/1423B/). See [first-pipeline in OpenSpec](openspec/changes/first-pipeline/) for the external scoring boundary, artifact interfaces and future offline calibration design.
