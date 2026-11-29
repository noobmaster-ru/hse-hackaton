import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from reliability import Invalid, Unsupported, digest, output, parse, stream, verdict


class Statements(unittest.TestCase):
    def test_array_empty_line(self):
        self.assertEqual(parse("1", b"0\r\n\r\n"), [])
        self.assertEqual(parse("1", b"3\n-7 000 2"), [-7,0,2])
        for data in (b"0\n", b"1\n1_0\n", b"2\n1\n2\n", b"2\n1x 2\n"):
            with self.subTest(data=data), self.assertRaises(Invalid):
                parse("1", data)

    def test_radio_frequency_permutation_and_tolerance(self):
        xy=parse("2",b"3\n0 0\n0 1\n0 2\n")
        ref=b"1\n1 2 1\n"
        self.assertTrue(output("2",xy,ref,b".9999995\n2 1 2"))
        self.assertTrue(output("2",xy,ref,b"0.999999\n1 2 1"))
        self.assertTrue(output("2",xy,ref,b"1.000001\n1 2 1"))
        for data in (b"1\n1 1 2",b"1.0001\n1 2 1",b"nan\n1 2 1",b"1\n2 1 2 1"):
            self.assertFalse(output("2",xy,ref,data))
        with self.assertRaises(Invalid):
            parse("2",b"3\n0 0 0 1 0 2")

    def test_tree_headers_and_structural_promise(self):
        for header in (b"2 1\n",b"2\n1\n"):
            parse("3",header+b"1 7 2 null B\n2 9 null null R\n")
        for data in (b"2 1\n1 7 null null B\n2 1 null null R\n",
                     b"2 1\n1 7 2 2 B\n2 9 null null R\n",
                     b"1 1\n1 7 null\nnull B\n"):
            with self.assertRaises(Invalid):
                parse("3",data)

    def test_cover_optimal_witness_and_unknown_layout(self):
        blocks=parse("4",b"2 1 1\n0 0 0 1 1 2\n0 0 2 1 1 3\n")
        self.assertTrue(output("4",blocks,b"YES\n1\n1",b"YES\n1\n2"))
        self.assertFalse(output("4",blocks,b"YES\n1\n1",b"YES\n2\n1 2"))
        with self.assertRaises(Invalid):
            parse("4",b"2 1 1\n0 0 0 1 1 2\n0 0 1 1 1 3\n")
        with self.assertRaises(Unsupported):
            parse("4",b"1 1 1 0 0 2 1 1 3\n")

    def test_multiple_arrays_and_bounds(self):
        data=b"2\n3\n0 262143 3\n2\n2 1\n"
        self.assertEqual(parse("5",data),2)
        self.assertTrue(output("5",2,b"7\n3",b"07 3"))
        for invalid in (b"2 3 0 262143 3 2 2 1",data.replace(b"262143",b"262144"),data+b"0\n"):
            with self.assertRaises(Invalid):
                parse("5",invalid)


class Evidence(unittest.TestCase):
    def test_ordinary_status_attribution(self):
        def check(status,lang="py",**metrics):
            return verdict("1",[],b"",b"",status,metrics,lang)
        self.assertEqual(check("runtime_error",exit_code=1),"runtime_error")
        self.assertEqual(check("runtime_error",lang="cpp",signal=11),"unconfirmed_signal")
        self.assertEqual(check("time_limit",cpu_seconds=2.05,cpu_limit_seconds=2,signal=9),"time_limit")
        self.assertEqual(check("time_limit",cpu_seconds=1,cpu_limit_seconds=2),"unsupported_execution")
        self.assertEqual(check("memory_limit",oom_kills=1,signal=9),"memory_limit")
        self.assertEqual(check("memory_limit",oom_kills=0,signal=9),"unconfirmed_signal")
        self.assertEqual(check("success",stdout_truncated=True),"incomplete")

    def test_recorded_bytes_match_stream_hash(self):
        with TemporaryDirectory() as tmp:
            d=Path(tmp)
            data=b"answer\n"
            for ch,buf in (("stdout",data),("stderr",b"")):
                (d/(ch+".txt")).write_bytes(buf)
            meta={"streams":{k:{"sha256":digest(v),"captured_bytes":len(v)} for k,v in
                             (("stdout",data),("stderr",b""))}}
            (d/"execution.json").write_text(json.dumps(meta))
            self.assertEqual(stream(d)[1],data)
            (d/"stdout.txt").write_bytes(b"forged\n")
            with self.assertRaises(ValueError):
                stream(d)


if __name__=="__main__":
    unittest.main()
