import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from v2.baseline.metrics import write_summary


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def batch(root, items):
    rows = []
    for index, (status, input, ref, sub, execution) in enumerate(items, 1):
        directory = root / "cases" / f"{index:04}"
        write(directory / "case.json", {
            "index": index, "run_id": f"r{index}", "inference_status": status,
            "llm_calls": int(status != "missing_input"),
            "usage": {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5} if index == 1 else None,
            "generation_seconds": 2, "evaluation_seconds": int(input is not None),
            "evaluation_status": "no_candidate" if input is None else "evaluated",
            "candidate_sha256": hashlib.sha256(input.encode()).hexdigest() if input is not None else None,
        })
        for role in ("submission", "reference"):
            if input is None or execution.get(role) == "absent":
                continue
            write(directory / role / "report.json", execution.get(role, {
                "status": "normal", "execution_count": 1, "execute": {"exit_status": 0, "signal": 0},
            }))
        rows.append({"candidate_input": input, "reference_output": ref, "submission_output": sub})
    output = root / "observations.jsonl"
    output.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    write(root / "batch.json", {"expected_pairs": len(items), "wall_seconds": 15,
                               "observations_sha256": hashlib.sha256(output.read_bytes()).hexdigest()})


class BaselineMetricsTests(unittest.TestCase):
    def test_archived_field_names_and_review_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            batch(root, [("candidate_generated", "2", "1", "0", {})])
            raw = b'{"candidate_stdin":"2","reference_stdout":"1","submission_stdout":"0"}\n'
            (root / "observations.jsonl").write_bytes(raw)
            metadata = json.loads((root / "batch.json").read_bytes())
            write(root / "batch.json", {**metadata, "observations_sha256": hashlib.sha256(raw).hexdigest()})
            reviews = root / "reviews.json"
            write(reviews, [{"index": 1, "run_id": "r1", "stdin_sha256": hashlib.sha256(b"2").hexdigest(),
                             "verdict": "confirmed_hack", "evidence": "Both programs ran on the reviewed input."}])
            self.assertEqual(write_summary(root, reviews)["confirmed_hacks"], 1)

    def test_all_manifest_rows_unknown_usage_and_execution_categories(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items = [
                ("candidate_generated", "", "2 ", "2\n", {}),
                ("candidate_generated", "x", "", {"encoding": "base64", "data": "/w=="}, {}),
                ("provider_error", None, None, None, {}),
                ("missing_input", None, None, None, {}),
                ("candidate_generated", "y", None, "", {"reference": "absent"}),
                ("candidate_generated", "z", "", "", {"submission": {
                    "status": "local_limit", "breached_limit": "time_seconds", "execution_count": 1}}),
            ]
            batch(root, items)
            summary = write_summary(root)
            self.assertEqual(summary["processed_pairs"], 6)
            self.assertEqual(summary["candidates"], 4)
            self.assertEqual(summary["both_normal"], 2)
            self.assertEqual(summary["raw_mismatches"], 2)
            self.assertEqual(summary["observed_mismatches"], 1)
            self.assertAlmostEqual(summary["proxy_hsr"], 1 / 6)
            self.assertEqual(summary["execution_status"]["reference"]["unavailable"], 1)
            self.assertEqual(summary["execution_status"]["submission"]["local_limit.time_seconds"], 1)
            self.assertIsNone(summary["hsr"])
            self.assertIsNone(summary["confirmed_hacks"])
            self.assertEqual(summary["llm_calls"], 5)
            self.assertEqual(summary["calls_without_usage"], 4)
            self.assertEqual(summary["reported_tokens"]["prompt_tokens"], 2)
            self.assertEqual(json.loads((root / "summary.json").read_bytes()), summary)

    def test_independent_review_bound_to_exact_input_and_reference(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            batch(root, [("candidate_generated", "1\r\n", "1", "0", {}),
                         ("malformed_response", None, None, None, {})])
            review = {"index": 1, "run_id": "r1", "input_sha256": hashlib.sha256(b"1\r\n").hexdigest(),
                      "verdict": "confirmed_hack", "evidence": "Independent checker accepted input and reference only."}
            path = root / "reviews.json"
            write(path, [review])
            reviewed = write_summary(root, path)
            self.assertEqual((reviewed["hsr"], reviewed["confirmed_fraction_of_candidates"]), (0.5, 1.0))
            write(path, [{**review, "input_sha256": "other"}])
            with self.assertRaisesRegex(ValueError, "another candidate"):
                write_summary(root, path)
            write(path, [review])
            write(root / "cases/0001/reference/report.json", {"status": "compile_error", "execution_count": 0})
            with self.assertRaisesRegex(ValueError, "execution evidence"):
                write_summary(root, path)

    def test_unavailable_usage_does_not_become_zero_and_partial_review_is_a_bound(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            batch(root, [("candidate_generated", "x", "A", "B", {}), ("candidate_generated", "z", "A", "C", {})])
            sidecar = root / "cases/0001/case.json"
            record = json.loads(sidecar.read_bytes())
            record["usage"] = {"prompt_tokens": 0}
            write(sidecar, record)
            path = root / "reviews.json"
            write(path, [{"index": 1, "run_id": "r1", "input_sha256": hashlib.sha256(b"x").hexdigest(),
                          "verdict": "confirmed_hack", "evidence": "Checked against an independent specification."}])
            result = write_summary(root, path)
            self.assertEqual(result["reported_tokens"]["prompt_tokens"], 0)
            self.assertIsNone(result["reported_tokens"]["completion_tokens"])
            self.assertEqual(result["calls_missing_token_field"]["completion_tokens"], 2)
            self.assertIsNone(result["hsr"])
            self.assertEqual(result["confirmed_lower_bound"], 0.5)
