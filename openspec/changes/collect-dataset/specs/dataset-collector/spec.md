## ADDED Requirements

### Requirement: Collect one observation per manifest entry

The collector SHALL emit exactly `statement`, `candidate_input`, `hypothesis`, `reference_output` and `submission_output` for an ungrouped entry. Grouped entries also include problem_id and target_id. Preserve manifest order. It SHALL preserve the original statement, selected input, hypothesis and available output bytes. When reading a saved run it SHALL follow the recorded candidate and output artifact paths, including legacy reports.

#### Scenario: A rejected draft is repaired
- **WHEN** a later generator attempt supplies the final candidate
- **THEN** use that attempt's exact input and hypothesis, read submission output from the original run and read the judge observation for the same bytes.

#### Scenario: No final candidate
- **WHEN** the generator abstains or input checks exhaust the repair budget
- **THEN** retain the statement, emit null for all four remaining fields and skip reference execution.

#### Scenario: The programs produce different outputs
- **WHEN** both programs emit output
- **THEN** both fields contain the independent judge streams for the selected digest. The collector reads the recorded artifacts.

#### Scenario: Independent reference build and limits

- **WHEN** the judge receives a candidate
- **THEN** compile the reference using its own language and apply the same effective execution limits as the generator. Store the input digest and streams for screening and final execution. The collector uses the final observation for export.

#### Scenario: Stream representation
- **WHEN** a stream is missing, captured as zero bytes or contains invalid UTF-8
- **THEN** serialize it as null, the empty string or a tagged base64 object, respectively.

#### Scenario: Manifest order and isolation
- **WHEN** a manifest contains several entries, including duplicates
- **THEN** preserve their order, replay compatible earlier inputs on each new target and supply the reference source and current observations if generation is needed.

#### Scenario: A second manifest entry reuses a witness

- **WHEN** the first target contributed an input and the second target reproduces a failure on it after a process restart
- **THEN** emit the second target's own independently observed streams and original hypothesis, retain manifest order, and report zero new generator calls for the second run.

#### Scenario: A judge selects the middle of several attempts

- **WHEN** the selected attempt differs from the last draft
- **THEN** resolve the selected ID, verify its exact input against candidate.input, and read its original hypothesis and the final judge's output artifact and execution count. Retain all five fields and the distinction between missing, empty and binary streams. Legacy reports without selected_candidate_id use the final draft and top-level execution information.

#### Scenario: Full TrickyBugs50 experiment with validator review disabled

- **WHEN** the benchmark runs all 50 source pairs with the validator reviewer disabled
- **THEN** build fresh validators using the statements' official examples and deterministic checks, use the configured generation strategies and judge, and collect the selected input and both observed streams in manifest order.
- **AND** record the source and dataset hashes, effective configuration, pinned sandbox image and the pipeline run ID for each pair.

### Requirement: Paired knowledge experiment

The TrickyBugs experiment wrapper SHALL verify each source digest and official sample block against the declared cohort before collection. It SHALL accept the 50-pair and 250-pair cohorts and record the strategy arm, data fingerprints, split mode and sandbox image.

#### Scenario: Benchmark provenance

- **WHEN** running a knowledge arm on a known target
- **THEN** forward only public problem identity and aliases to search. Preserve the five-field observation format and read the selected judge execution through the collector. A published success rate must state the denominator, split evidence and adjudication rules.
