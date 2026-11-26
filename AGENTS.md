# Repository instructions

## Keep code and documentation aligned

Before finishing a change, compare the affected behavior with the corresponding documentation and update it in the same change. A refactor that preserves behavior only needs a consistency check.

- Update [README.md](README.md) when commands, configuration defaults, run statuses, or report and dataset formats change. Check examples against `run.sh`, the CLI entry points in `v2/`, and `profile.json`.
- Update the relevant OpenSpec requirements and scenarios when a contract changes. Use [first-pipeline](openspec/changes/first-pipeline/) for the pipeline and [collect-dataset](openspec/changes/collect-dataset/) for the collector. Update `design.md` when component interfaces or stage order change. Check off items in `tasks.md` after the corresponding work or verification is complete.
- Review validator cache identity when changing validator prompts, schemas, or execution interfaces. Ensure cached validators are reused only when they remain compatible.
- Update [deploy/README.md](deploy/README.md) when launch, tracing, or deployment steps change. Verify the commands against `run.sh`, `deploy/`, and `sandbox/Dockerfile` as applicable. Use placeholders for environment-specific hostnames and keep credentials out of tracked files and logs.
- Keep acceptance fixture provenance in `reports/acceptance/` aligned with any fixture changes. Preserve historical experiment evidence under `reports/` and record new results with their own run IDs.

## Verification

Use the [README verification commands](README.md#verification) for behavior changes. Run the relevant tests and use the designated Linux work server for Docker or live provider checks. Report which checks ran and which still need verification.
