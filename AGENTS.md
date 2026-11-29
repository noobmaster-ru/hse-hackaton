# Repository development

Work on the harness in `hse-agent-v3/`. Follow its [development instructions](hse-agent-v3/AGENTS.md) and [run guide](hse-agent-v3/README.md). Test changes to search logic on independent synthetic tasks. Start each task with an empty search session.

Use a dedicated Linux host or VM with rootful Docker and cgroup v2 for program execution. Keep contest datasets, raw submissions, run archives and credentials outside Git. Use placeholder hostnames and credentials in examples. See the [tracing guide](deploy/README.md) for optional instrumentation.
