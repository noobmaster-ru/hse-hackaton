# Inspect and replay a run

The CLI prints the path to `result.json` when a run starts. The run directory records the task inventory, effective configuration, input and source hashes, model requests and executions. Keep the directory private because it contains statements, source code and model exchanges.

| Path inside the run directory | What it contains |
| --- | --- |
| `result.json`, `summary.md` | Batch status, stop reasons, counters and paths to locally verified inputs. |
| `events.jsonl` | Local event stream, also available when tracing is disabled. |
| `tasks/ID/observations/`, `tasks/ID/candidates/` | Exact input bytes, captured program streams and candidate records. |
| `tasks/ID/checker/SHA256/`, `tasks/ID/verification/CANDIDATE/attempt-NNN/` | Checker source, provenance, controls and verification attempts. |
| `tasks/ID/solutions/VARIANT/final_counterexample.in` | Current locally verified input for the variant, when available. Copy its bytes to a file named after the contest variant for submission. |
| `tasks/ID/agent/calls/NNN/` | The physical request, response, metadata and tool outputs. Use `request.json` to see what the model received. |
| `tasks/ID/agent/episodes/NNN/` | Episode boundaries, messages, progress and handoff when a restart occurs. |

A raw candidate records a discrepancy. Local verification checks input validity and reproduces the failure under the task checker. The contest service supplies the official verdict after upload. [Contest client commands](../../README.md#submit-a-counterexample-from-your-workstation)

## Reproduce a local counterexample

Run from `hse-agent-v3/` on a prepared Linux sandbox host. Use the matching harness revision, original dataset and recorded Docker image. Choose a new output directory.

```sh
python3 -I acceptance/recheck_harness.py \
  --run /data/runs/RUN_ID --dataset /data/problems --out /data/audits/RUN_ID
```

| Required flag | Value |
| --- | --- |
| `--run` | Completed run directory containing `result.json`. |
| `--dataset` | Dataset root with the same statements and sources. |
| `--out` | New directory where the audit writes its findings. |

Replay validates hashes and traces the saved input and checker to the tool call that produced them. It executes the original programs and checker in a fresh sandbox using the recorded image ID, input and limits. Replay uses no model requests. A reproduced witness confirms repeatability under that checker.
