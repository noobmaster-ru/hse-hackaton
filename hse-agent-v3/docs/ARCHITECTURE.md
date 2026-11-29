# Search architecture

`run-harness.sh` starts `harness_cli.py`. The batch runner loads the selected tasks, assigns budgets and opens a fresh model session for each task. The first search request supplies the statement, effective limits, reference source and variant sources. The provider sees variant aliases. The harness retains their mapping to submission IDs.

## Tools available to the search model

| Tool | Inputs | Action |
| --- | --- | --- |
| `test_input` | `stdin` | Run one complete UTF-8 input on the reference, then on every open variant if the reference succeeds. |
| `run_generator` | `python_code`, nonnegative `seed`, `count` from 1 to 50 | Run the sandboxed Python function `generate(seed, count)` and send its distinct inputs through the same execution path. |
| `verify_candidates` | Optional `candidate_ids` (1–8), checker source on first use | Replay a batch of candidates. Omitting IDs lets the harness select pending candidates across open variants. |

Inputs are deduplicated by exact bytes. The engine records streams, CPU time, memory and exit status for each execution. Output comparisons use byte tokens by default. In `lines` mode, line grouping also matters. Incomplete captures, build errors and administrative timeouts remain diagnostics.

## Local verification

One active checker per task implements `validate_input(stdin)` and `compare_outputs(stdin, reference_stdout, submission_stdout)`. It runs in a separate sandbox. Verification rebuilds the programs and runs the candidate in a fresh sandbox. For output differences, the checker tests the reference against itself and considers alternative correct answers. CPU timeouts require repeated measurements. Memory-limit evidence comes from cgroup events.

To revise the checker, the model supplies corrected code and a `revision_reason`. The harness tests public examples when available and rechecks existing finals. An interrupted revision preserves the previous checker. A completed revision can reopen a variant. The attempt history retains the input and the exact checker version used.

## Episodes and request budgets

Restarts are enabled by default. When progress stalls and enough budget remains, the model summarizes the episode. The next dialogue receives the task, current checker, observations and handoff. The input cache, open variants and request counters persist across episodes. Transport retries and summaries consume physical requests. The harness preserves assistant/tool message groups when compacting context.

Optional target search uses a separate request reserve and additional per-task time and input allowances. It focuses the model on one remaining variant while each new input still runs on all open variants. The engine records focused and incidental confirmations separately. [Budget flags and profile](../README.md#search-a-dataset)
