## ADDED Requirements

### Requirement: Single generator attempt per available pair

The single-pair and batch commands SHALL resolve `--llm`, `--config` and the shipped default using the full pipeline's profile selection and transport.

The baseline SHALL create a fresh Logic Generator conversation and attempt one completion on the problem statement and submitted solution when both inputs are available. It SHALL preserve the response disposition and exact candidate bytes before offline evaluation.

#### Scenario: An attempt fails

- **WHEN** the response is malformed, truncated, or the provider fails
- **THEN** record the failure, retain its private trace and end inference for the pair.

#### Scenario: A candidate contains trailing spaces or CRLF

- **WHEN** a parsed generator response contains those bytes
- **THEN** write those exact bytes to the candidate artifact and execute only in subsequent offline evaluation.

### Requirement: Independent archived evidence for each comparison

The evaluator SHALL preserve manifest order and all pairs in five-field observations. It SHALL select Python 3 or GNU C++17 independently for each source using the same filename rule as the full pipeline, use a separate job for each source on the same saved input, retain per-program evidence, and separate raw differences, token differences and independently verified failures.

#### Scenario: Resource limits for both programs

- **WHEN** the baseline evaluates its saved input
- **THEN** read explicit labeled limits without model inference. Apply the same limits to the separate submission and reference builds and their isolated executions. The inspected container memory uses the smaller of the supplied statement limit and configured ceiling, defaulting to the ceiling when absent.

#### Scenario: A missing reference or failed job

- **WHEN** a reference is missing or one job fails
- **THEN** preserve available output from the other and record the unavailable comparison.

#### Scenario: Recompute the result

- **WHEN** a completed batch is scored again
- **THEN** use saved observations, dispositions and any input-bound adjudications, without invoking the provider or sandbox.
