# Implementation and verification

See [open questions after TrickyBugs50](open-issues.md) for the remaining sandbox, collector and validator issues.

- [x] Verify the standalone [knowledge snapshot](../../../knowledge/reports/BUILD_REPORT.md) against the original release files on the work server. All 6,510 source records, 25 offline tests and the checkpoint rebuild passed.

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
- [x] Rebuild the 25 historically stdout-dependent input validators with live Qwen and evaluate available artifacts on official and archived inputs. On `fa361e6`, 22 of the 25 passed and three jobs stopped during construction. [Paired evidence](https://github.com/noobmaster-ru/hse-hackaton/blob/b98071412a9f35cf7f050af9acabced2b9664320/reports/trickybugs50-validator-evaluation-fa361e6/quality.json)

## Historical fixture label corrections (superseded by findings-only review)

- [x] Verify that an exact label correction replaces the earlier label, a same-round conflict requires resolution, and a pending conflict exhausts the existing budget.
- [x] Run all 63 tests on the work server with Docker enabled.

## Multiple candidates and a separate judge

- [x] Test all 16 strategy maps, legacy profile defaults and invalid settings. Verify actual generator calls, preprocessing jobs, absence of all work when disabled, and cross-profile validator cache hits.
- [x] Test three rounds, per-strategy reservations, round rotation, Boundary quotas, exact-byte deduplication, bounded author repairs and isolated strategy histories.
- [x] Test GCC warning deduplication and allowlisting, ID validation and repair binding. Run both profiles in real Docker on clean, duplicate-condition and invalid source.
- [x] Test generated inputs at the byte cap and one byte over, syntax and input failures, invalid UTF-8 handling, seeded generation, deadlines, duplicates and exact large-input export.
- [x] Test one dispatch per accepted input, an interruption at the second dispatch, optional stages, empty and singleton pools, invalid judge replies and provider failure.
- [x] Test the three-candidate middle selection through CLI and collector, with original hypothesis, stdout and per-attempt execution count.
- [x] Reconstruct a fragmented sanitized model exchange. Verify an ingestion failure retains local evidence.
- [x] Rebuild the work-server sandbox. All 75 tests passed with `V2_DOCKER_TESTS=1 python3 -m unittest discover -s tests -v` on 2026-11-26. Generation and judge regression tests use model doubles. The Docker cases exercise actual subprocesses, limits and bytes.
- [x] Run the final profile on `acceptance/distance-on-a-line` with Qwen and private Langfuse. Run `716f86d406fb450bb501156321ae8d13` completed 3 rounds, 11 unique inputs, 11 submission jobs and 11 executions. Two diagnostic builds found no applicable warnings. Three Python jobs and one judge call completed. The judge selected Boundary attempt `c0005` from all 11 IDs. Status `semantic_unknown`. Langfuse acknowledged 116 ingestion events. Its authenticated trace API returned the same 115 observation IDs as the local journal and the selected attempt's parent generation. [Selected input and observed output](../../../acceptance/README.md)

## Validator construction and independent verification

- [x] Test that the builder-only experiment repairs and rejects failed deterministic checks, verifies zero reviewer calls, and isolates artifacts from the reviewed cache.

- [x] Separate validator response retries from code revisions. Verify truncation, duplicate keys, strict findings, disabled retries, token usage and retained role history.
- [x] Compile the current module, execute applicable deterministic checks, then review the same code. Verify that execution mismatches block acceptance and obsolete cache keys miss.
- [x] Exercise numeric, Unicode and line-sensitive formats, including the full original bytes beyond 64 KiB.
- [x] Compare a malformed review followed by recovery with a first-time success under identical generator and judge responses, across all four strategies and through export.
- [x] Run the validator-only entry point against the 11 historical failures and an independent scorer. Record the smoke separately from both full budget settings.
- [x] Run the complete 100-test Linux suite with Docker and confirm the source manifest. [Test protocol](../../../reports/validator-stability-20261126T151233Z/docker-suite.json)
- [x] Evaluate both code repair budgets on all 50 tasks with independent held-out controls. Both roles passed the positives for 35/50 tasks with three repairs and 32/50 with two. [Paired results and limits](../../../reports/validator-stability-20261126T151233Z/REPORT.md)

## Generator response handling and input/output names

- [x] Check all four generator examples in outgoing requests against the local parser and the hypothesis length in the sent schema.
- [x] Reproduce an overlong Boundary hypothesis after an accepted Logic candidate. The next enabled strategy runs, both IDs reach the judge, and the earlier input is exported byte-for-byte. Check malformed-only, rejected-only and invalid judge selection dispositions.
- [x] Check the new collector fields, sandbox streams and legacy artifact/JSONL readers. All 117 tests passed on the work server with Docker and sandbox image `hackathon-v2-sandbox:2`.
- [x] Run the same no-review full pipeline on `abc145_f` with Qwen and Docker. Batch `/root/hackathon_experiments/generator-contract-smoke-29aac59a4d93`, run `21007a86c70e48d4aac7c967a9dd6a1c`: nine generator calls, zero malformed responses, 12 eligible inputs, one judge selection and a delivered trace. The exported `c0002` was `1 0\n5\n`; the reference printed 5 and the submission printed 1152921504606846976.
- [ ] Measure the new format-error rate, export rate and confirmed results across all 50 pairs in a fresh batch.

## Execution reuse, warning selection and round feedback

- [x] Complete all 123 tests with Docker, including the six screenshot warning classes. Live Qwen run `03c288aa316e4b75a36d2d6d4f5377d7` received two usable feedback comments with fixed validators and delivered 33 trace events. [Docker suite](../../../reports/pipeline-20261127-42ef542f/screenshot-suite.log) · [Live evidence](../../../reports/pipeline-20261127-42ef542f/live.json)

- [x] Inspect Docker memory for statement limits of 256, 976, 1024 and 4096 MiB and a missing limit. Replay the archived `arc100_d` input through both collectors. Both programs returned 2 with 2 s and 1024 MiB, including the single-call baseline.
- [x] Replay both archived GCC profiles for all 50 tasks. Preserve 38 unique source findings and expose 23 defined-logic diagnostics in five tasks. Check `arc069_d` against both raw streams. Verify the signed-comparison fixture end to end, its diagnostic binding and the clean-source skip.
- [x] Verify one ordinary build and three isolated executions, a rejected first draft, shared compiler evidence on success and failure, independent reference builds and simultaneous task runs.
- [x] Inspect actual model requests for a frozen two-round snapshot, exact stdout, status, elapsed time and a candidate-bound judge comment. Cover missing and malformed comments, stream truncation, payload bounds and one final selection. [Measurements and reproduction](../../../reports/pipeline-20261127-42ef542f/REPORT.md)

## Knowledge-guided generator V1

- [x] Validate and index the real schema-v1 snapshot locally, filter by source and target provenance, and preserve linked evidence in bounded bundles.
- [x] Add lazy profiling, stateless generation, bounded per-call quota, origin tracking and repair through the ordinary selection path. Verify disabled legacy profiles, strict skips and mixed operation.
- [x] Freeze independent query labels and compare tags, BM25 and hybrid on the same 22 profiles. Record retrieval results, example failures and split evidence. [Diagnostics](../../../reports/knowledge-generator-v1/REPORT.md)

## LLM launch profiles

- [x] Check help for both launchers and both collection modes. Run both collectors on an empty manifest with an explicit override of the legacy profile. Check both explicit OpenRouter choices in the full CLI with generation disabled.
- [x] Use the genuine pre-update configuration in a live baseline invocation. OpenRouter Qwen 3.6 run `fc8aec9f1ec34fe9841e92bb5bc6deec` and default Coder Next run `1acf9bdc80ee437cb91c3967a2b7a27f` each returned one locally validated candidate with the strict generator schema through the SSH tunnel. Both traces were delivered. Reports and journals recorded the chosen pair and passed a check for the OpenRouter credential. [Verification record](../../../reports/llm-profiles-1795811471177/verified.json)
- [x] Reopen a validator cache entry written on the server before deployment. The legacy configuration hit the same artifact with zero model calls. Hashing the same identity with each of the three provider/model pairs gave three distinct keys.
- [x] Pass all 126 tests on the work server with `V2_DOCKER_TESTS=1 python3 -m unittest discover -s tests -v`. The server log is `/root/hackathon_experiments/llm-profiles-1795811471177/final-regression.log`.
- [x] Verify the GitHub integration with the knowledge-guided strategy enabled in the test suite. All 147 tests passed with Docker. Both launchers and their collection modes displayed the three profiles, and the validator fingerprint matched the previous main revision. Server log: `/root/hackathon_experiments/llm-publication-1795812412121/regression.log`.

## Python submissions

- [x] Select Python by filename, skip GCC diagnostics, and verify bytecode reuse and syntax failures in Docker.

- [x] Build and verify the TrickyBugs-only research profile with all 2,219 cases, source-linked hypothesis cards and target exclusions. [Verification](../../../reports/trickybugs-only/REPORT.md)

- [x] Present the ten highest-ranked Knowledge cards together in each generation request and verify selection of the tenth card through the pipeline.

## Role-local execution and reference comparison

- [x] Verify 18 and 12 addressed exchanges for three-round and two-round profiles with six applicable strategies, including an actual second-round request.
- [x] Verify role isolation, overlapping execution, recovery after a program timeout and reference execution by the judge in the Linux Docker acceptance.
- [x] Verify five distinct grouped targets, original input bytes and differential peer provenance; run all 156 regression tests with the matching Linux image.
- [x] Record live model results and independent control runs separately in the [Problems50 report](../../../reports/problems50-openrouter-coder-next-20261128T071512Z/REPORT.md).

## Problem corpus, input series and independent verification

- [x] Persist exact input bytes and all hypothesis events with compatible problem identity and target-specific evidence.
- [x] Replay confirmed inputs, other saved inputs and pending recipes before generator or profiler calls. Verify restart, exhaustion and matches that fail on another target.
- [x] Exercise seeded input series, generator revision, selection by saved ID and one screening execution per digest across concurrent strategies.
- [x] Repeat enabled checks and both programs independently, preserve mismatches that disappear as unconfirmed and verify conditional confirmation in the grouped Docker fixture.
