## ADDED Requirements

### Requirement: One bounded and attributable proposal
The system SHALL run three separately prompted roles using qwen/qwen3.6-27b and explicit application-owned dispatch. It SHALL snapshot configuration, enforce bounded repairs and keep secret-free local evidence even when tracing fails.

#### Scenario: A legal proposal produces well-formed stdout
- **WHEN** the submission exits normally and its stdout passes the structural validator
- **THEN** export exact stdin and stdout, one execution, priority 1 and semantic_unknown.

#### Scenario: Input remains invalid or is absent
- **WHEN** input repairs are exhausted or the generator returns no candidate
- **THEN** record input_rejected or no_candidate, zero execution and no final answer file.

#### Scenario: Repair before first execution
- **WHEN** a rejected draft is replaced with a passing draft
- **THEN** log both drafts, execute once and export only the accepted draft.

#### Scenario: Structural rejection
- **WHEN** normal stdout violates an explicit format rule
- **THEN** retain the raw stream, rule and structural_failure.

#### Scenario: Sandbox failures
- **WHEN** compile, infrastructure, interruption, resource or runtime failure occurs
- **THEN** preserve the phase, limits and evidence and never replay the program.

#### Scenario: Separate validator evidence and persistent reuse
- **WHEN** two processes receive the same statement and different sources
- **THEN** reuse accepted validators using their versioned identity, generate anew, and exclude all submission-specific data from every validator model request.

#### Scenario: Evaluator disagreement
- **WHEN** a labeled fixture fails or the evaluator requests a repair
- **THEN** retain the fixture, observed result and clause, rebuild within budget, and recheck all retained fixtures. Exhaustion terminates before generation.

#### Scenario: Missing evidence
- **WHEN** a check is disabled or a provider, parser, validator or tracer fails
- **THEN** record a skipped stage or a typed failure and derive verdicts only from completed checks.
