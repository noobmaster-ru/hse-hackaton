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
- **THEN** retain exact input and output for that attempt. If selected, export its bytes and semantic_unknown without replay.

#### Scenario: Input remains invalid or is absent
- **WHEN** input repairs are exhausted or the generator returns no candidate
- **THEN** record input_rejected or no_candidate, zero execution and no final answer file.

#### Scenario: Repair before first execution
- **WHEN** a rejected draft is replaced with a passing draft
- **THEN** log both drafts, execute once and export only the accepted draft.

#### Scenario: Structural rejection
- **WHEN** normal output violates an explicit format rule
- **THEN** retain the raw stream, rule and structural_failure.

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

A run SHALL prepare enabled validators once, then use the effective generation profile. The default enables Logic, Boundary, Compiler-guided and Stress with three rounds and twelve unique inputs. A missing generation section uses Logic and Boundary. A legacy two-flag map keeps both settings and disables the new strategies. Unknown names, nonboolean switches and nonpositive or noninteger budgets fail config validation.

#### Scenario: All strategies disabled

- **WHEN** all four generation strategies are disabled
- **THEN** return `no_candidate` with `all_strategies_disabled` before any model or sandbox jobs. Write the report, journal and trace delivery result.

#### Scenario: Budgeted rounds

- **WHEN** the orchestrator starts a search round with unique input slots remaining
- **THEN** each round SHALL reserve one slot for each available strategy within its quota, rotating when there are too few slots. Compute quota by ceiling division of remaining unique slots by remaining rounds. Original proposals precede repairs. Boundary may use up to three slots per call. Each repair uses the originating strategy, its rule and its remaining repair budget. Every strategy receives the same previous-round snapshot and its own private conversation. A duplicate links to the first exact-byte match and skips all validation and dispatch. Empty rounds count.

#### Scenario: Optional preprocessing

- **WHEN** Compiler-guided or Stress is enabled
- **THEN** collect both GCC profiles once per source, preserve raw output and merge source warnings with locations, notes, contributing profiles and stable IDs. Supply only defined branch/value warning classes to generators. Retain other source findings for review. Without an applicable warning, skip compiler-guided generation. Preserve source compile errors, diagnostic resource limits and infrastructure errors separately. A compiler-guided repair SHALL keep the diagnostic binding. Materialize each Stress script using the pinned sandbox with a distinct generated-input limit. Record generator code, image, streams and outcome. A failed script supplies no candidate. A Docker failure terminates the pipeline.

#### Scenario: Feedback after each completed round

- **WHEN** any generation round completes, including an empty or final round
- **THEN** a separately traced judge operation SHALL receive the statement, source and bounded records from that round. Its short comment cites supplied IDs when available. Each next-round strategy and repair receives the same frozen prior records and successful comments. Start round one empty. Missing or malformed feedback leaves the observations and eligible pool available. Report omissions when the serialized feedback exceeds 32 KiB.

#### Scenario: One ordinary build for several eligible attempts

- **WHEN** the first input passes the required gate with execution enabled
- **THEN** compile the submission once for this run, retain compiler evidence, and use the successful immutable binary in a fresh isolated container for each attempt. A failed build supplies its evidence to the final judge and starts zero program executions. Each execution records its build ID, binary digest and Docker-inspected memory. Count ordinary builds, diagnostic builds, executions, feedback calls and final selections separately.

#### Scenario: Final candidate selection

- **WHEN** the orchestrator evaluates the pool for selection
- **THEN** the judge SHALL receive every eligible candidate, its original hypothesis, exact input or generated representation, input disposition, observed compiler/program streams and structural check. For Stress over 4096 bytes use exact generator code, SHA-256, length and the first and last 512 bytes. A validated judge ID selects a single attempt. A missing required gate keeps the candidate unexecuted. A rejected input is ineligible. A nonempty pool requires exactly one final selection call, including a singleton. Invalid selection gives malformed_response. Empty pools distinguish no proposals from only rejected proposals.

#### Scenario: Interrupted search or model failure

- **WHEN** a search attempt is dispatched or an operational failure interrupts the search
- **THEN** each attempt SHALL have a separate dispatch marker and checkpoint. Preserve exact per-attempt counts and completed observations, including an unknown count when execution is uncertain. Operational errors terminate with the CLI failure code and preserve accumulated evidence. Link generation calls, rounds, candidate IDs, checks, selection and export in one private trace. Large sanitized events SHALL be reassemblable from ordered parts.

### Requirement: Optional knowledge-guided generation

The system SHALL support a disabled-by-default strategy that retrieves transferable algorithmic error mechanisms from an approved local snapshot. Each run SHALL use a single immutable snapshot identity, separate search state and the shared candidate budget.

#### Scenario: Disabled or unavailable knowledge

- **WHEN** Knowledge is disabled or absent from a legacy profile
- **THEN** preserve the original generator sequence, model requests and quotas and perform zero snapshot reads or profiling calls.
- **WHEN** an enabled strategy encounters an empty, ineligible or corrupt snapshot
- **THEN** record the skip reason and allow other enabled strategies to proceed.

#### Scenario: Ranked mechanism and bound repair

- **WHEN** a run allocates its first Knowledge slot
- **THEN** profile the target once, rank eligible patterns with local tag coverage and BM25, select only explicitly linked eligible cases and recipes, and send a bounded bundle to the generator. An invalid profile falls back to lexical retrieval.
- **WHEN** a generator supplies an input
- **THEN** validate quota and binding against IDs in that request, register it through ordinary exact-byte deduplication, validators, execution and selection, and keep a replacement tied to its original mechanism.

#### Scenario: Split and evidence

- **WHEN** target provenance overlaps a historical case
- **THEN** exclude the case and contaminated aggregate patterns and recipes before constructing any bundle. Strict benchmark mode requires evidence of pre-extraction exclusion. Preserve evidence status and keep offline references, unpublished target witnesses and evaluating outputs outside inference.
