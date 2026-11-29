# Harness development

Use `agent-v3/` branches for harness development. Keep `run-harness.sh` callable from any working directory. Document changes to commands, configuration and artifacts in the [run guide](README.md) and the relevant guide under `docs/`.

- Start each task with fresh observations and hypotheses. Preserve its experimental state and journal across episodes. Keep the same model route throughout the task and supply the full statement, limits and source files required by the active search mode.
- Keep the direct-input, generator and batch-verification tools compatible with the task's shared checker. Preserve exact input bytes, code provenance, verdicts and the dataset revision needed for replay.
- Check native tool calls, physical retries, budgets and stop reasons. Run `python3 -m unittest discover -s tests -v` here. On a dedicated Linux sandbox host, set `V3_DOCKER_TESTS=1` to include integration tests.
- Run untrusted programs in the Linux sandbox. Keep credentials in the trusted process. If trace delivery fails, inspect local events and delivery acknowledgments.
- Freeze the search artifacts before external evaluation. Record the source of each verdict and keep downstream evaluation data separate from prompts and test fixtures.

For changes under `harness/`, also read the [search-loop instructions](harness/AGENTS.md).
