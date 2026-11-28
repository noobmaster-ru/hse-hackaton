# Self-hosted traces

Deploy the input validator contract with its matching sandbox image. The report's `observation.phase` is `validator_input` for input checks, `validator` for output checks, and `validator_syntax` for compilation of validator source. Input fixture events record input and its label. Output fixture events also record output.

Each `validator.fixture` event identifies the deterministic case, its source, the expected verdict and the sandbox observation. `validator.evaluation` records the checks and any findings or mismatches. On model generations, `code_revision` is zero-based and `response_attempt` starts at one for each operation. `retry_reason` on the next request links it to the previous failure. Sum usage across physical generations to include unsuccessful replies.

Run these commands as root on the work server from `/root/hackathon_v2`. Docker Engine and the Compose v2 plugin are required.

```sh
python3 deploy/init-tracing.py
docker compose --env-file /etc/hackathon-v2/langfuse.env -f deploy/compose.yaml up -d
curl --fail http://127.0.0.1:3137/api/public/health
```

The initializer generates root-readable credentials in `/etc/hackathon-v2` and preserves the existing secrets on subsequent starts. The CLI launcher sources `deploy/load-tracing-env.sh` to load only the project keys and ID. Compose starts the Langfuse web service, ingestion worker, PostgreSQL, ClickHouse, Redis and an S3-compatible SeaweedFS store. Data lives in project-scoped named volumes. Only the web service publishes a host port.

To open a report’s trace from your workstation, keep this forward running and open the report’s loopback URL.

```sh
ssh -N -L 3137:127.0.0.1:3137 root@work-server.example
```

Sign in as `owner@hackathon-v2.local` with the `UI_PASSWORD` from the protected server credentials file. The authenticated trace API also supports project-key access. Each run appends sanitized events immediately to `events.jsonl`. At completion the client sends size-bounded batches and verifies acknowledgments for every event. A delivery error records the cause in the report and journal. Langfuse’s worker indexes acknowledged events asynchronously.

The deployment uses Langfuse 3.150.0 and its versioned public ingestion contract. [Headless project initialization](https://langfuse.com/self-hosting/administration/headless-initialization) · [Versioned ingestion schema](https://github.com/langfuse/langfuse/blob/v3.150.0/fern/apis/server/definition/ingestion.yml)

## Follow a selected attempt

Deploy the Python modules and rebuilt sandbox image together. The monitor and client exchange `output_bytes` and `output_truncated`, and the job uses files named `input` and `output`. For a skipped generator call, find the `generator.proposal` event with status `malformed_response`; its reason, strategy, round and call ID identify the failed reply. The final `judge.selection` event lists the eligible candidates.

Rebuild the sandbox when deploying Python submission support. The client passes the Python language argument to the monitor during both compilation and execution.

```sh
cd /root/hackathon_v2
docker build -t hackathon-v2-sandbox:2 sandbox
V2_DOCKER_TESTS=1 python3 -m unittest discover -s tests -v
```

Open the private URL in `report.json` through the workstation forward above. The trace ID is the run ID. Start at `candidate.export` to get the selected candidate ID and byte hash. Find its `candidate.register` observation and check the source field for generation or corpus replay. Use the shared `call_id` to read the exact model messages, response schema, raw reply and local parse. Repairs include the rejected draft's ID. Under the candidate, inspect `input.check`, `role.execute` and, for normal output, `output.check`. For a model selection, `judge.judge` contains the candidate cards and selected ID. A cached witness or a generator nomination goes directly to verification. Match `judge.verify` to the independent target and reference streams by candidate ID and input digest. The final `judge.selection` records the eligible IDs. For Compiler-guided use the diagnostic ID to find the contributing profiles in `gcc.selection` and their original streams in `gcc.build`.

For local inspection use `.state/runs/<run_id>/events.jsonl` in file order. Round events identify the recipients and completed exchanges. Large ingestion records carry an original observation ID, a one-based part number and a total. In part order, base64-decode each output, concatenate the bytes, then parse the resulting UTF-8 JSON envelope. The journal keeps the entire sanitized event. Check `report.trace.status` and `acknowledged_events` for delivery. A delivery failure records unconfirmed observation IDs and leaves the journal on disk.

After syncing the monitor and Python modules, rebuild the image and run the suite below. The warnings build uses GCC at `-O2`. The analyzer build uses `-O0 -fanalyzer`. Inspect `diagnostics.source_findings` for all merged submission warnings and `diagnostics.selected` for IDs supplied to Compiler-guided.

Follow each draft's `result_path` and `sandbox.artifacts` to its execution and build evidence. The `role.execute` event identifies the program, container, role and input digest. The selected draft links `final_check.result_path` to the judge execution and its own streams. Use `report.hypotheses_path` relative to `--state` to find the originating hypothesis and other targets that received these bytes. Compare the inspected cgroup memory with the effective limit and its recorded source.

Inspect `round_judge.round_feedback` and `round.feedback` for the addressed exchange. Search the next generator request for the same strategy and candidate ID. The report counts addressed feedback and final selection separately. To exercise grouped collection and container reuse, follow the role-search acceptance command in the project README.

## LLM connections

The launchers resolve `--llm` before loading the selected credential. Both single-pair and collection mode use the same precedence and profile names. The effective pair appears in the run report, the trace configuration and each generation event. [Commands for all three profiles](../README.md#select-the-llm)

Both OpenRouter models read `/etc/codehacker/openrouter.key` into the trusted process. Requests use `POST /api/v1/chat/completions` through `127.0.0.1:18443` on the server. The forward reaches `openrouter.ai:443` via `relay.example:22`. The HTTP Host, SNI and certificate hostname are all `openrouter.ai`.

The HSE profile requires the operator-supplied file `/etc/codehacker/hse-team.key`, readable only by its owner (mode 0600). An absent or empty file stops the launcher before network access. The client sends `Authorization: Bearer` to `POST https://hack-contest.hse-hack-club.ru/v1/chat/completions` using direct, certificate-verified HTTPS regardless of proxy settings. Credentials stay in the trusted process and are excluded from job containers, configs and run evidence.

### Single-call experiment on the work server

From the experiment checkout, use `sh run_baseline.sh` for one inference, or `sh run_baseline.sh --collect` for an ordered batch with offline execution. The launcher loads the selected provider credential and the Langfuse credentials in the trusted process. The batch uses a fresh output directory, a separate inference state and the same pinned sandbox image for the submission and reference. The batch directory's `state/runs/<id>/events.jsonl` records each generator exchange. [Commands and artifact layout](../README.md#single-llm-baseline)

### Local knowledge snapshot

Place the schema-v1 directory on the trusted worker and pass its path to `--knowledge-path`. Snapshot files are read by the agent process outside the execution container. Keep private run reports and model traces with experiment artifacts. Reserve separate fresh output and state directories for each arm and pin the same sandbox image ID. [Profiles, split modes and commands](../README.md#knowledge-guided-generation)
