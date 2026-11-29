# Optional Langfuse tracing

The harness writes local events on every run. To send traces to Langfuse, start the stack explicitly on the Linux host with Docker Engine and Compose v2. Run from the repository root as root.

```sh
python3 deploy/init-tracing.py
docker compose --env-file /etc/hackathon-v2/langfuse.env -f deploy/compose.yaml up -d
curl --fail http://127.0.0.1:3137/api/public/health
. deploy/load-tracing-env.sh
```

The initializer creates owner-readable credentials under `/etc/hackathon-v2/` and reuses them on subsequent starts. Source the environment in the shell that will launch the harness. Save the following JSON in a local file and pass its path with `--config`.

```json
{"tracking":{"langfuse":{"enabled":true,"base_url":"http://127.0.0.1:3137"}}}
```

Compose starts the web service, ingestion worker, PostgreSQL, ClickHouse, Redis and SeaweedFS. Only the web service publishes a host port. To access a remote instance, run this tunnel on your workstation and open `http://127.0.0.1:3137`.

```sh
ssh -N -L 3137:127.0.0.1:3137 user@work-server.example
```

Use the initial user email configured in [compose.yaml](compose.yaml) and the generated `UI_PASSWORD` from the protected environment file. To stop the stack while keeping data in its named volumes, run the following on the host.

```sh
docker compose --env-file /etc/hackathon-v2/langfuse.env -f deploy/compose.yaml down
```
