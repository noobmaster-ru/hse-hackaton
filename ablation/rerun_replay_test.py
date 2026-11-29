import json
from pathlib import Path
import tempfile
import unittest

from rerun_replay import audit_arm, checked_sources, digest, OfflineEvaluator, primary, write


class MockEvaluator:
    task = "abc164_b"
    raw = {"statement":b"task","submission":b"code","reference":b"correct"}
    def evaluate(self, data, meta, cfg, blocked):
        return "parse_error" if data is None else "semantic_match"


class ReplayTests(unittest.TestCase):
    def test_incremental_direct_with_parse_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "direct_multi"
            write(folder/"effective.json", {"config":{}})
            write(folder/"proposals/001.json",{"stdin":None})
            audit_arm(folder, MockEvaluator(), set(), False)
            out = json.loads((folder/"audit.json").read_bytes())
            self.assertEqual(out["status"], "partial")
            self.assertEqual(out["outcomes"], {"1":"parse_error"})
            write(folder/"proposals/002.json",{"stdin":"2 1 2 1\n"})
            write(folder/"run.json",{"finished_at":1, "chosen":"2"})
            audit_arm(folder, MockEvaluator(), set(), False)
            out = json.loads((folder/"audit.json").read_bytes())
            self.assertEqual((out["status"],out["chosen"]), ("complete","2"))
            self.assertEqual(out["outcomes"]["2"], "semantic_match")

    def test_search_inadmissible_and_nonwa_are_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            case = folder/"search/observations/case-0001"
            write(case/"origin.json", {"sha256":digest(b"1"),"call_origin":{"call_id":3}})
            (case/"input.txt").write_bytes(b"1")
            for role, status in [("reference","success"),("submission","time_limit")]:
                write(case/role/"execution.json",{"status":status})
            write(folder/"search/inadmissible/00001.json", {"stdin":"!","origin":{"call_id":1}})
            inputs = list(primary(folder,False))
            self.assertEqual(len(inputs), 2)
            self.assertTrue(inputs[0][2]["skip_nonwa"])
            self.assertEqual(inputs[1][2]["provenance"], "domain_rejected")
            replay = object.__new__(OfflineEvaluator)
            self.assertEqual(replay.evaluate(b"1", inputs[0][2], {}, set()), "execution_unconfirmed")
            self.assertEqual(replay.evaluate(b"1", {}, {}, {digest(b"1")}), "execution_unconfirmed")

    def test_direct_nonwa_is_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "direct_multi"
            write(folder/"proposals/001.json", {"stdin":"1","local_status":"non_wa_unconfirmed"})
            key, data, meta = next(primary(folder,True))
            self.assertEqual((key,data,meta["skip_nonwa"]), ("1",b"1",True))
            replay = object.__new__(OfflineEvaluator)
            self.assertEqual(replay.evaluate(data,meta,{},set()), "execution_unconfirmed")

    def test_source_hash_before_execution(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d/"statement.txt").write_text("changed")
            row = {"task":"abc164_b","paths":{"statement":"statement.txt"},"sha256":{"statement":"old"}}
            with self.assertRaisesRegex(ValueError,"source hash mismatch"):
                checked_sources(d,row)


if __name__ == "__main__":
    unittest.main()
