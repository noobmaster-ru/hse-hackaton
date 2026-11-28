"""Session-only state and independence from problem labels and external files."""
from contextlib import ExitStack
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from harness.agent import run_agent
from tests.fixtures.session import CORRECT, GENERATOR, REFERENCE, SUBMISSION, STATEMENT, new_session, scripted_session
from tests.test_harness_agent import QueueProvider, answer, call


class SessionIsolation(unittest.TestCase):
    def test_empty_start_for_new_tasks_revisions_translations_and_reruns(self):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            statements = [STATEMENT, STATEMENT, STATEMENT.replace("Print", "Output"),
                          "Выведите самую частую букву.\nTime limit: 1 s\nMemory limit: 64 MiB\n"]
            for index, statement in enumerate(statements):
                engine, tools = new_session(root / str(index), stack, str(index), ("hiddenA", "hiddenB"), statement)
                action = (call("first", "run_generator", {"python_code": GENERATOR, "seed": 1, "count": 1}) if index == 0
                          else call("first", "test_input", {"stdin": "ab\n"}))
                provider = QueueProvider(answer(action))
                result = run_agent(tools, max_calls=1, provider=provider, model_config={"request_interval_seconds": 0})
                self.assertEqual(result["tool_errors"], 0)
                req = provider.requests[0]
                if index == 0:
                    first_tools = req["tools"]
                self.assertEqual(req["tools"], first_tools)
                self.assertEqual(len(req["messages"]), 2)
                context = json.loads(req["messages"][1]["content"])
                self.assertEqual(context["state"]["pending_count"], 0)
                self.assertEqual(context["state"]["pending_by_target"], {})
                self.assertFalse(context["state"]["checker_ready"])
                self.assertEqual(context["statement"], statement)
                self.assertEqual(context["reference"]["source"], REFERENCE.decode())
                self.assertCountEqual([v["source"] for v in context["submissions"].values()],
                                      [CORRECT.decode(), SUBMISSION.decode()])
                self.assertNotIn("hiddenA", json.dumps(req))
                self.assertEqual(len(engine.cases), 1)

    def test_search_never_opens_adjacent_run_or_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            forbidden = []
            for name in ("runs/old-session", "reports"):
                directory = root / name
                directory.mkdir(parents=True)
                (directory / "prior-MARKER-FILENAME.json").write_text('{"text":"PRIVATE-MARKER-CONTENT"}')
                forbidden.append(directory)
            real_open = io.open

            def guard(path, *args, **kwargs):
                if isinstance(path, (str, Path)) and any(Path(path).is_relative_to(parent) for parent in forbidden):
                    self.fail(f"search read unrelated path {path}")
                return real_open(path, *args, **kwargs)

            with patch("io.open", side_effect=guard), patch("builtins.open", side_effect=guard):
                _, _, provider, stats = scripted_session(root / "runs/fresh")
            self.assertEqual(stats["tool_errors"], 1)
            outgoing = json.dumps(provider.requests)
            for marker in ("PRIVATE-MARKER-CONTENT", "prior-MARKER-FILENAME", "old-session"):
                self.assertNotIn(marker, outgoing)
