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

#### Scenario: An input validator is reviewed or invoked on a candidate
- **WHEN** the system evaluates a labeled input fixture or checks proposed stdin
- **THEN** call the same `validate_input(stdin)` entry point in a sandbox supplied with stdin and validator source. The input fixture schema SHALL reject a `stdout` field.

#### Scenario: Evaluator disagreement
- **WHEN** a labeled fixture fails or the evaluator requests a repair
- **THEN** retain the fixture, observed result and clause, rebuild within budget, and recheck all retained fixtures. Exhaustion terminates before generation.

#### Scenario: An evaluator corrects a prior fixture label
- **WHEN** a later review supplies one expectation for the exact streams of a retained fixture
- **THEN** replace the prior label for those streams and run the fixture once per round.

#### Scenario: An evaluator submits two opposite labels for identical streams
- **WHEN** one review supplies conflicting expectations for the same input fixture bytes or the same pair of output fixture streams
- **THEN** suspend that fixture, ask the evaluator to resolve its label and block acceptance until a later review labels those streams consistently. Exhaustion gives `validator_failure`.

#### Scenario: Missing evidence
- **WHEN** a check is disabled or a provider, parser, validator or tracer fails
- **THEN** record a skipped stage or a typed failure and derive verdicts only from completed checks.

### Requirement: Structured model responses
The system SHALL request a strict JSON Schema for each operation and independently validate the decoded object against the operation's contract.

#### Scenario: A single complete JSON object has surrounding text
- **WHEN** a completed reply contains one top-level object with optional surrounding prose, Markdown fences or a legacy end marker
- **THEN** extract the object, preserve its decoded field values, and pass it onward only if it meets the contract. Preserve the raw response in the trace and keep only the extracted JSON in retained model history.

#### Scenario: A model response cannot supply a valid object
- **WHEN** a reply contains multiple objects, is truncated, or violates the operation's JSON contract
- **THEN** record `malformed_response` and stop before using the response's fields.

### Requirement: Validator syntax before review
The system SHALL compile each newly constructed validator using the fixture sandbox's Python interpreter before sending it for review or running fixtures. Syntax checking SHALL leave the module unexecuted.

#### Scenario: Python reports a standalone closing brace at the end of the module
- **WHEN** the syntax error identifies an unmatched `}` on the final nonblank line and that line contains only the brace and whitespace
- **THEN** remove that line and compile again. If compilation succeeds, send the repaired source to review without spending a model repair attempt.

#### Scenario: A syntax error requires the builder
- **WHEN** the validator still fails to compile and a repair attempt remains
- **THEN** send the compiler diagnostic and one copy of the previous module to the builder. Compile the replacement before review or fixture execution.

#### Scenario: Syntax repairs are exhausted
- **WHEN** the final allowed version still fails to compile
- **THEN** record `validator_failure` with the syntax diagnostic and stop before candidate generation.
