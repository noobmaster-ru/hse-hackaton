# Self-hosted traces

Deploy the input validator contract with its matching sandbox image. The report's `observation.phase` is `validator_input` for input checks, `validator` for output checks, and `validator_syntax` for compilation of validator source. Input fixture events record stdin and its label. Output fixture events also record stdout.

The `validator.fixture_relabel` event records the old fixture and its replacement. The `fixture_conflicts` field in `validator.evaluation` lists unresolved labels sent back to the evaluator.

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
