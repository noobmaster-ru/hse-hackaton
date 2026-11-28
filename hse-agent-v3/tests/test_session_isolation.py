"""Session-only state and independence from problem labels and external files."""
from contextlib import ExitStack
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from harness.agent import run_agent
from harness.profile import Profile
from tests.fixtures.session import STATEMENT, new_session, scripted_session
from tests.test_harness_agent import QueueProvider, answer, call


class SessionIsolation(unittest.TestCase):
    def test_empty_start_for_new_tasks_revisions_translations_and_reruns(self):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            statements = [STATEMENT, STATEMENT, STATEMENT.replace("Print", "Output"),
                          "Выведите число различных букв в слове.\nTime limit: 1 s\nMemory limit: 64 MiB\n",
                          "Print the reversed word.\nTime limit: 1 s\nMemory limit: 64 MiB\n"]
            for index, statement in enumerate(statements):
                engine, tools = new_session(root / str(index), stack, str(index), ("a", "b"), statement)
                profile = Profile(tools)
                schemas = profile.request_tools(tools)
                self.assertEqual({t["function"]["name"] for t in schemas}, {"register_contract", "load_skill"})
                if index == 0:
                    first = schemas
                else:
                    self.assertEqual(schemas, first)
                self.assertFalse(engine.checked)
                self.assertFalse(engine.cases)
                self.assertEqual(tools.stage, "PREPARE")
                self.assertNotIn("source", engine.context)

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
            self.assertEqual(stats["tool_errors"], 0)
            outgoing = json.dumps(provider.requests)
            self.assertNotIn("PRIVATE-MARKER-CONTENT", outgoing)
            self.assertNotIn("prior-MARKER-FILENAME", outgoing)
            self.assertNotIn("old-session", outgoing)

    def test_prior_generator_id_cannot_be_used_in_new_session(self):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            _, _, _, stats = scripted_session(root / "A")
            self.assertEqual(stats["tool_errors"], 0)
            registered = json.loads((root / "A/agent/calls/003/tool-01.json").read_bytes())["result"]["generator_id"]
            _, tools = new_session(root / "B", stack)
            provider = QueueProvider(answer(call("reuse", "run_family", {"family": registered})))
            result = run_agent(tools, max_calls=1, provider=provider, model_config={"request_interval_seconds": 0})
            self.assertEqual(result["tool_errors"], 1)
            self.assertEqual(result["stop_reason"], "unqualified_contract")
            self.assertNotIn(registered, json.dumps(provider.requests[0]))
            self.assertFalse(tools.engine.cases)
