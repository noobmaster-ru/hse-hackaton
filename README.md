# hackathon_v2

Propose one complete test input for a programming problem and one C++ submission. The run records what the submitted program actually did. A normal exit with structurally valid output gives `semantic_unknown`. The official judge determines whether the proposed input exposes a wrong answer.

The TrickyBugs50 baseline produced one confirmed wrong answer across 50 tasks. See the [baseline results and recommendations](reports/trickybugs50-20261124T212259Z-ykm09fx_/README.md) and the [pipeline verification checklist](openspec/changes/first-pipeline/tasks.md) for completed and pending checks.

The compiler diagnostics experiment compares GCC and Clang output for the reference and incorrect solutions on all 50 tasks. [Paired dataset, findings and reproduction commands](reports/trickybugs50-compiler-diagnostics/README.md)

The validator evaluation on `513069b` builds input and output validators for all 50 statements, tracks acceptance by attempt and checks each accepted validator on official samples and archived judge data. [Results and per-task evidence](reports/trickybugs50-validator-evaluation/README.md)

The repeat on `fa361e6` evaluates the input-only validator interface, reviewer failures, whitespace handling and output-format controls. [Team report](reports/trickybugs50-validator-evaluation-fa361e6/REPORT.md) · [Protocol and per-task evidence](reports/trickybugs50-validator-evaluation-fa361e6/README.md) · [Analysis of the six reported issues](reports/trickybugs50-followup-20261126/README.md)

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

The JSONL contains one row per entry, in order, with `statement`, `candidate_stdin`, `hypothesis`, `reference_stdout` and `submission_stdout`. The submission runs through the usual pipeline. The collector takes its recorded stdout and runs the reference in a separate sandbox on the exact final stdin. After an input repair, the row uses the replacement draft's original English hypothesis. Reference diagnostics stay in the run's `reference/` directory.

JSON strings preserve whitespace, including CRLF and missing final newlines. A stream containing invalid UTF-8 becomes `{"encoding":"base64","data":"..."}`. A captured empty stream is `""` and unavailable data is `null`. An entry without a final candidate retains its statement and has four nulls. A missing reference leaves the submission observation available. The writer replaces the output file after the complete manifest succeeds. The `--config` and `--state` options also work in collection mode.

See the [dataset collector specification](openspec/changes/collect-dataset/specs/dataset-collector/spec.md) for the observation contract and edge cases.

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

`profile.json` selects three isolated Qwen roles and application-owned dispatch. Each operation requests a strict JSON Schema. The local parser validates the response against the operation's contract and can recover a single complete JSON object surrounded by text. Ambiguous, incomplete or invalid responses produce `malformed_response`.

The builder extracts rules and constructs one validator at a time. A single unrestricted integer output has a built-in decimal-syntax implementation. The sandbox compiles each new Python validator without executing it before review. A standalone unmatched `}` on the final nonblank line is removed and the module is compiled again. Any remaining syntax error goes back to the builder within the existing repair budget. The evaluator independently labels fixtures against numbered statement lines. The orchestrator runs all retained fixtures, returns disagreements to the builder and caches only accepted validators. A second source for the same statement gets a fresh proposal and a fresh submission job. Passing the review and its finite fixture set does not prove a generated validator covers every legal input.

Input review and the live input check both call `validate_input(stdin)`. The input fixture schema and the input sandbox job carry only stdin. Output review and the live output check call `validate(stdin, stdout)` so the checker can use input fields to determine output shape. The cache key includes the validator interface, prompt/schema fingerprint and sandbox image ID. After deploying this interface, the first check builds fresh validators.

The evaluator can correct a retained fixture by repeating its exact streams with a new expectation. Two opposite labels for the same streams in one reply require the evaluator to resolve the conflict within the existing repair budget. A pending conflict blocks acceptance until the evaluator returns a single expectation for those exact streams.

| Setting | Development profile |
| --- | --- |
| Validator repair budget | 2 per validator |
| Rejected input repair budget | 1, before submission dispatch |
| Compiler | GNU C++17, -O2, 30 s, 768 MiB |
| Submission | 1 CPU, 5 s wall time and 256 MiB local ceilings. Smaller statement limits apply. |
| Validator | 3 s, 128 MiB per call |
| Process and output caps | 32 processes per container, 65,536 bytes per stream |
| Executable and file size cap | 16 MiB |
| Tracing | One private Langfuse trace per run and a local events.jsonl |

The sandbox reserves one submission job on disk before compilation. Compilation and execution use separate containers pinned to the same image ID. Only the compiled binary and the selected stdin enter the execution container. Docker control calls have a 60-second timeout independent of the statement's execution deadline. The report records limit sources and subprocess timing. Local wall time and cgroup memory include the overhead documented by the runner. A bounded stream records truncation when a cap trips. A disabled input check prevents execution. Disabling output checks leaves a normal execution semantically inconclusive. Cache and remote tracing can also be switched off.

| Status | Evidence |
| --- | --- |
| `semantic_unknown` | Normal exit with accepted structural output, or with output checking explicitly skipped |
| `structural_failure` | Actual stdout was rejected by the accepted output validator |
| `runtime_error` / `contest_limit` | Observed process failure / enforced statement limit on accepted stdin |
| `local_limit` | A local cap tripped |
| `no_candidate` / `input_rejected` | Generator abstention / final rejected draft, zero submission runs |
| `unexecuted` | Proposal available with the required input gate or submission stage disabled |
| `compile_error` | Compiler diagnostic or compiler resource limit, zero program executions |
| `validator_failure` | Validator crashed on a live check, its syntax check could not complete, or syntax or review repairs were exhausted |
| `provider_error` / `malformed_response` | Transport/provider failure / invalid model response |
| `infrastructure_error` / `interrupted` | Infrastructure failure / incomplete or uncertain observation |

## Verification

```sh
cd /root/hackathon_v2
V2_DOCKER_TESTS=1 python3 -m unittest discover -s tests -v
```

The repeatable suite uses model doubles, a second process for persistent cache reuse, and live Docker tests for subprocess and resource observations. The public live pair and provenance are in [acceptance/1423B](acceptance/1423B/). See [first-pipeline in OpenSpec](openspec/changes/first-pipeline/) for the external scoring boundary, artifact interfaces and future offline calibration design.
