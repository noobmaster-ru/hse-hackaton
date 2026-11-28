# TrickyBugs research snapshot

The snapshot covers all 2,219 submissions from the TrickyBugs checkpoint, representing 229 AtCoder problems and 3,479 source-linked tests counted with repeated links. The original checkpoint already excludes the project holdouts. Each submission retains its original source and test identities, input hashes, reference relationship and evidence status. The accompanying profile activates the five generation strategies and selects this snapshot. The model sees derived observations and constructions for the current task.

## Run

From the project root on a configured Linux work server:

```sh
docker build -t hackathon-v2-sandbox:trickybugs-2219 sandbox
sh run.sh statement.txt submission.cpp --config profile-trickybugs.json
```

Python submissions use the same command with a .py source. For a collector experiment, select the full-knowledge or knowledge-hybrid arm with --knowledge-path "$PWD/knowledge_trickybugs". Strict split mode requires a pre-extraction holdout match. The snapshot is research_only.

## Evidence and retrieval

27 curated constructions cover 29 cases. For the other 2,190 cases the builder groups observations by historical problem and construction, producing 365 hypothesis cards across 17 construction families. Each links to one or more individual submissions. Families can recur across problems. Recipe counts measure coverage of hypotheses. Root-cause status stays unknown for the 2,190 cases.

The extractor verifies each source and mapped input against the checkpoint hashes. It records token and line counts for each input, lexical operation labels for the submitted code, and topic keywords for the statement. For same-submission fixes it also checks the fixed source hash and identifies operator substitutions and token categories touched in small edits. The generator receives a summary for the smallest linked input. A recorded property, such as a zero in an archive test, only motivates a new test if that value is legal and changes an observable computation in the current task.

In hybrid and BM25 modes, a group's text score is the greater of its normalized pattern score and 0.85 times its best eligible case score. Ranking prioritizes a distinct construction family before presenting repeats. The generator sees the top ten ranked cards together in every round and selects applicable examples. Earlier attempts provide feedback for subsequent rounds. Source attribution, target exclusions and request-size limits use the pipeline's standard checks.

## Rebuild

Run feature extraction where the expanded original TrickyBugs release is available. RELEASE contains the problems directory and CHECKOUT contains the full project. The case inventory comes from the single-source checkpoint. The packager reads the pinned TrickyBugs checkpoint directly, including its pre-merge curated patterns.

```sh
cd "$CHECKOUT"
unzip -p experiments/knowledge/checkpoints/tricky.zip tricky/cases.jsonl > /tmp/tricky-cases.jsonl
python3 experiments/knowledge/tricky_features.py "$RELEASE" /tmp/tricky-cases.jsonl > /tmp/tricky-features.jsonl
python3 -m experiments.knowledge.build_tricky /tmp/tricky-features.jsonl /tmp/tricky-snapshot
cmp knowledge_trickybugs/manifest.json /tmp/tricky-snapshot/manifest.json
python3 -m unittest discover -s tests -p 'test_trickybugs_snapshot.py' -v
```

Use a fresh output directory. The manifest authenticates every runtime payload, and the loader pins this research release. A changed feature vocabulary or transfer template produces a different manifest and requires a new release identity.

[Replay sample and verification](../reports/trickybugs-only/REPORT.md)
