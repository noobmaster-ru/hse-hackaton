# Implementation and verification

See [open questions after TrickyBugs50](open-issues.md) for the remaining sandbox, collector and validator issues.

- [x] Verify published contract and standalone adapter.
- [x] Implement role schemas, prompts, isolated histories and tunneled provider.
- [x] Build isolated validator, compiler and single-launch executor.
- [x] Start self-hosted tracing and test delivery/error evidence.
- [x] Implement fixture evaluation, bounded repairs and atomic persistent reuse.
- [x] Implement selection, input gate, byte artifacts, report and CLI.
- [x] Run deterministic cases including restart, context isolation and execution counts.
- [x] Verify published acceptance provenance and run real Qwen, Docker and Langfuse.

## Structured responses and validator syntax

- [x] Verify strict schema requests and local extraction of one complete JSON object. Cover surrounding text, multiple objects, truncated JSON and duplicate keys.
- [x] Verify syntax checking before review, including automatic removal of a standalone trailing brace, focused builder feedback and repair exhaustion.
- [x] Run the full 60-test suite with Docker and replay stored TrickyBugs50 responses against the updated parser and syntax repair.
- [ ] Send live requests through OpenRouter to verify the new strict JSON Schemas with Qwen for every operation.

## Input validator interface

- [x] Rebuild the work-server sandbox and verify that input fixtures and live checks use the same one-argument entry point.
- [x] Replay the saved reviews for the 25 stdout-dependent TrickyBugs50 validators against the new input schema. Verify that the old `abc164_b` module cannot run as an input validator.
- [ ] Rebuild and check the same 25 input validators against their official and archived inputs with live Qwen. Attempt `validator-contract-fixes-20261125T214240Z` stopped before model calls because the configured OpenRouter key file was missing.

## Fixture label corrections

- [x] Verify that an exact label correction replaces the earlier label, a same-round conflict requires resolution, and a pending conflict exhausts the existing budget.
- [x] Run all 63 tests on the work server with Docker enabled.
