# Self-hosted traces

Run these commands as root from the repository root on the work server. Docker Engine and the Compose v2 plugin are required.

```sh
python3 deploy/init-tracing.py
docker compose --env-file /etc/hackathon-v2/langfuse.env -f deploy/compose.yaml up -d
curl --fail http://127.0.0.1:3137/api/public/health
```

The initializer generates root-readable credentials in `/etc/hackathon-v2` and preserves the existing secrets on subsequent starts. Before starting a v3 Logic run with Langfuse enabled, source `deploy/load-tracing-env.sh` in the trusted shell to export the project keys and ID. Compose starts the Langfuse web service, ingestion worker, PostgreSQL, ClickHouse, Redis and an S3-compatible SeaweedFS store. Data lives in project-scoped named volumes. Only the web service publishes a host port.

To open Langfuse from your workstation, keep this forward running and visit `http://127.0.0.1:3137`.

```sh
ssh -N -L 3137:127.0.0.1:3137 root@work-server.example
```

Sign in as `owner@hackathon-v2.local` with the `UI_PASSWORD` from the protected server credentials file. The authenticated trace API also supports project-key access. Each run appends sanitized events immediately to `events.jsonl`. At completion the client sends size-bounded batches and verifies acknowledgments for every event. A delivery error records the cause in the report and journal. Langfuse’s worker indexes acknowledged events asynchronously.

The deployment uses Langfuse 3.150.0 and its versioned public ingestion contract. [Headless project initialization](https://langfuse.com/self-hosting/administration/headless-initialization) · [Versioned ingestion schema](https://github.com/langfuse/langfuse/blob/v3.150.0/fern/apis/server/definition/ingestion.yml)

For v3 provider settings and the optional Langfuse configuration, see the [v3 run guide](../hse-agent-v3/README.md). The [v2 deployment guide](https://github.com/noobmaster-ru/hse-hackaton/tree/legacy_main_v2/deploy) documents historical validator traces and baseline runs.
