# Run the harness

Run these commands from `hse-agent-v3/`. The launcher also works by absolute path. Relative dataset, configuration and output paths resolve from your current directory.

## Execution environment

Use Python 3.10+ on a Linux x86-64 host or VM with a local rootful Docker Engine. Run the harness with permission to create cgroups and write the CPU, memory and PID controls under `/sys/fs/cgroup`. It inspects container PIDs through the host's `/proc`, so start the harness inside the same Linux machine as the daemon. A macOS or Windows workstation can run the synthetic suite and contest client directly.

```sh
docker build -t hse-agent-v3:official-3.12.3-v2 sandbox
```

The harness creates temporary containers from this image and removes them after use. Python and C++ contestant toolchains are included in the image. Docker Compose is only needed for [self-hosted tracing](../deploy/README.md).

| Model route (`--llm`) | Credentials and connection |
| --- | --- |
| `hse-coder-next` | Direct HTTPS. Put the model API token in `/etc/codehacker/hse-team.key` with owner-only permissions (mode `0600`). |
| `openrouter-coder-next` | Set `OPENROUTER_API_KEY` or use `/etc/codehacker/openrouter.key`. Provide a local TCP tunnel at `127.0.0.1:18443` forwarding to `openrouter.ai:443`. |

The selected provider receives the task statement and source code. The contest submission client uses its own credential setting, `HACK_TOKEN`. [Contest client commands](../README.md#submit-a-counterexample-from-your-workstation)

## Tests and smoke search

```sh
python3 -m unittest discover -s tests -v
V3_DOCKER_TESTS=1 python3 -m unittest discover -s tests -v
./run-harness.sh --smoke --llm hse-coder-next --max-calls 8
```

The first command runs the synthetic suite. On a prepared Linux host, the second also exercises the real sandbox using test fixtures. The third runs two built-in tasks through the selected live provider.

## Search a dataset

Provide one directory per task, one reference and at least one variant. The statement and sources use UTF-8. Include explicit CPU and memory limits in the statement, for example `Time limit: 1 second` and `Memory limit: 64 MiB`. Task and variant identifiers support ASCII letters, digits, underscores and hyphens. Both `.py` and `.cpp` sources are supported.

```text
dataset/
  4/
    statement.md
    4-correct.py
    4-1.cpp
    4-2.py
```

```sh
./run-harness.sh --dataset /data/problems --llm hse-coder-next \
  --tasks 4 --runs-dir ./runs --max-calls 40
```

| Flag | Meaning and default |
| --- | --- |
| `--dataset DIR` or `--smoke` | Required. Choose a dataset root or the two built-in tasks. |
| `--llm ROUTE` | Required. Select a provider from the table above. |
| `--tasks ID ...` or `--submissions ID ...` | Select ordered task IDs or specific variant IDs such as `4-1`. By default the harness processes the full dataset. |
| `--runs-dir DIR` | Parent directory for a new run. Defaults to `./runs`. |
| `--max-calls N` | Base model-request budget for the whole batch, including retries and summaries. Defaults to 100 for a dataset and 8 for smoke. |
| `--max-cases-per-task N` | Base limit on distinct inputs per task. Defaults to 450. |
| `--task-seconds N` | Base wall-clock budget per task, including builds and verification. Defaults to 600. |
| `--config FILE` | Merge a partial JSON configuration over the bundled [defaults](config.json). |
| `-h`, `--help` | Print the command syntax and exit. |

The default output comparison splits output into tokens. A config containing `{"output_comparison":"lines"}` also checks line grouping. The optional [high-budget profile](profiles/high-budget.json) enables focused target search with a separate model-call reserve and additional per-task input and time budgets.

The CLI prints the path to the run's `result.json` before the first model request. Exit code 0 allows unresolved variants. Codes 1, 2 and 130 indicate execution errors, invalid CLI arguments and handled cancellation, respectively. [Find and replay a counterexample](docs/EXPERIMENTS.md)
