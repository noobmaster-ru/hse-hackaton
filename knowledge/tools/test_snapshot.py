"""Local regression fixtures and a disk-only graph traversal."""
import unittest
from pathlib import Path

from build import ROOT, canonical_aliases, load, merge_cases, rows, verified
from openr1 import signature, tokens
from schema import SUBMISSION
from validate import safe_path, schema_check


def minimal(cid, origin, problem="codeforces:11/A"):
    return {"id":cid,"problem":{"canonical_id":problem},"submission":{"id":"429","sha256":None},
            "reference":{"relation":"missing"},"bug":{"root_cause_status":"unknown"},"counterexamples":[],
            "pattern_ids":[],"recipe_ids":[],"evidence_status":"verdict_only",
            "provenance":[{"source_id":origin,"record_locator":"x.json#/1"}]}


class SnapshotTests(unittest.TestCase):
    def test_alias_merge_is_order_independent(self):
        a=minimal("C-one","openr1")
        b=minimal("C-two","codehacks","codeforces:12/A")
        mapping=canonical_aliases({"aliases":{"11/A":["11/A","12/A"]}})
        joined=merge_cases([a,b],mapping)
        self.assertEqual(joined,merge_cases([b,a],mapping))
        self.assertEqual(len(joined[0]),1)
        self.assertEqual(joined[1],{"C-two":"C-one"})
        self.assertEqual(len(joined[0]["C-one"]["provenance"]),2)

    def test_distinct_problems_and_conflicting_code_stay_distinct(self):
        a=minimal("C-one","openr1")
        b=minimal("C-two","codehacks","codeforces:12/A")
        self.assertEqual(len(merge_cases([a,b],{})[0]),2)
        b["problem"]=a["problem"].copy()
        a["submission"]["sha256"]="a"*64
        b["submission"]["sha256"]="b"*64
        self.assertEqual(len(merge_cases([a,b],{})[0]),2)

    def test_sources_are_data(self):
        a=tokens('if (v < m) print("x <= y"); // <= is not code')
        b=tokens('if (v <= m) print("x <= y");')
        self.assertEqual(signature(a),signature(b))
        self.assertNotEqual(a,b)
        self.assertNotEqual(signature(a),signature(tokens('if(v < m) print("x < y");')))

    def test_relative_locators_only(self):
        for name in ("../outside","/etc/passwd","C:/secret","../x#/2"):
            self.assertFalse(safe_path(name))
        self.assertTrue(safe_path("codehacks.json#/12/judgeProtocol/protocol::Input"))

    def test_source_claim_alone_is_not_a_replay(self):
        test={"verification_status":"source_confirmed","failure_mode":"WA","input_validity_status":"validated",
              "expected_output_status":"independent_oracle","expected_stdout":"1","actual_stdout":"0","runtime_config":{"image":"image-id"}}
        self.assertFalse(verified(test))
        test["verification_status"]="locally_reproduced"
        self.assertTrue(verified(test))
        test["actual_stdout"]="1\n"
        self.assertFalse(verified(test))

    def test_schema_rejects_unknown_digest_and_absent_fields(self):
        record={"id":"1","language":"cpp","verdict":"OK","sha256":None,"source_artifact":None}
        schema_check(record,SUBMISSION,"fixture")
        with self.assertRaises(ValueError):
            schema_check({**record,"sha256":"not-a-digest"},SUBMISSION,"fixture")
        del record["language"]
        with self.assertRaises(ValueError):
            schema_check(record,SUBMISSION,"fixture")

    def test_disk_only_traversal(self):
        manifest=load(ROOT/"manifest.json")
        cases={row["id"]:row for row in rows(ROOT/"cases.jsonl")}
        recipes={row["id"]:row for row in rows(ROOT/"recipes.jsonl")}
        n=0
        for pattern in rows(ROOT/"patterns.jsonl"):
            case=cases[pattern["case_ids"][0]]
            self.assertTrue(any(pattern["id"] in recipes[rid]["pattern_ids"] for rid in case["recipe_ids"]))
            n+=1
        self.assertEqual(n,manifest["counts"]["patterns"])


if __name__=="__main__":
    unittest.main()

