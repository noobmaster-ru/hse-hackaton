# hackathon_v2

Find one countertest for a contest submission. The pipeline tries stored inputs for the same problem first. With a reference and a specified comparison rule, it exports a counterexample when the independent judge reproduces the failure.

The TrickyBugs50 baseline produced one confirmed wrong answer across 50 tasks. See the [baseline results and recommendations](reports/trickybugs50-20261124T212259Z-ykm09fx_/README.md) and the [pipeline verification checklist](openspec/changes/first-pipeline/tasks.md) for completed and pending checks.

The validator-only TrickyBugs50 experiment builds each input and output validator independently, records every model response attempt, and scores the accepted modules on held-out archive data and format controls. [Results](reports/validator-stability-20261126T151233Z/REPORT.md) · [Reproduction commands](reports/validator-stability-20261126T151233Z/REPRODUCE.md)

The paired experiment on `fix/validator-builder-stability@3fe5c24` found 9 confirmed wrong answers in 50 tasks with the full no-review agent and 2 in 50 with the one-call baseline. Both methods returned 50 candidates. [Paired report, adjudications and reproduction commands](reports/trickybugs50-paired-20261126T182347Z-3fe5c24/REPORT.md)

The live Problems50 report includes per-target inputs, both program outputs, generator hypotheses, addressed feedback and independent cross-target replays. [OpenRouter Coder Next analysis, 28 November](reports/problems50-openrouter-coder-next-20261128T071512Z/REPORT.md)

## Offline knowledge base

The [knowledge snapshot](knowledge/README.md) contains 6,510 historical cases from TrickyBugs, Codehacks and Open-R1, with 60 bug patterns and 61 test-construction recipes. Verify the local data with `python3 -B knowledge/tools/validate.py`. The [build report](knowledge/reports/BUILD_REPORT.md) documents held-out problems, source coverage and four independently checked local reproductions.

## Run one pair on the work server

```sh
ssh root@work-server.example
cd /root/hackathon_v2
sh run.sh acceptance/1423B/statement.txt acceptance/1423B/submission.cpp
```

To compare against a reference, run `sh run.sh statement.txt wrong.cpp --reference correct.py --comparison tokens`. Set the comparison rule from the task's checker. The two-file invocation remains available with reference evidence marked unavailable.

From Windows, use `wsl -- ssh root@work-server.example`. Replace the two arguments with the paths to your own UTF-8 files. Both launchers select Python 3 for a submission ending in `.py` (case-insensitive). Other filenames use GNU C++17 for compatibility with existing datasets. The command prints one JSON object with the run ID, status, report, log, candidate path and trace URL or delivery error. A null candidate means there is no answer file. Each invocation starts a fresh run. The CLI returns 0 for completed dispositions (including a compile error) and 2 for an operational failure.

Use the optional single-pair flags `--problem-id` and `--target-id` to share the same identities as a grouped manifest.

The default state directory is `.state` in the project. Use `--state DIRECTORY` or `--config PROFILE` to override the locations. Each `.state/runs/<run_id>/report.json` points to the exact input files, validator artifacts, draft files and applicable compiler and program streams. Run artifact paths are relative to the run directory. The shared hypotheses path is relative to the state directory. Before target dispatch the role writes its attempt record with an unknown execution count. The run report checkpoints completed rounds. Check the report and journal for the last completed phase.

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

The report's `configuration` and the trace record the effective provider and model. Validator cache keys include both values. Reuse also requires matching validator fingerprints, settings and sandbox image ID.

## Collect a dataset

Run the collector from `/root/hackathon_v2` on the work server.

```sh
sh run.sh --collect manifest.json observations.jsonl
```

The manifest is a UTF-8 JSON array. Relative paths are resolved from the manifest directory. The collector selects the toolchain independently from each program filename. For example, a row may pair a C++ submission with a `.py` reference.

```json
[
  {
    "statement": "cases/01/statement.txt",
    "submission": "cases/01/incorrect.cpp",
    "reference": "cases/01/reference.cpp"
  }
]
```

The JSONL contains one row per entry in manifest order with `statement`, `candidate_input`, `hypothesis`, `reference_output` and `submission_output`. The collector verifies the selected input against the draft and both execution hashes, then reads the streams from the independent final check.

To compare related submissions, add `problem_id`, `target_id` and optionally `comparison` to each entry. Five entries with the same problem ID and five distinct target IDs produce five runs and five rows. Group members share the statement, reference and comparison rule. Only Differential receives the other four named submissions. Grouped output rows include both IDs.

```json
[
  {"problem_id":"sum","target_id":"a","statement":"sum.txt","submission":"a.cpp","reference":"ref.py","comparison":"tokens"},
  {"problem_id":"sum","target_id":"b","statement":"sum.txt","submission":"b.py","reference":"ref.py","comparison":"tokens"}
]
```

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

The experiment verifies the hashes of all 50 statements and both C++ sources per task. A fresh cache holds validators built with the public examples from each statement, syntax checks and deterministic checks. All generation strategies and the selection judge follow the regular pipeline. The collector reads the reference stream from the final judge run. Each completed task writes its observation and run ID under `pairs/<task>/`. The final `observations.jsonl` follows manifest order. `metadata.json` records source, dataset and image identities, and `completion.json` records per-task timings and the output digest.

### Knowledge-guided generation

For the complete TrickyBugs-only research corpus, use `sh run.sh statement.txt submission.cpp --config profile-trickybugs.json`. Build its matching sandbox with `docker build -t hackathon-v2-sandbox:trickybugs-2219 sandbox`. The profile enables Knowledge with all 2,219 historical submissions eligible before target exclusions. [Corpus, evidence and rebuild instructions](knowledge_trickybugs/README.md)

Set `generation.strategies.knowledge_guided` to `true` in a copy of the profile and supply `knowledge.path` for a schema-v1 snapshot. The default is off. Relative paths start at the repository root. Research snapshots require `knowledge.usage_mode=research`. Contest mode checks source and snapshot approval. For a single pair, pass the resulting profile to the ordinary entry point. [Runtime commands](#run-one-pair-on-the-work-server)

The profiler reads the statement and the submitted program once before the first round. A malformed or empty profile falls back to a bounded lexical query. The retriever ranks eligible mathematical error patterns using query-tag coverage and Okapi BM25. The default weights are 0.35 for implementation algorithm, 0.15 for problem tags, 0.15 for data structure and 0.35 for text. Unspecified query groups drop out of the weighted mean. NFKC, case folding, identifier splitting and taxonomy aliases apply to search text. BM25 uses a separate document collection for each layer, with `k1=1.5` and `b=0.75`.

Each Knowledge request includes the same top ten eligible patterns from the ranked list (or all available when fewer match). The generator selects applicable examples from the full list using the current source and earlier attempts. By default each pattern includes up to one linked case and one recipe, within a 32,768-byte UTF-8 knowledge budget. Explicit size and count limits can reduce this context. Records carry evidence status, prerequisites and limitations. Each local decision proposes one input and receives its own execution observation. Repairs retain the original pattern and recipe. Each run records the search profile, ranking, bundle membership, timing and the origin of candidates in its private report. The updated role/contract fingerprint causes one cold build of earlier cached validators.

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

Strict knowledge retrieval checks pre-extraction exclusion of the target. Known target IDs, aliases and hashes filter both historical cases and the patterns or recipes derived from them. The current snapshot documents pre-extraction exclusions for TrickyBugs50. Use `--split-mode exploratory` to measure this snapshot on TrickyBugs250 and report matched strata separately. The full-250 rate cannot establish performance on unseen tasks. In the full pipeline the judge executes the reference during search. [Snapshot and retrieval diagnostics](reports/knowledge-generator-v1/REPORT.md)

### Single-LLM baseline

One fresh Logic Generator call receives the problem statement and submitted source. It returns one candidate and a short hypothesis, or abstains. A provider error or malformed answer ends the pair immediately. The generator uses the same model, settings, generator instructions and response schema as the full pipeline. The one-shot request contains no round quota or previous observations. Each pair starts a fresh history. Model traces and exact candidate bytes are available under the separate state directory.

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

`profile.json` configures the validator builder, evaluator, generation strategies and the selection judge and application-owned dispatch. Each operation requests a strict JSON Schema. The local parser validates the response against the operation's contract and can recover a single complete JSON object surrounded by text. Ambiguous, incomplete or invalid responses produce `malformed_response`.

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
| Rejected input repair budget | 1 additional repair request per role per round |
| Build | GNU C++17 with `-O2` or Python 3 bytecode compilation, 30 s, 768 MiB |
| Submission and reference | 1 CPU, statement wall time and memory per execution, with 5 s and 2048 MiB profile fallbacks. |
| Validator | 3 s, 128 MiB per call |
| Process and output caps | 32 processes per container, 65,536 bytes per stream. Stress generator output has a separate 1 MiB cap. |
| Executable and file size cap | 16 MiB |
| Tracing | One private Langfuse trace per run and a local events.jsonl |

Each role compiles each program once. Its first execution or input materialization creates an isolated Docker container. Later jobs restart that container with a fresh process namespace and tmpfs, and a read-only mount containing the current job. Compilation and validator checks have independent technical limits. For Python the execution timer includes interpreter startup. Docker control, model and queue time are outside the measured program wall time. The report includes elapsed time, exit status, signal, output truncation, the applied time and memory values and their sources.

| Status | Evidence |
| --- | --- |
| `output_mismatch` | Different outputs under the specified comparison rule |
| `semantic_unknown` | Normal exit with accepted structural output, or with output checking explicitly skipped |
| `structural_failure` | Actual output was rejected by the accepted output validator |
| `runtime_error` / `contest_limit` | Observed process failure / enforced statement limit on the observed input |
| `local_limit` | A local cap tripped |
| `no_candidate` / `input_rejected` | No verified selection under the configured comparison / only rejected inputs |
| `unexecuted` | Proposal available with the submission stage disabled |
| `compile_error` | Compiler diagnostic or compiler resource limit, zero program executions |
| `validator_failure` | Validator crashed on a live check, its syntax check could not complete, or syntax or review repairs were exhausted |
| `provider_error` / `malformed_response` | Transport/provider failure / invalid model response |
| `infrastructure_error` / `interrupted` | Infrastructure failure / incomplete or uncertain observation |

## Generation profile

The shipped profile enables Logic, Boundary, Compiler-guided, Stress and Differential. Knowledge is opt-in in `profile.json` and enabled in `profile-trickybugs.json`. Compiler-guided requires an applicable C++ branch/value diagnostic. Differential requires a reference and a peer. The report records reasons for skipped strategies.

| Parameter | Default | Scope |
| --- | --- | --- |
| `modules.input_validation`, `modules.output_validation` | `false` each | Independent preparation, cache lookup and candidate checks |
| `generation.max_rounds` | 3 | Exchanges per active strategy |
| `generation.local_attempts` | 2 | Sequential local decisions per role per round |
| `generation.max_unique_inputs` | 12 | Distinct byte sequences per role per target |
| `generation.batch_size` | 12 | Maximum generator indices per series |
| `generation.batch_bytes` | 1,048,576 | Total materialized bytes per series, including repeats |
| `generation.batch_seconds` | 60 | Series deadline for starting cases and materializing bytes. Dispatched contest jobs retain their own limits. |
| `generation.duplicate_attempts` | 2 | Consecutive duplicate-only proposals before stopping a role for this target |
| `generation.strategies.differential` | `true` in shipped profiles | Compare target and named peers |
| `--comparison` or manifest `comparison` | `unknown` | Use `exact` for byte equality or `tokens` for whitespace-separated token equality |

Every generator receives the statement and labeled sources for the target and available reference on each request. Logic tests a mathematical assumption. Boundary tests branch transitions. Compiler-guided uses defined value or branch warnings from the two GCC profiles. Stress materializes an input family using the bounded Python interpreter. Knowledge binds hypotheses to retrieved patterns and recipes. Differential compares named implementations, can request one peer run on the same input, and can supply a restricted input-generator program. Peer agreement is hypothesis evidence.

### Reuse inputs between solutions

Keep the same `--state` directory for the group. The collection lives at `<state>/problems/<key>/hypotheses.jsonl`. The key includes the optional problem ID, exact statement and reference hashes, reference language and comparison rule. The statement identifies an ungrouped problem. A target's ID, language and source hash identify its observations inside the collection.

The JSONL links each hypothesis to its strategy, original target, round, call and recipe. Join events by `hypothesis_id`. Input events link `inputs/<sha256>` relative to the collection and a result file relative to state. Attempts include ideas without bytes, generator failures, rejected inputs, matches and duplicates. Judge events link the independent verdict. Keep the run directories with the journal for access to the execution streams.

Before GCC diagnostics, Knowledge profiling or generator calls, the new target tries previous judge-confirmed inputs from other targets, then other saved inputs and unfinished recipe members. It runs its own enabled input checks and comparison. A confirmed replay ends the search. A match stays in the collection for subsequent targets. Generators receive a bounded history of current-target observations across strategies and the problem's earlier hypotheses.

### Generate and adjudicate a series

Stress and Differential can return Python source in `generator_code`, with integer `case_count` and `seed`. The controller saves `generate_input.py` and runs it in the restricted materializer once per index. The variables `case_index` (starting at zero), `case_count` and `seed` are supplied. Each invocation prints one complete input with its original whitespace. For instance, `print(case_index + 1)` enumerates positive integers for a problem that permits them. A sampled family can use `import random` and `random.Random(seed + case_index)`. The materialization artifacts contain the effective program, parameters, limits and output.

All strategies can request a reference observation by proposing an input. One worker claims each SHA-256 before dispatch. Other workers receive its result, including matches and failures. Each program reads the same saved bytes through stdin under its own language runtime. The series summary lists received cases, duplicates, matching IDs, differences and termination reasons. Stress or Differential can nominate a saved difference using `selected_candidate_id` with the remaining fields null, or propose a revised series describing the untested condition.

At the end of a round, the judge checks nominated differences, or the selection model chooses a saved candidate ID. A separate judge runner reads the stored bytes, checks the hash, repeats enabled validation and independently executes the target and available reference. A final mismatch, qualifying runtime failure or contest limit with a successful reference can confirm the candidate. When the final check disagrees, search continues within the remaining budget. With an exact or token rule and an available reference, exhaustion produces `no_candidate`. Without a reference or with an unknown checker, the pipeline can still return a proposal with the measured level of evidence. Disabled input validation gives `conditional_on_input_validity` on a reproduced difference.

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

In `report.json`, `selected_source` identifies cache replay or generation. `cache_inputs`, `new_unique_inputs` and `duplicates` count distinct replayed inputs, distinct generated inputs and repeated proposals during search. `generator_calls` counts strategy decisions, including nominations. `judge_calls` counts model selections and `judge_checks` lists independent sandbox checks. `submission_jobs` and `reference_jobs` include final verification. The selected draft links its screening result and independent `final_check`. The exported streams belong to the final check under `roles/judge/<candidate_id>/`.

## Verification

```sh
cd /root/hackathon_v2
V2_DOCKER_TESTS=1 python3 -m unittest discover -s tests -v
```
The [execution and round-feedback verification](reports/pipeline-20261127-42ef542f/REPORT.md) includes the Docker memory matrix, the archived `arc100_d` replay, GCC coverage on 50 historical tasks and a captured round-two request.


Run `python3 acceptance/role-search/verify.py /tmp/role-search-acceptance` with a fresh output directory on Linux for grouped cache replay, batch generation, TLE recovery, captured second-round requests and independent export checks. For a separately built image, set `V2_TEST_IMAGE=TAG` for unittest and pass `--image TAG` to the acceptance script. The acceptance transport returns deterministic responses and the programs execute in Docker.

The repeatable suite uses model doubles, a second process for persistent cache reuse, and live Docker tests for subprocess and resource observations. The public live pair and provenance are in [acceptance/1423B](acceptance/1423B/). See [first-pipeline in OpenSpec](openspec/changes/first-pipeline/) for the external scoring boundary, artifact interfaces and future offline calibration design.
