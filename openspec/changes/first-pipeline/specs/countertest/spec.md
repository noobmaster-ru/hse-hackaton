## ADDED Requirements

### Requirement: One bounded and attributable proposal
The system SHALL isolate builder, evaluator, strategy and judge histories using the configured provider and model and explicit application-owned dispatch. It SHALL snapshot configuration, enforce bounded repairs and keep secret-free local evidence even when tracing fails.

#### Scenario: Select an LLM for a run or batch

- **WHEN** a launcher receives `--llm`
- **THEN** replace only the provider and model in the effective configuration. Otherwise use the pair from the explicit configuration or default to the shipped OpenRouter Coder Next profile. Reject unsupported pairs. Record the effective pair and preserve cache identity for matching validator settings.
- **WHEN** the selected provider is HSE and the team key file is unavailable
- **THEN** report the required file and stop before network access. Use the selected provider throughout the run.

#### Scenario: A legal proposal produces well-formed output
- **WHEN** the submission exits normally and its output passes the structural validator
- **THEN** retain exact input and output for that attempt. If selected, export its bytes and comparison verdict without replay.

#### Scenario: Input remains invalid or is absent
- **WHEN** input repairs are exhausted or the generator returns no candidate
- **THEN** record input_rejected or no_candidate, zero execution and no final answer file.

#### Scenario: Repair before first execution
- **WHEN** a rejected draft is replaced with a passing draft
- **THEN** log both drafts, execute once and export only the accepted draft.

#### Scenario: Structural rejection
- **WHEN** normal output violates an explicit format rule
- **THEN** retain the raw stream, rule and structural_failure.

#### Scenario: Python submission

- **WHEN** the submitted filename ends in `.py` (case-insensitive)
- **THEN** compile it to Python 3 bytecode once, skip GCC diagnostics, and run each accepted input with the pinned interpreter under the ordinary execution limits. Report a syntax error as a failed build with zero executions.

#### Scenario: Sandbox failures
- **WHEN** compile, infrastructure, interruption, resource or runtime failure occurs
- **THEN** preserve the phase, limits and evidence and never replay the program.

#### Scenario: Separate validator evidence and persistent reuse
- **WHEN** two processes receive the same statement and different sources
- **THEN** reuse accepted validators using their versioned identity, generate anew, and exclude all submission-specific data from every validator model request.

#### Scenario: Independent execution before review
- **WHEN** a candidate module compiles
- **THEN** run applicable published samples and deterministic format or interface controls. Input jobs receive only input. Output jobs receive both streams. Record sample provenance or `not_available`. An execution mismatch or validator crash requests a code revision, while a sandbox infrastructure failure stops the run with its own status.

#### Scenario: Reviewer finds a defect
- **WHEN** the reviewer returns a valid object containing a nonempty findings array
- **THEN** return the concrete findings to the builder using the code repair budget. An empty array after successful gates permits atomic cache publication with the actual checks and specification.

#### Scenario: Independent response budget

- **WHEN** a validator extract, build or review reply is malformed or length-limited
- **THEN** repeat that operation on the same artifacts within its response budget. Trace the failed and subsequent requests separately and retain only the successful turn in history. Exhaustion yields `malformed_response`. Generator and judge calls keep their existing single-call contracts.

#### Scenario: Optional reviewer ablation in the validator-only experiment

- **WHEN** the experiment explicitly disables the validator reviewer
- **THEN** let the builder repair compilation or deterministic check failures within the configured budgets and accept a module only after its checks pass. Record the mode and verify zero reviewer model calls. Keep its cache identity separate from reviewed modules.

#### Scenario: Numeric and text representations
- **WHEN** the statement establishes an integer-only tokenized input
- **THEN** use ASCII decimal tokens and C-locale separators and pass the original bytes to the module. On a mixed, Unicode or line-sensitive format, preserve its statement-specific representation. Offline archive examples and mutations SHALL be excluded from construction and cache identity.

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
- **THEN** record the failed physical attempt. A malformed full-pipeline generator proposal or input repair ends that call, records the reason, and continues collection with its existing candidates and budgets. A provider failure, an exhausted validator response budget or an invalid judge selection retains its terminal disposition.

#### Scenario: A malformed proposal follows an eligible candidate
- **WHEN** a subsequent generator returns invalid fields, an overlong hypothesis or an incomplete response
- **THEN** trace the strategy, round, call ID and reason, allocate no candidate slot to the failed call, continue subsequent strategies, and pass all eligible IDs to the judge. Each generator prompt SHALL show a complete example with exact field names. Direct proposals carry `input`; non-null hypotheses are a single English line of at most 400 characters.

### Requirement: Validator syntax before review
The system SHALL compile each newly constructed validator using the fixture sandbox's Python interpreter before sending it for review or running fixtures. Syntax checking SHALL leave the module unexecuted.

#### Scenario: Python reports a standalone closing brace at the end of the module
- **WHEN** the syntax error identifies an unmatched `}` on the final nonblank line and that line contains only the brace and whitespace
- **THEN** remove that line and compile again. If compilation succeeds, run the deterministic checks on the repaired source before review, within the same code revision.

#### Scenario: A syntax error requires the builder
- **WHEN** the validator still fails to compile and a repair attempt remains
- **THEN** send the compiler diagnostic and one copy of the previous module to the builder. Compile the replacement before review or fixture execution.

#### Scenario: Syntax repairs are exhausted
- **WHEN** the final allowed version still fails to compile
- **THEN** record `validator_failure` with the syntax diagnostic and stop before candidate generation.

### Requirement: Bounded multi-strategy search and evidence-based selection

A run SHALL prepare only enabled validators. Each switch defaults to false. Execution SHALL proceed with either or both checks skipped. The report SHALL record input acceptance only after an actual enabled input check accepts.

#### Scenario: Role-local decisions

- **WHEN** a strategy proposes a legal input for its hypothesis
- **THEN** its controller SHALL run the target in the role's isolated container and return the captured output, disposition and timing before the next decision. The per-round local attempt budget defaults to two. The role MAY abstain. All generator requests SHALL include the statement, labeled target and available reference. Knowledge requests follow the same contract.

#### Scenario: Isolation and limits

- **WHEN** two strategies request execution
- **THEN** allow overlap, allocate one lazy container per role and target, and retain each identity through subsequent requests. The judge owns a separate container. Enforce the statement memory and time limit for each program, using profile values when absent. Record the source. Time expiration terminates that invocation and allows subsequent jobs. Compile, Docker and provider deadlines have independent dispositions. Clean up owned containers on exit.

#### Scenario: Role eligibility

- **WHEN** all strategies are disabled
- **THEN** return no_candidate before model or sandbox work.
- **WHEN** Compiler-guided has no eligible C++ diagnostic, Knowledge has no applicable bundle, or Differential lacks peers or a reference
- **THEN** record its skip reason and use the remaining strategies to compute the expected exchanges.

#### Scenario: Addressed exchanges and comparison

- **WHEN** six strategies run for three rounds
- **THEN** record 18 addressed replies and one separate selection on a nonempty pool. Two rounds yield 12 replies. Preserve early differences, empty submissions, duplicate ancestry and each role's execution budget independently. Each subsequent request receives its own previous reply and the observations it describes.
- **WHEN** the judge checks a proposed candidate
- **THEN** bind both observations to identical input bytes. Record IDs, hypothesis, output excerpts, first comparison difference, limits and termination details. Keep reference, infrastructure and target failures distinct. Leave ambiguous answers unresolved without a sufficient comparison rule.

#### Scenario: Comparing five implementations

- **WHEN** five entries share a problem and identify distinct targets
- **THEN** run ordinary selection five times. Differential receives the four named peers, target and reference. It may execute peer and target programs and restricted input-construction helpers. Only the judge executes the reference. A peer-only difference supplies no confirmation against the target.

#### Scenario: Final selection

- **WHEN** search completes with eligible drafts
- **THEN** call the judge once on the confirmed subset when available or the eligible pool otherwise. Export only the selected draft's bytes and streams. Report its observed comparison and degree of confirmation separately. For rejected-only or empty pools record the disposition without exporting a candidate.

### Requirement: Optional knowledge-guided generation

The system SHALL support a disabled-by-default strategy that retrieves transferable algorithmic error mechanisms from an approved local snapshot. Each run SHALL use a single immutable snapshot identity, separate search state and per-role budgets.

#### Scenario: Disabled or unavailable knowledge

- **WHEN** Knowledge is disabled or absent from a legacy profile
- **THEN** perform zero snapshot reads or profiling calls.
- **WHEN** an enabled strategy encounters an empty, ineligible or corrupt snapshot
- **THEN** record the skip reason and allow other enabled strategies to proceed.

#### Scenario: Ranked mechanism and bound repair

- **WHEN** a run allocates its first Knowledge slot
- **THEN** profile the target once, rank eligible patterns with local tag coverage and BM25, select only explicitly linked eligible cases and recipes, and send the top ten eligible cards together by default, subject to availability and the byte budget. Each subsequent Knowledge call presents the same cards and the model selects the applicable example for each proposed input. An invalid profile falls back to lexical retrieval.
- **WHEN** a generator supplies an input
- **THEN** validate quota and binding against IDs in that request, register it through ordinary exact-byte deduplication, validators, execution and selection, and keep a replacement tied to its original mechanism.

#### Scenario: Split and evidence

- **WHEN** target provenance overlaps a historical case
- **THEN** exclude the case and contaminated aggregate patterns and recipes before constructing any bundle. Strict benchmark mode requires evidence of pre-extraction exclusion. Preserve evidence status and keep unpublished benchmark witnesses outside inference and supply only current-run reference observations as feedback.

### Requirement: TrickyBugs-only research retrieval

The TrickyBugs research profile SHALL index all 2,219 historical cases in its pinned snapshot, apply target exclusions before scoring, and retain source attribution and root-cause status when a construction is inferred from archive features.

#### Scenario: Source-linked test without a curated mechanism

- **WHEN** an eligible historical case matches the current profile through derived input, code or statement features
- **THEN** the generator may receive its case-linked hypothesis, bounded observation and construction under the normal round budget
- **AND** the historical input, implementation and reference are excluded from the knowledge prompt
