import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from acceptance.revalidate_revision import inventory, validate_case


class RevisionReplay(unittest.TestCase):
    def test_inventory_requires_one_verified_input_per_solution(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            case = root / "2-5"
            case.mkdir()
            path = case / "final_counterexample.in"
            path.write_bytes(b"11\n13\n")
            report = case / "verification.json"
            report.write_text(json.dumps({"expected":"time_limit","verified":True,
                                          "observed":["time_limit","match"]}))
            with self.assertRaisesRegex(ValueError, "inconsistent"):
                inventory([root])
            report.write_text(json.dumps({"expected":"time_limit","verified":True,
                                          "observed":["time_limit"] * 3}))
            self.assertEqual(inventory([root]), {"2-5":(path, "time_limit")})
            with self.assertRaisesRegex(ValueError, "multiple"):
                inventory([root,root])

    def test_cpu_needs_every_recheck_and_current_limit(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "selected.in"
            source.write_bytes(b"11\n13\n")
            observations = iter(["time_limit","match","time_limit"])
            task = SimpleNamespace(contract_id="2",limits={"cpu":{"effective":1.5}},
                                   submissions={"2-5":SimpleNamespace(source=b"pass")})
            def execute(taskset, sid, contract, data, files, cfg):
                self.assertEqual(taskset.limits["cpu"]["effective"], 1.5)
                files.bytes("reference/stdout.txt",b"1\n")
                return {"status":next(observations)}
            with patch("acceptance.revalidate_revision.recheck_one", side_effect=execute):
                row=validate_case(task,"2-5",source,"time_limit",root/"run",{},3)
            self.assertEqual(row["status"],"unconfirmed")
            self.assertEqual(len(row["repeats"]),3)
            self.assertEqual((root/"run/input.in").read_bytes(),source.read_bytes())
