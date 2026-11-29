# Contest counterexample harness

The harness searches for a valid input that distinguishes a submitted program from the reference. You can run the search on a Linux machine or submit an existing input from any workstation with Python 3.

## Run the local tests

From the repository root, run the synthetic suite with Python 3.10 or newer. It uses test doubles and skips the Docker integration tests by default.

```sh
cd hse-agent-v3
python3 -m unittest discover -s tests -v
```

For real execution, run the following from `hse-agent-v3/` on a Linux x86-64 host or VM with rootful Docker and writable cgroup v2. The first command builds the image. The second runs the integration tests alongside the synthetic suite. The smoke search also requires credentials for the selected model provider.

```sh
docker build -t hse-agent-v3:official-3.12.3-v2 sandbox
V3_DOCKER_TESTS=1 python3 -m unittest discover -s tests -v
./run-harness.sh --smoke --llm hse-coder-next --max-calls 8
```

## Submit a counterexample from your workstation

The official client needs Python 3, network access and your team's contest token. It uploads inputs for judging on the contest server. Docker, a model key and a local harness installation are optional for this workflow.

1. In a working directory outside the checkout, download the client and set your token in the current shell.

   ```sh
   curl -fsS "https://hack-contest.hse-hack-club.ru/client.py" -o client.py
   export HACK_TOKEN='YOUR_TEAM_TOKEN'
   ```

2. Name each input after its contest submission ID. For example, to use the harness output for variant `4-1`, replace `/path/to/runs/RUN_ID` with your run directory and copy the file without editing its bytes.

   ```sh
   cp /path/to/runs/RUN_ID/tasks/4/solutions/4-1/final_counterexample.in 4-1.in
   python3 client.py submit 4-1.in
   ```

   To submit several inputs together, place the named files at the root of a new ZIP archive. The client accepts uploads up to 15 MiB.

   ```sh
   python3 -m zipfile -c tests.zip 4-1.in 4-2.in
   python3 client.py submit tests.zip
   ```

3. Copy the submission ID from the JSON returned by `submit`. Use it to check that upload, or request progress for the whole team.

   ```sh
   python3 client.py status SUBMISSION_ID_FROM_SUBMIT
   python3 client.py progress
   ```

Run `python3 client.py --help` for all client commands. For an identical upload that you may need to retry, pass the same `--key RETRY_KEY` to each `submit` attempt. This key identifies the upload. `HACK_TOKEN` authenticates the team.

## Repository guide

| What you want to do | Where to go |
| --- | --- |
| Prepare a dataset, configure a provider, select variants or set CLI budgets | [Harness run guide and flag reference](hse-agent-v3/README.md) |
| Understand the search tools, checker and episode changes | [Search architecture](hse-agent-v3/docs/ARCHITECTURE.md) |
| Locate an input or reproduce it in a fresh sandbox | [Run artifacts and replay](hse-agent-v3/docs/EXPERIMENTS.md) |
| Enable optional tracing with Docker Compose | [Langfuse setup](deploy/README.md) |
| Work on the repository | [Development instructions](AGENTS.md) |
