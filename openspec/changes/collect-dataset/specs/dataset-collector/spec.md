## ADDED Requirements

### Requirement: Collect one observation per manifest entry

The collector SHALL emit exactly five fields per entry in manifest order and preserve the original statement, selected stdin, hypothesis and available output bytes.

#### Scenario: A rejected draft is repaired
- **WHEN** a later generator attempt supplies the final candidate
- **THEN** use that attempt's exact input and hypothesis, read submission stdout from the original run and execute the reference on the same bytes.

#### Scenario: No final candidate
- **WHEN** the generator abstains or input checks exhaust the repair budget
- **THEN** retain the statement, emit null for all four remaining fields and skip reference execution.

#### Scenario: The programs produce different outputs
- **WHEN** both programs emit stdout
- **THEN** the reference field contains its own sandbox output and the submission field contains the original pipeline output, with at most one execution for that input. Selection never dispatches the winning input a second time.

#### Scenario: Missing, empty and binary outputs
- **WHEN** a stream is missing, captured as zero bytes or contains invalid UTF-8
- **THEN** serialize it as null, the empty string or a tagged base64 object, respectively.

#### Scenario: Manifest order and isolation
- **WHEN** a manifest contains several entries, including duplicates
- **THEN** preserve their order, run each entry independently and keep reference data outside the generation pipeline.

#### Scenario: A judge selects the middle of several attempts

- **WHEN** the selected attempt differs from the last draft
- **THEN** resolve the selected ID, verify its exact stdin against candidate.stdin, and read its original hypothesis, stdout artifact and own execution count. Retain all five fields and the distinction between missing, empty and binary streams. Legacy reports without selected_candidate_id use the final draft and top-level execution information.

#### Scenario: Benchmark the full main-branch agent with validator review disabled

- **WHEN** the full TrickyBugs50 runner operates in a new experiment directory
- **THEN** it shall use the published statement examples as fixtures for the existing validation procedure, require their execution and issue zero validator reviewer model calls.
- **AND** the usual configured generation, selection, submission and offline reference stages shall operate on their original inputs and preserve the ordered collector export.
