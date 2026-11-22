# CodeContests+ 1x pilot data

`manifest.json` identifies 50 tasks, row numbers and SHA-256 hashes of the reference, selected submissions, validator, checker, and complete packed record. The dataset publishes C++ source and language without submission IDs. Each source hash is computed over the original UTF-8 text, preserving line endings. Use the task ID together with the hash to identify a submission.

`pilot-1x.zip` contains the original 1x inputs and outputs, statement, task limits, original judging and generation code, one held-out correct reference, two labeled correct solutions and two labeled incorrect solutions per task. `iter_bundle()` verifies all records against the manifest as they are read. Consume the full iterator for a complete integrity check. Importing or loading data never executes C++ or runs a benchmark.

```python
from data_pilot.loader import iter_bundle

for task in iter_bundle():
    print(task["source"], task["id"], len(task["tests"]))
```

Selection uses eligible rows in order from shard 0 of 20. It excludes a whole problem if it lacks judging sources, enough distinct labeled C++ programs or stored tests, or if any stored input or output exceeds 256 KiB in UTF-8. The pilot estimates performance for this bounded cohort. No scores, generated inputs or baseline verdicts inform selection. All supplied checkers, including special checkers, retain their original source. The generator command text is metadata and must never be passed to a host shell. The supplied memory limit is in MiB and the time limit in milliseconds.

To regenerate from the pinned Parquet file on Linux with Python 3.10+ and PyArrow 20.0.0:

```sh
curl -fL --retry 3 -o shard.parquet https://huggingface.co/datasets/ByteDance-Seed/Code-Contests-Plus/resolve/96c850540fade31d384a25766461e0da6b08f5fc/ccplus_1x/part-00000-of-00020.parquet
python -m data_pilot.loader shard.parquet manifest.json --bundle pilot-1x.zip
```

The builder verifies the complete shard hash before reading row groups and checks that the selection contains exactly 50 unique tasks. PyArrow is only needed to read the source Parquet file. The compact archive uses the Python standard library.

## Custom JSON

`load_custom(path)` reads one UTF-8 object. Provide `id`, `description`, `reference` and `validator` as strings, plus a nonempty `tests` array of objects with `input` and `output` strings. Supply C++ source inline. Set `checker` to the testlib checker source for a special judge or to null for token comparison. Optional fields include `standard` (default `c++17`), `time_limit_ms` (2000), `memory_limit_mb` (256) and `correct` / `incorrect` arrays of objects with `code` and optional `id`. Each submission must have a distinct source, including the reference.

## Metrics

`metrics.summarize(solutions, inputs)` reports paired micro-averages over solutions with terminal verdicts for both suites. Positive means labeled correct. TPR counts accepted correct solutions; TNR counts rejected incorrect solutions. HSR counts distinct targeted submissions with at least one reproduced failure on a valid input accepted by the reference, divided by attempted baseline-passing incorrect targets. The report also includes hits over all eligible targets, coverage, unavailable verdicts and input-validation coverage. Zero denominators produce JSON null rates. Each generated input occurrence contributes once to validation counts, including duplicate inputs. Infrastructure failures remain visible in the counts and are excluded from valid/invalid fractions.

Source data by ByteDance-Seed, licensed under CC BY 4.0. The pilot changes the packaging, selects a subset of records and sources, renames fields and adds content hashes. [Dataset and citation](https://huggingface.co/datasets/ByteDance-Seed/Code-Contests-Plus/tree/96c850540fade31d384a25766461e0da6b08f5fc) · [License](https://creativecommons.org/licenses/by/4.0/) · [Evaluation definitions](https://aclanthology.org/2025.findings-emnlp.299/)
