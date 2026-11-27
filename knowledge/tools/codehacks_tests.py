"""Small synthetic regression tests for data interpretation, run on the work server."""

import json
import tempfile
import unittest
from pathlib import Path

try:
    from .codehacks import locate, numeric, rows, transcript
    from .split import SplitIndex
except ImportError:
    from codehacks import locate, numeric, rows, transcript
    from split import SplitIndex


class ParserTests(unittest.TestCase):
    def test_array_record_crosses_buffer_boundary(self):
        records = [{"name": "x" * (1 << 19)}, {"name": "кириллица"}]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "large.json"
            path.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(list(rows(path)), records)

    def test_reject_malformed_array(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            for raw in ('[{} {}]', '[{}', '[{},]', '[{}]oops'):
                with self.subTest(raw=raw):
                    path.write_text(raw, encoding="utf-8")
                    with self.assertRaises(ValueError):
                        list(rows(path))

    def test_transcript_preserves_whitespace(self):
        before = "Solution verdict:\nWRONG_ANSWER\n\nChecker:\nwrong\n\nInput:\n"
        after = "\n\nOutput:\n4  \n\nAnswer:\n5\r\n\n\nTime:\n0\n\nMemory:\n0\n"
        self.assertEqual(transcript(before + "1 \r\n" + after), ("1 \r\n", "4  ", "5\r\n"))
        self.assertIsNone(transcript(before.replace("WRONG_ANSWER", "TIME_LIMIT_EXCEEDED") + "1" + after))
        self.assertIsNone(transcript(before + "1\n\nOutput:\n2" + after))

    def test_numeric_inline_policy(self):
        for val in ("+5\r\n-2 .30 5e-7", "0", "3.14159"):
            self.assertTrue(numeric(val))
        for val in ("EEE", "1 2 text", "1 ... 4", "-", "", "١"):
            self.assertFalse(numeric(val))

    def test_hack_target_join_and_task_level_split(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            def write(name, obj):
                (base/name).write_text(json.dumps(obj), encoding="utf-8")
            write("problemDescriptions.json", [{"contestId":"9","index":"A","title":"A. Test","statement":"sample","url":"https://example.invalid"}])
            (base/"submissionUrls.txt").write_text("9 75 /contest/9/submission/123\n9 76 /contest/9/submission/124\n", encoding="utf-8")
            write("submissionCode.json", [{"submissionID":123,"hackId":9,"sourceCode":"sample code"}])
            prob = {"contestId":9,"index":"A","name":"Test"}
            write("codehacks.json", [{"problem":prob,"id":h,"judgeProtocol":{"protocol":"Solution verdict:\nWRONG_ANSWER"}} for h in [75,76]])
            deny = SplitIndex([{"problem_id":"codeforces:99/Z","submission_ids":["codeforces:123"]}])
            _, codes, urls, blocked, stats, _, _ = locate(base, deny)
            self.assertEqual(urls[75][:2], (9,123))
            self.assertEqual(codes[123][1]["hackId"], 9)
            self.assertIn("codeforces:9/A", blocked)
            self.assertEqual(stats["resolved_source_code_rows"], 1)


if __name__ == "__main__":
    unittest.main()
