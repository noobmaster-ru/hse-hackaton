# hackathon_v2

Explore multiple legal inputs for one programming problem and C++ submission, then export the input chosen by Qwen. The run records what the submitted program actually did. A normal exit with structurally valid output gives `semantic_unknown`. The official judge determines whether the proposed input exposes a wrong answer.

The TrickyBugs50 baseline produced one confirmed wrong answer across 50 tasks. See the [baseline results and recommendations](reports/trickybugs50-20261124T212259Z-ykm09fx_/README.md) and the [pipeline verification checklist](openspec/changes/first-pipeline/tasks.md) for completed and pending checks.

The validator-only TrickyBugs50 experiment builds each input and output validator independently, records every model response attempt, and scores the accepted modules on held-out archive data and format controls. [Results](reports/validator-stability-20261126T151233Z/REPORT.md) · [Reproduction commands](reports/validator-stability-20261126T151233Z/REPRODUCE.md)

The paired experiment on `fix/validator-builder-stability@3fe5c24` found 9 confirmed wrong answers in 50 tasks with the full no-review agent and 2 in 50 with the one-call baseline. Both methods returned 50 candidates. [Paired report, adjudications and reproduction commands](reports/trickybugs50-paired-20261126T182347Z-3fe5c24/REPORT.md)

## Offline knowledge base

The [knowledge snapshot](knowledge/README.md) contains 6,510 historical cases from TrickyBugs, Codehacks and Open-R1, with 60 bug patterns and 61 test-construction recipes. Verify the local data with `python3 -B knowledge/tools/validate.py`. The [build report](knowledge/reports/BUILD_REPORT.md) documents held-out problems, source coverage and four independently checked local reproductions.

## Run one pair on the work server

```sh
ssh root@work-server.example
cd /root/hackathon_v2
sh run.sh acceptance/1423B/statement.txt acceptance/1423B/submission.cpp
```

From Windows, use `wsl -- ssh root@work-server.example`. Replace the two arguments with the paths to your own UTF-8 files. The command prints one JSON object with the run ID, status, report, log, candidate path and trace URL or delivery error. A null candidate means there is no answer file. Each invocation starts a fresh run. The CLI returns 0 for completed dispositions (including a compile error) and 2 for an operational failure.

The default state directory is `.state` in the project. Use `--state DIRECTORY` or `--config PROFILE` to override the locations. Each `.state/runs/<run_id>/report.json` points to the exact input files, validator artifacts, draft files and applicable compiler and program streams. Paths within a report are relative to that report. A hard interruption during Docker dispatch leaves an intermediate report marked `interrupted` with an unknown execution count. Check the report and journal for the last completed phase.

### Select the LLM

Both launchers accept `--llm` for a single pair and for `--collect`. An explicit choice overrides only `provider` and `model`. Without that option, an explicit `--config` supplies both values, including the original Qwen 3.6 profile. With neither option the shipped `profile.json` selects `openrouter-coder-next`. The selected pair applies to every role in the run. Provider errors follow the existing error handling without switching models.

| Profile | Provider | Model | Connection |
| --- | --- | --- | --- |
| `openrouter-coder-next` (default) | `openrouter` | `qwen/qwen3-coder-next` | OpenRouter SSH tunnel |
| `openrouter-qwen36` | `openrouter` | `qwen/qwen3.6-27b` | Same tunnel and key |
| `hse-coder-next` | `hse` | `Qwen/Qwen3-Coder-Next` | Direct HTTPS |

```sh
set -- acceptance/1423B/statement.txt acceptance/1423B/submission.cpp
sh run.sh "$@"
sh run.sh --llm openrouter-coder-next "$@"
sh run.sh --llm openrouter-qwen36 "$@"
sh run.sh --llm hse-coder-next "$@"

sh run_baseline.sh --llm openrouter-qwen36 "$@"
sh run.sh --collect manifest.json observations.jsonl --llm openrouter-coder-next
sh run_baseline.sh --collect manifest.json batch/observations.jsonl --llm openrouter-qwen36
```

The report's `configuration` and the trace record the effective provider and model. Validator cache keys include both values. An existing OpenRouter Qwen 3.6 entry can still be reused with the same validator settings and sandbox image.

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

The JSONL contains one row per entry, in order, with `statement`, `candidate_input`, `hypothesis`, `reference_output` and `submission_output`. The submission runs through the usual pipeline. The collector takes its recorded output and runs the reference in a separate sandbox on the exact final input. The row uses the selected attempt's original English hypothesis and its own captured output and execution count. Reports predating candidate IDs retain their final-draft interpretation. Reference diagnostics stay in the run's `reference/` directory.

JSON strings preserve whitespace, including CRLF and missing final newlines. A stream containing invalid UTF-8 becomes `{"encoding":"base64","data":"..."}`. A captured empty stream is `""` and unavailable data is `null`. An entry without a final candidate retains its statement and has four nulls. A missing reference leaves the submission observation available. The writer replaces the output file after the complete manifest succeeds. The `--config`, `--llm` and `--state` options also work in collection mode.

See the [dataset collector specification](openspec/changes/collect-dataset/specs/dataset-collector/spec.md) for the observation contract and edge cases.

### Full TrickyBugs50 experiment with validator review disabled

From the experiment checkout on the work server, load the trusted process credentials and choose a new output directory. Build the sandbox image from that checkout before starting.

```sh
export OPENROUTER_API_KEY
OPENROUTER_API_KEY=$(cat /etc/codehacker/openrouter.key)
. ./deploy/load-tracing-env.sh
image=hackathon-v2-sandbox:2
docker build -t "$image" sandbox
series=/root/hackathon_experiments/trickybugs50-full-$(date -u +%Y%m%dT%H%M%SZ)
python3 -m experiments.full_eval --dataset /root/hackathon_v2/datasets/trickybugs50 \
  --output "$series" --image "$image" --workers 4
```

The experiment verifies the hashes of all 50 statements and both C++ sources per task. A fresh cache holds validators built with the public examples from each statement, syntax checks and deterministic checks. All four generation strategies and the selection judge follow the regular pipeline. The collector runs the reference on the selected input. Each completed task writes its observation and run ID under `pairs/<task>/`. The final `observations.jsonl` follows manifest order. `metadata.json` records source, dataset and image identities, and `completion.json` records per-task timings and the output digest.

### Knowledge-guided generation

Set `generation.strategies.knowledge_guided` to `true` in a copy of the profile and supply `knowledge.path` for a schema-v1 snapshot. The default is off. Relative paths start at the repository root. Research snapshots require `knowledge.usage_mode=research`. Contest mode checks source and snapshot approval. For a single pair, pass the resulting profile to the ordinary entry point. [Runtime commands](#run-one-pair-on-the-work-server)

The profiler reads the statement and the submitted program once when Knowledge first receives a slot. A malformed or empty profile falls back to a bounded lexical query. The retriever ranks eligible mathematical error patterns using query-tag coverage and Okapi BM25. The default weights are 0.35 for implementation algorithm, 0.15 for problem tags, 0.15 for data structure and 0.35 for text. Unspecified query groups drop out of the weighted mean. NFKC, case folding, identifier splitting and taxonomy aliases apply to search text. BM25 uses a separate document collection for each layer, with `k1=1.5` and `b=0.75`.

The generator receives up to three fresh patterns from the top 15, with at most one linked case and one recipe per pattern. The complete serialized knowledge block fits in 10,000 UTF-8 bytes. Records carry evidence status, prerequisites and limitations. Each response supplies up to three concrete input strings within its round quota. The shared budget is still three rounds and 12 unique inputs. Repairs retain the original pattern and recipe. Each run records the search profile, ranking, bundle membership, timing and the origin of candidates in its private report. The updated role/contract fingerprint causes one cold build of earlier cached validators.

For dataset experiments the named arms use the same profile, validator review setting, candidate budget and sandbox. Use a fresh output directory for each arm. The single-call baseline has its own command below.

| `--arm` | Generators | Retrieval |
| --- | --- | --- |
| `full` | Logic, Boundary, Compiler-guided, Stress | Off |
| `full-knowledge` | All five | Hybrid |
| `knowledge-hybrid` | Knowledge only | Hybrid |
| `knowledge-tags` | Knowledge only | Tag coverage |
| `knowledge-bm25` | Knowledge only | BM25 |

```sh
python3 -m experiments.knowledge.retrieval_eval --kb "$KB" --output retrieval_eval.json
python3 -m experiments.full_eval --dataset "$DATASET" --expected-pairs 250 \
  --arm full-knowledge --knowledge-path "$KB" --split-mode strict \
  --image "$IMAGE" --workers 4 --output "$SERIES/full"
python3 -m v2.baseline.collector "$DATASET/manifest.json" "$SERIES/baseline/observations.jsonl" \
  --image "$IMAGE" --workers 4
```

Strict knowledge retrieval checks pre-extraction exclusion of the target. Known target IDs, aliases and hashes filter both historical cases and the patterns or recipes derived from them. The current snapshot documents pre-extraction exclusions for TrickyBugs50. Use `--split-mode exploratory` to measure this snapshot on TrickyBugs250 and report matched strata separately. The full-250 rate cannot establish performance on unseen tasks. Reference execution takes place offline after selection. [Snapshot and retrieval diagnostics](reports/knowledge-generator-v1/REPORT.md)

### Single-LLM baseline

One fresh Logic Generator call receives the problem statement and submitted C++. It returns one candidate and a short hypothesis, or abstains. A provider error or malformed answer ends the pair immediately. The generator uses the same model, settings, generator instructions and response schema as the full pipeline. The one-shot request contains no round quota or previous observations. Each pair starts a fresh history. Model traces and exact candidate bytes are available under the separate state directory.

Run from the experiment checkout on the Linux work server. The launcher loads the same protected provider and tracing credentials as the full run.

```sh
sh run_baseline.sh acceptance/1423B/statement.txt acceptance/1423B/submission.cpp
batch=/root/hackathon_experiments/single-llm-$(date -u +%Y%m%dT%H%M%SZ)
image_id=$(docker image inspect --format '{{.Id}}' hackathon-v2-sandbox:2)
sh run_baseline.sh --collect /root/hackathon_v2/datasets/trickybugs50/manifest.json \
  "$batch/run/observations.jsonl" --config profile.json --image "$image_id" \
  --state "$batch/run/state" --workers 4
python3 -m v2.baseline.metrics "$batch/run"
```

The batch commits each inference report and `candidate.input` before starting the two independent sandbox jobs. Both programs receive the same bytes with the smaller of each labeled statement limit and its configured ceiling. The evaluator reads standard English and Russian time and memory headers without another model call. The five-field JSONL follows manifest order. The run directory contains `batch.json` with the effective profile and source hashes, `cases/NNNN/` with outcome reports and streams, and `summary.json` with counts, tokens, timings and comparisons. Private generation events live under `state/runs/<id>/events.jsonl`. Single-pair runs default to `.state-baseline/`. Use a fresh output directory for each batch.

Token differences across two complete, successful executions are screening evidence. For a reviewed score, supply an array of adjudications containing `index`, `run_id`, `input_sha256`, `verdict` and `evidence` via `python3 -m v2.baseline.metrics "$batch/run" --adjudications reviews.json`. A confirmed case requires evidence that the input is legal and the submitted result violates the statement. The paired TrickyBugs50 run found 3 confirmed wrong answers in 50 pairs with one call per pair, and 1 in 50 with the full no-review pipeline. [Results and per-case evidence](reports/trickybugs50-single-llm-20261126T1651Z-GswP73/REPORT.md) The denominator includes every manifest entry. An interrupted comparison or a local time or memory limit alone cannot establish a contest failure.

## Runtime setup

The deployment uses Python 3.11+, Docker Engine on Linux with cgroup v2, and the Docker Compose plugin. On the designated server:

```sh
cd /root/hackathon_v2
docker build -t hackathon-v2-sandbox:2 sandbox
python3 deploy/init-tracing.py
docker compose --env-file /etc/hackathon-v2/langfuse.env -f deploy/compose.yaml up -d
```

For either OpenRouter profile, the launcher reads the credential from `/etc/codehacker/openrouter.key`. The work server's SSH forward through `relay.example:22` must be listening on `127.0.0.1:18443` and forwarding to `openrouter.ai:443`. The client connects to the local socket with HTTP Host, TLS SNI and CA verification for `openrouter.ai`. Both models use `POST /api/v1/chat/completions`. When the HSE profile is selected, the launcher requires the owner-only file `/etc/codehacker/hse-team.key` (mode 0600) before starting a run or batch. The adapter sends the team bearer token directly to `https://hack-contest.hse-hack-club.ru/v1/chat/completions` with normal TLS verification, bypassing the tunnel and system proxies. Each profile requests the existing strict schema and validates the reply locally. Docker receives an allowlisted environment. Langfuse credentials are generated in `/etc/hackathon-v2` and the trusted process loads the client credentials at startup.

Langfuse listens on the server's loopback interface. To open a report's trace link from your computer, keep this SSH forward running and sign in as `owner@hackathon-v2.local` with the generated `UI_PASSWORD` in the protected server configuration.

```sh
ssh -N -L 3137:127.0.0.1:3137 root@work-server.example
```

## Profile and decisions

`profile.json` configures the validator builder, evaluator, four generation strategies and the selection judge and application-owned dispatch. Each operation requests a strict JSON Schema. The local parser validates the response against the operation's contract and can recover a single complete JSON object surrounded by text. Ambiguous, incomplete or invalid responses produce `malformed_response`.

### Building and accepting a validator

The builder extracts a structural specification from the statement and constructs a Python module. For a single unrestricted integer output it can use the built-in decimal grammar. Each version follows the same sequence.

1. Compile the module in the validator sandbox. A standalone unmatched `}` on the final nonblank line can be removed and rechecked immediately. Other syntax errors go to the builder with the compiler diagnostic.
2. Run independent checks. Input checks call `validate_input(input)` on the original bytes. Output checks call `validate(input, output)`. Use published sample pairs supplied by a trusted caller, or complete numbered and fenced sample pairs in the statement. Record missing samples as `not_available`. The scalar output grammar has fixed positive and negative controls, including negative integers. With no samples a custom validator receives an interface probe. A failed check goes to the builder before review.
3. Ask the reviewer for exactly `{"findings":[]}` or an array of up to eight concrete defects under the same key (4,096 UTF-8 bytes per finding). A finding sends the current module back to the builder. A malformed or length-limited reply repeats only the corresponding extract, build or review operation with concise diagnostic feedback. Only successful exchanges enter role history.
4. Publish the artifact when all available checks pass and findings are empty. It includes the specification, executable code, zero-based iteration, check provenance and results. Archived judge data and the separately labeled controls are reserved for offline evaluation. Finite checks measure coverage on the cases actually exercised.

For the validator-only experiment, `python3 -m experiments.validator_eval --no-review` skips the LLM reviewer. The builder extracts the specification, produces or repairs code, and the artifact is accepted after all available deterministic checks pass. The single-integer recipe is available in both modes. The runner records the mode, uses a separate cache identity, and verifies zero reviewer calls in each role's trace. [No-review experiment results](reports/validator-no-review-20261126T161402Z/REPORT.md)

On a recognized, explicitly integer-only token layout, an independent byte-level guard checks decimal tokens against `[+-]?[0-9]+`. Its six separators are ASCII space, tab, LF, CR, VT and FF. Original bytes reach the generated validator, which checks shape, ranges and any required line layout. Other formats retain their own byte parsing, including legal Unicode string fields.

The cache key includes the statement, role, interface, source of official samples and their hashes, implementation and prompt fingerprints, check policy, effective validator budgets and sandbox image ID. A different submission or strategy map can reuse an accepted artifact. Each physical model attempt has a separate trace with the response attempt, code revision, usage and failure reason.

The worst case for a freshly built validator is `(1 + 2 × (1 + validator)) × (1 + validator_response)` physical model calls (one extraction, at most one build and one review per version, each with its own retries). The shipped budgets give 27. A cache hit makes zero calls. Legacy profiles keep their explicit code repair budget. An omitted response budget defaults to two. An omitted review block inherits the model's token limit for the initial request and uses at least 16,384 for a length-limited retry.

| Setting | Development profile |
| --- | --- |
| Validator code repairs | 3 per validator after its initial version |
| Validator response retries | 2 per extract, build or review operation (0 disables) |
| Reviewer completion tokens | 8,192 initially, 16,384 on retry after truncation |
| Rejected input repair budget | 1 per rejected original, using spare round quota |
| Compiler | GNU C++17, -O2, 30 s, 768 MiB |
| Submission and reference | 1 CPU, 5 s wall time and 2048 MiB local ceilings. Smaller statement limits apply. |
| Validator | 3 s, 128 MiB per call |
| Process and output caps | 32 processes per container, 65,536 bytes per stream. Stress generator output has a separate 1 MiB cap. |
| Executable and file size cap | 16 MiB |
| Tracing | One private Langfuse trace per run and a local events.jsonl |

The sandbox reserves one job per accepted input in its own attempt directory before compilation. The first eligible input triggers one ordinary build per task and program role. Later attempts use the immutable binary from that build. A compile failure supplies compiler evidence to all eligible attempts and starts zero executions. Each execution uses a fresh container pinned to the build image. Its report records the build ID, binary SHA-256, statement and profile limits, and the Docker-inspected memory in bytes. Only the compiled binary and the exact accepted input enter its execution container. Docker control calls have a 60-second timeout independent of the statement's execution deadline. The report records limit sources and subprocess timing. Local wall time and cgroup memory include the overhead documented by the runner. A bounded stream records truncation when a cap trips. A disabled input check prevents execution. Disabling output checks leaves a normal execution semantically inconclusive. Cache and remote tracing can also be switched off.

| Status | Evidence |
| --- | --- |
| `semantic_unknown` | Normal exit with accepted structural output, or with output checking explicitly skipped |
| `structural_failure` | Actual output was rejected by the accepted output validator |
| `runtime_error` / `contest_limit` | Observed process failure / enforced statement limit on accepted input |
| `local_limit` | A local cap tripped |
| `no_candidate` / `input_rejected` | Empty pool with no proposed bytes / only rejected inputs |
| `unexecuted` | Proposal available with the required input gate or submission stage disabled |
| `compile_error` | Compiler diagnostic or compiler resource limit, zero program executions |
| `validator_failure` | Validator crashed on a live check, its syntax check could not complete, or syntax or review repairs were exhausted |
| `provider_error` / `malformed_response` | Transport/provider failure / invalid model response |
| `infrastructure_error` / `interrupted` | Infrastructure failure / incomplete or uncertain observation |

## Generation profile

Every generator prompt includes a JSON example for its own response shape. Text candidates use `input`; `hypothesis` is one English sentence on one line, up to 400 characters. The schema and local parser enforce the length limit. Stress returns `generator_code`, `hypothesis` and `target` (`answer` or `time_complexity`). Compiler-guided copies a supplied `diagnostic_id`.

In the full pipeline a malformed generator proposal or repair records its reason in `generator.proposal` and uses no candidate slot. Collection continues within the round and input budgets. The judge receives all eligible candidates, including those collected before the failure. An empty pool yields `no_candidate` or `input_rejected` if all registered inputs were rejected.

New runs write `candidate.input`, `program.output` and JSONL fields `candidate_input`, `submission_output`, `reference_output`. The collector reads the artifact paths in older reports, and baseline metrics also read legacy JSONL. The changed prompt/schema fingerprint invalidates earlier validator cache entries.

The shipped profile contains this section.

```json
"generation": {
  "strategies": {"logic": true, "boundary": true, "compiler_guided": true, "stress": true},
  "max_rounds": 3,
  "max_unique_inputs": 12
}
```

Logic proposes one small input and a hypothesis. Boundary proposes up to three complete inputs with separate hypotheses. Compiler-guided runs the `gcc_warnings` and `gcc_analyzer` builds once. The warnings profile uses `-O2` and the analyzer uses `-O0 -fanalyzer`. The report merges source warnings across profiles. Five classes can inform a defined algorithmic hypothesis: `-Wduplicated-cond`, `-Wbool-compare`, `-Wsign-compare`, `-Wparentheses` and `-Wmisleading-indentation`. The model may abstain when the expression cannot affect a legal result. Other warnings, including memory-safety and undefined-behavior findings, are retained for source review. Raw streams stay in `diagnostics/`. Stress returns a deterministic Python data generator and an `answer` or `time_complexity` target. Its isolated materialization phase enforces `sandbox.generated_input_bytes` (default 1048576) on output. Logic, Boundary and Compiler-guided accept up to 65536 UTF-8 bytes per proposed input.

After every completed round a separate judge comments on the observations. The next round shares the same frozen records and comments across strategies. Records include IDs, hypotheses, input and stdout previews (160 and 256 bytes), execution and validation outcomes and measured milliseconds. Missing, empty, capture-truncated and preview-shortened output remain distinguishable. The serialized snapshot fits in 32 KiB, retains the newest complete entries and reports omission counts. An unavailable comment leaves observations available. The last comment is recorded even when the budget is exhausted. Its quota is the remaining unique-input budget divided by remaining rounds, rounded up. Each available strategy gets one reserved slot. Extra Boundary variants and repairs use spare capacity. When capacity is scarce the starting strategy rotates. An abstention, failed generator or duplicate consumes no unique slot. Rejected inputs and distinct repairs do consume slots. Exact byte equality includes line endings and trailing whitespace. Search continues after successful jobs and observed failures until a budget ends. A profile without `generation` enables Logic and Boundary with the same budgets. A two-switch strategy map keeps those two switches and disables the other strategies.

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
        assert Path('candidate.input').read_bytes() == Path(d['path']).read_bytes()
PY
```

`attempts/<candidate_id>/result.json` contains the originating call, round, strategy, input decision, execution evidence and output check. The root-level program and compiler streams belong to the selected attempt. `completed_executions` counts known executions if a later dispatch was interrupted and the total is null. The report records `ordinary_builds`, `diagnostic_builds`, `python_jobs`, `submission_jobs`, `execution_count`, `feedback_calls` and final `judge_calls` separately. `builds/submission/build.json` identifies the shared compilation and compiler streams. Baseline and reference jobs record their own `build.json`. The updated role/schema fingerprint and rebuilt image give fresh validator cache identities. See the [trace walkthrough](deploy/README.md#follow-a-selected-attempt).

## Verification

```sh
cd /root/hackathon_v2
V2_DOCKER_TESTS=1 python3 -m unittest discover -s tests -v
```
The [execution and round-feedback verification](reports/pipeline-20261127-42ef542f/REPORT.md) includes the Docker memory matrix, the archived `arc100_d` replay, GCC coverage on 50 historical tasks and a captured round-two request.


The repeatable suite uses model doubles, a second process for persistent cache reuse, and live Docker tests for subprocess and resource observations. The public live pair and provenance are in [acceptance/1423B](acceptance/1423B/). See [first-pipeline in OpenSpec](openspec/changes/first-pipeline/) for the external scoring boundary, artifact interfaces and future offline calibration design.
