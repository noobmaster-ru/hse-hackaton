import json
from pathlib import Path
import tempfile
import unittest

from analyze_study import analyze, row_for


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


class SummarizeTest(unittest.TestCase):
    def test_direct_first_attempt_and_chosen_are_distinct(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            task = "agc034_a"
            folder = root / task / "direct_multi"
            calls = [{"http":200, "finished_at":i+1, "usage":{"prompt_tokens":1,"completion_tokens":1,"total_tokens":2}}
                     for i in range(3)]
            replies = ["not JSON", '{"stdin":"A"}', '{"stdin":"B"}']
            for i, reply in enumerate(replies, 1):
                put(folder / "wire" / f"{i:03}" / "response.json", {"choices":[{"message":{"content":reply}}]})
            put(folder / "result.json", {"calls": calls, "outcomes":{"1":"parse_error","2":"semantic_match","3":"accepted"},
                "chosen":"2","started_at":0,"seconds":3,"stop":"call_cap","local":None})
            manifest = root / "manifest.json"
            put(manifest, {"pairs":[{"task":task},{"task":"abc156_c"}]})
            rows, sums = analyze(root, manifest, root / "report")
            single = next(r for r in rows if r["task"] == task and r["arm"] == "direct_one")
            multi = next(r for r in rows if r["task"] == task and r["arm"] == "direct_multi")
            self.assertEqual((single["parse_errors"], single["physical_calls"], single["oracle"]), (1, 1, 0))
            self.assertEqual((multi["accepted"], multi["oracle"], multi["first_oracle_call"]), (0, 1, 3))
            self.assertEqual(sums["measured_usage"]["physical_calls"], 3)
            self.assertEqual(sums["arms"]["direct_multi"]["scheduled"]["oracle_hsr_pct"], 50)
            self.assertNotIn("stdin", (root / "report/results.csv").read_text())

    def test_agent_confirmed_only_at_verification(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            folder = root / "abc156_c/full"
            check = "verification/candidate-1/attempt-1/summary.json"
            case = folder / "search/observations/case-0001"
            put(case / "origin.json", {"call_origin":{"call_id":1}})
            (case / "input.txt").write_text("a")
            put(folder / "search.json", {"solutions":{"variant-1":{"verification":check}}})
            put(folder / "search" / check, {"verified":True,"case_id":"case-0001","origin":{"call_id":3}})
            put(folder / "result.json", {"calls":[{"http":200}]*3,"outcomes":{"case-0001":"accepted"},
                "chosen":"case-0001","started_at":0,"seconds":3,"stop":"all_locally_verified","local":True})
            row = row_for(root, "abc156_c", "full", {})
            self.assertEqual((row["first_oracle_call"],row["first_accepted_final_call"]), (1,3))
            self.assertEqual(row["audit_items"], row["saved_items"])


if __name__ == "__main__":
    unittest.main()
