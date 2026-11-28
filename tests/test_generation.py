"""Regression coverage at the actual model, dispatch, export and collection boundaries."""
import base64
from collections import Counter
import hashlib
import io
import itertools
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_pipeline import ROOT, STATEMENT, SOURCE, ScriptedTransport, SandboxDouble
from v2 import __main__ as cli
from v2.contracts import parse
from v2.dataset_run import collect_entry
from v2.generation import STRATEGIES, selected_diagnostics
from v2.pipeline import Run, check_config, run
from v2.provider import ProviderError, Reply, ResponseError
from v2.roles import Agents
from v2.sandbox import Sandbox


def warning(flag="-Wduplicated-cond"):
    return {"kind": "warning", "option": flag, "message": "duplicate condition",
            "locations": [{"caret": {"file": "/job/main.cpp", "line": 3, "column": 5}}],
            "children": [{"kind": "note", "message": "first branch"}]}


class Box(SandboxDouble):
    def __init__(self):
        super().__init__("normal", b"")
        self.profiles = []
        self.scripts = []
        self.warnings = [warning(), warning("-Wanalyzer-malloc-leak")]

    def diagnostic_build(self, source, profile, workdir):
        self.profiles.append(profile)
        name = profile + ".stderr"
        (workdir / name).write_text(json.dumps(self.warnings))
        return {"status": "ok", "artifacts": {name: name}}

    def materialize(self, code, workdir, **limits):
        self.scripts.append(code)
        (workdir / "generator.py").write_bytes(code.encode())
        # Scripted model emits print(<JSON string>, end='') only.
        data = json.loads(code[len("print("):-len(", end='')")]).encode()
        return {"status": "ok", "artifacts": {}}, data

    def submit(self, source, input, limits, directory):
        result = super().submit(source, input, limits, directory)
        (directory / "program.output").write_bytes(input)
        return result


LEGACY_STRATEGIES = {k: STRATEGIES[k] for k in ("logic", "boundary", "compiler_guided", "stress")}


class Model(ScriptedTransport):
    def __init__(self, overrides=None):
        super().__init__([])
        self.overrides = overrides or {}
        self.requests = []
        self.n = 0

    def complete(self, request):
        contract = request["response_format"]["json_schema"]["name"]
        self.requests.append((contract, request))
        if contract in self.overrides:
            value = self.overrides[contract](request)
        elif contract == "judge":
            ids = request["response_format"]["json_schema"]["schema"]["properties"]["selected_candidate_id"]["enum"]
            value = {"selected_candidate_id": ids[len(ids) // 2]}
        elif contract in STRATEGIES.values():
            self.n += 1
            input = "0" * self.n + "2\r\n"
            hypothesis = f"Case {self.n} probes equality."
            value = {"input": input, "hypothesis": hypothesis}
            if contract == "compiler_guided":
                value["diagnostic_id"] = "d01"
            elif contract == "boundary":
                value = {"candidates": [value]}
            elif contract == "stress":
                value = {"generator_code": "print(" + json.dumps(input) + ", end='')",
                         "hypothesis": hypothesis, "target": "answer"}
        else:
            return super().complete(request)
        return Reply(json.dumps(value), {"total_tokens": 1}, "provider-id")


def config(names, rounds=3, budget=12):
    cfg = json.loads((ROOT / "profile.json").read_bytes())
    cfg["sandbox"]["image"] = os.environ.get("V2_TEST_IMAGE", cfg["sandbox"]["image"])
    cfg["tracing"]["enabled"] = False
    cfg["modules"].update(input_validation=True, output_validation=True)
    cfg["generation"] = {"strategies": {name: name in names for name in STRATEGIES},
                         "max_rounds": rounds, "max_unique_inputs": budget, "local_attempts": 1,
                         "batch_size": 12, "batch_bytes": 1048576, "batch_seconds": 60, "duplicate_attempts": 2}
    return cfg


class GenerationTests(unittest.TestCase):
    def test_six_reported_warning_classes_survive_source_review(self):
        flags = {"-Wuninitialized", "-Wmaybe-uninitialized", "-Warray-bounds",
                 "-Wreturn-type", "-Woverflow", "-Wsign-compare"}
        box = Box()
        box.warnings = [warning(flag) for flag in sorted(flags)]
        result = self.execute(config(["compiler_guided"], rounds=1), box=box)
        findings = result["diagnostics"]["source_findings"]
        self.assertEqual({item["flag"] for item in findings}, flags)
        for item in findings:
            self.assertEqual(item["profiles"], ["gcc_warnings", "gcc_analyzer"])
            self.assertEqual(item["locations"], warning()["locations"])
            self.assertEqual(item["notes"], warning()["children"])
        selected, = result["diagnostics"]["selected"]
        self.assertEqual(selected["flag"], "-Wsign-compare")
        self.assertEqual(result["drafts"][0]["diagnostic_id"], selected["diagnostic_id"])
        request, = [r for op, r in self.model.requests if op == "compiler_guided"]
        prompt = request["messages"][-1]["content"]
        self.assertIn(selected["flag"], prompt)
        for source_only in flags - {selected["flag"]}:
            self.assertNotIn(source_only, prompt)

    def test_failed_first_feedback_leaves_observations_and_pool(self):
        def unavailable(_):
            raise ProviderError("offline")
        for reply in (unavailable, lambda _: {"comment": "Could equality affect c9999?"},
                      lambda _: {"comment": "c0001 ran. Question: For"}):
            model = Model({"round_feedback": reply})
            report = self.execute(config(["logic"], 2, 2), model)
            self.assertEqual([r["feedback"]["status"] for r in report["exchanges"]], ["unavailable"] * 2)
            self.assertEqual((report["feedback_calls"], report["judge_calls"], report["execution_count"]), (2, 1, 3))
            second = [r for op, r in model.requests if op == "generate"][1]
            self.assertIn('"content": "02\\r\\n"', second["messages"][-1]["content"])
            self.assertEqual(report["eligible_candidate_ids"], ["c0001", "c0002"])

    def test_bad_boundary_reply_preserves_earlier_input_and_later_strategy(self):
        model = Model({
            "boundary": lambda _: {"candidates": [{"input": "2", "hypothesis": "x" * 401}]},
            "judge": lambda _: {"selected_candidate_id": "c0001"},
        })
        report = self.execute(config(["logic", "boundary", "compiler_guided"], rounds=1), model)
        self.assertEqual(report["eligible_candidate_ids"], ["c0001", "c0002"])
        self.assertCountEqual([d["strategy"] for d in report["drafts"]], ["logic", "compiler_guided"])
        self.assertEqual((report["status"], report["judge_calls"]), ("semantic_unknown", 1))
        self.assertEqual((self.directory / "candidate.input").read_bytes(), self.box.jobs[-1][1])
        failure, = [e for e in self.events if e["name"] == "generator.proposal"
                    and e["output"]["status"] == "malformed_response"]
        self.assertEqual(failure["input"]["strategy"], "boundary")
        self.assertIn("400 characters", failure["output"]["reason"])

    def test_examples_in_sent_requests_match_the_local_parser(self):
        self.execute(config(LEGACY_STRATEGIES, rounds=1))
        for operation, request in self.model.requests:
            if operation not in LEGACY_STRATEGIES.values():
                continue
            with self.subTest(operation=operation):
                prompt = request["messages"][-1]["content"]
                example = prompt.split("Replace the example values with your answer.\n")[1].splitlines()[0]
                parsed = parse(example, operation, STATEMENT)
                schema = request["response_format"]["json_schema"]["schema"]
                self.assertEqual(set(parsed), set(schema["required"]))
                if operation == "boundary":
                    schema = schema["properties"]["candidates"]["items"]
                    self.assertEqual(set(parsed["candidates"][0]), set(schema["required"]))
                self.assertEqual(schema["properties"]["hypothesis"]["maxLength"], 400)
                if operation == "compiler_guided":
                    self.assertIn(parsed["diagnostic_id"], schema["properties"]["diagnostic_id"]["enum"])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        self.problem_ids = itertools.count()

    def execute(self, cfg, model=None, box=None, source=SOURCE, language="cpp"):
        self.model = model or Model()
        self.box = box or Box()
        self.report = run(STATEMENT, source, cfg, self.state, language=language, problem_id=str(next(self.problem_ids)),
                          agent_factory=lambda c, t: Agents(c, t, self.model),
                          sandbox_factory=lambda c: self.box)
        self.directory = self.state / "runs" / self.report["run_id"]
        self.events = [json.loads(line) for line in (self.directory / "events.jsonl").read_bytes().splitlines()]
        return self.report

    def test_profiles_and_contracts(self):
        cfg = config([])
        del cfg["generation"], cfg["sandbox"]["generated_input_bytes"]
        effective = check_config(cfg)
        self.assertEqual(effective["generation"], {**config(["logic", "boundary"])["generation"], "local_attempts": 2})
        self.assertEqual(effective["sandbox"]["generated_input_bytes"], 1048576)
        cfg["generation"] = {"strategies": {"logic": False, "boundary": True}, "max_rounds": 3, "max_unique_inputs": 12}
        self.assertEqual(check_config(cfg)["generation"], {**config(["boundary"])["generation"], "local_attempts": 2})
        production = check_config(json.loads((ROOT / "profile.json").read_bytes()))["generation"]["strategies"]
        self.assertEqual({key for key, flag in production.items() if flag}, {*LEGACY_STRATEGIES, "differential"})
        for group, key, value in [("strategies", "strses", True), ("strategies", "logic", 1),
                                  ("generation", "max_rounds", False), ("generation", "max_unique_inputs", 0),
                                  ("sandbox", "generated_input_bytes", 0)]:
            item = config([])
            (item["generation"]["strategies"] if group == "strategies" else item[group])[key] = value
            with self.assertRaises(ValueError):
                self.execute(item)
        for name, bad in [("stress", {"generator_code": "x"*16385, "hypothesis": "Test", "target": "answer"}),
                          ("boundary", {"candidates": [{"input": None, "hypothesis": None}]}),
                          ("generate", {"input": "", "hypothesis": "Two lines\n"})]:
            with self.assertRaises(ResponseError):
                parse(json.dumps(bad), name, "")

    def test_all_switches_and_cache_reuse(self):
        warmed = False
        for flags in itertools.product([False, True], repeat=4):
            enabled = [name for name, flag in zip(LEGACY_STRATEGIES, flags) if flag]
            with self.subTest(enabled=enabled):
                result = self.execute(config(enabled))
                self.assertEqual(result["status"], "semantic_unknown" if enabled else "no_candidate", result.get("error"))
                counts = Counter(k for k, _ in self.model.requests)
                for name in LEGACY_STRATEGIES:
                    self.assertEqual(counts[LEGACY_STRATEGIES[name]], 3 if name in enabled else 0)
                self.assertEqual(self.box.profiles, ["gcc_warnings", "gcc_analyzer"] if flags[2] else [])
                self.assertEqual(len(self.box.scripts), 3 * flags[3])
                self.assertEqual((len(self.box.jobs), result["submission_jobs"], result["execution_count"]),
                                 (3 * len(enabled) + bool(enabled),) * 3)
                self.assertEqual(result["judge_calls"], int(bool(enabled)))
                if not enabled:
                    self.assertEqual(self.model.requests, [])
                    self.assertEqual(self.box.syntax_checks, [])
                    self.assertEqual(self.box.validation_calls, [])
                    self.assertEqual(result["stop_reason"], "all_strategies_disabled")
                    self.assertFalse((self.directory / "candidate.input").exists())
                elif warmed:
                    self.assertTrue(all(v["cache"]["status"] == "hit" for v in result["validators"].values()))
                warmed |= bool(enabled)
        self.assertEqual(result["unique_inputs"], 12)
        for name in LEGACY_STRATEGIES:
            calls = [r for k, r in self.model.requests if k == LEGACY_STRATEGIES[name]]
            prompt = calls[1]["messages"][-1]["content"]
            for record in result["drafts"][:4]:
                self.assertIn(record["candidate_id"], prompt)
        for op, req in self.model.requests:
            if op in ("compiler_guided", "judge"):
                self.assertNotIn("-Wanalyzer-malloc-leak", str(req))
        diagnostics = result["diagnostics"]["selected"]
        self.assertEqual(len(diagnostics), 1)
        self.assertEqual(diagnostics[0]["profiles"], self.box.profiles)
        self.assertEqual(len(diagnostics[0]["notes"]), 1)

    def test_review_retry_preserves_all_strategy_requests_and_selected_export(self):
        cfg = config(LEGACY_STRATEGIES, rounds=2, budget=8)
        cfg["modules"]["validator_cache"] = False
        cfg["repairs"].update(validator=0, validator_response=1)
        search_contracts = {*LEGACY_STRATEGIES.values(), "judge"}

        def snapshot(model):
            report = self.execute(cfg, model)
            self.assertEqual(report["status"], "semantic_unknown", report.get("error"))
            self.assertEqual((report["submission_jobs"], report["execution_count"], report["judge_calls"]), (9, 9, 1))
            self.assertEqual(report["selected_candidate_id"], "c0005")
            self.assertNotEqual(report["selected_candidate_id"], report["drafts"][-1]["candidate_id"])
            roles = {kind: json.loads((self.directory / item["artifact"]).read_bytes())
                     for kind, item in report["validators"].items()}
            self.assertEqual([role["iteration"] for role in roles.values()], [0, 0])
            exchanges = [(name, req) for name, req in model.requests if name in search_contracts]
            self.assertEqual(Counter(name for name, _ in exchanges),
                             {**dict.fromkeys(LEGACY_STRATEGIES.values(), 2), "judge": 1})
            self.assertEqual((self.directory / "candidate.input").read_bytes(),
                             (self.directory / report["drafts"][4]["path"]).read_bytes())
            result = {key: report[key] for key in ("rounds", "strategies", "eligible_candidate_ids",
                                                   "selected_candidate_id", "inputs", "diagnostic_builds", "python_jobs")}
            result.update(roles=roles, operations=sorted(name for name, _ in exchanges))
            calls = [event for event in self.events if event.get("kind") == "generation"]
            tokens = sum(event["usage"]["total_tokens"] for event in calls)
            return result, report["model_calls"], tokens

        baseline, calls, tokens = snapshot(Model())
        responses = iter([{"accepted": True, "fixtures": {}, "findings": []}, {"findings": []}])
        replay, retry_calls, retry_tokens = snapshot(Model({"review_input": lambda _: next(responses)}))
        # Full requests include strategy histories, quotas, allowed IDs and the judge's observed streams.
        self.assertEqual(replay, baseline)
        self.assertEqual((retry_calls - calls, retry_tokens - tokens), (1, 1))
        reviews = [e for e in self.events if e["name"] == "evaluator.review" and e["input"]["validator_kind"] == "input"]
        self.assertEqual([(e["input"]["code_revision"], e["input"]["response_attempt"], e["output"]["status"])
                          for e in reviews], [(0, 1, "malformed_response"), (0, 2, "ok")])

    def test_middle_selected_through_cli_and_collector(self):
        values = ["2", " 2", "2\r\n"]
        batch = {"candidates": [{"input": v, "hypothesis": f"Branch {i}."} for i, v in enumerate(values)]}
        def judge(request):
            message = request["messages"][-1]["content"]
            records = json.loads(message.split("Candidate records (", 1)[1].split("\n", 2)[2].rsplit("\n", 1)[0])
            self.assertEqual([(c["input"], c["hypothesis"], c["streams"]["program.output"]["content"])
                              for c in records], [(v, f"Branch {i}.", v) for i, v in enumerate(values)])
            return {"selected_candidate_id": records[1]["candidate_id"]}
        samples = iter(batch["candidates"])
        cfg = config(["boundary", "compiler_guided"], 1, 3)
        cfg["generation"]["local_attempts"] = 3
        for path, content in [("statement", STATEMENT), ("solution.PY", "print(0)"), ("config", json.dumps(cfg))]:
            (self.state / path).write_text(content)
        argv = ["v2", str(self.state/"statement"), str(self.state/"solution.PY"), "--config", str(self.state/"config"),
                "--state", str(self.state)]
        with patch.object(sys, "argv", argv), patch("sys.stdout", new_callable=io.StringIO) as output, \
             patch.object(cli, "run", side_effect=lambda st, src, c, state, language:
                          self.execute(c, Model({"boundary": lambda _: {"candidates": [next(samples)]}, "judge": judge}), source=src, language=language)):
            self.assertEqual(cli.main(), 0)
        self.assertEqual(self.report["strategies"]["compiler_guided"]["reason"], "requires_cpp")
        self.assertEqual(self.box.profiles, [])
        self.assertEqual((self.directory / "submission.py").read_text(), "print(0)")
        self.assertEqual(Path(json.loads(output.getvalue())["candidate"]).read_bytes(), b" 2")
        row = collect_entry(STATEMENT, SOURCE, None, cfg, self.state, pipeline_run=lambda *args, language: self.report)
        self.assertEqual((row["candidate_input"], row["hypothesis"], row["submission_output"]), (" 2", "Branch 1.", b" 2"))
        self.assertEqual((self.report["execution_count"], len(self.box.jobs)), (4, 4))
        winner = self.report["drafts"][1]
        self.assertEqual(next(e for e in self.events if e["name"] == "candidate.export")["input"]["candidate_id"],
                         winner["candidate_id"])
        call = next(e for e in self.events if e.get("input", {}).get("call_id") == winner["call_id"]
                    and e.get("kind") == "generation")
        self.assertEqual(call["output"]["parsed"], {"candidates": [batch["candidates"][1]]})
        for captured, count, expected in ((b"", 1, b""), (None, 1, None), (b"stray", 0, None)):
            path = self.directory / winner["final_check"]["artifacts"]["program.output"]
            if captured is None:
                path.unlink()
            else:
                path.write_bytes(captured)
            winner["final_check"]["execution_count"] = count
            row = collect_entry(STATEMENT, SOURCE, None, cfg, self.state, pipeline_run=lambda *args, language: self.report)
            self.assertEqual(row["submission_output"], expected)

    def test_round_rotation_and_rejections(self):
        cfg = config(LEGACY_STRATEGIES, rounds=3, budget=3)
        result = self.execute(cfg)
        self.assertEqual([r["calls"] for r in result["rounds"]], [list(LEGACY_STRATEGIES)] * 3)
        def invalid(_):
            return {"input": "x", "hypothesis": "Probe."}
        cfg = config(["logic"], 1, 12)
        for repairs in (0, 3):
            cfg["repairs"]["input"] = repairs
            result = self.execute(cfg, Model({"generate": invalid}))
            self.assertEqual((result["status"], result["unique_inputs"], result["judge_calls"]), ("input_rejected", 1, 0))
            self.assertEqual(len(self.box.jobs), 0)
            self.assertEqual(result["strategies"]["logic"]["calls"], min(1 + repairs, 3))
        batch = lambda _: {"candidates": []}
        result = self.execute(config(["boundary"]), Model({"boundary": batch}))
        self.assertEqual((result["status"], len(result["rounds"]), result["judge_calls"]), ("no_candidate", 3, 0))

    def test_empty_diagnostics_and_invalid_ids(self):
        box = Box()
        box.warnings = [warning("-Wanalyzer-malloc-leak")]
        result = self.execute(config(["compiler_guided"]), box=box)
        self.assertEqual(result["stop_reason"], "no_applicable_diagnostics")
        self.assertFalse(any(n == "compiler_guided" for n, _ in self.model.requests))
        for op, reply in [("compiler_guided", {"input": "", "hypothesis": "Probe.", "diagnostic_id": "d99"}),
                          ("judge", {"selected_candidate_id": "c9000"})]:
            result = self.execute(config(["compiler_guided"], 1), Model({op: lambda _: reply}))
            self.assertEqual(result["status"], "no_candidate" if op == "compiler_guided" else "malformed_response")
            self.assertFalse((self.directory / "candidate.input").exists())
            self.assertTrue(any(e.get("output", {}).get("status") == "malformed_response" for e in self.events))
        def unavailable(_):
            raise ProviderError("offline")
        result = self.execute(config(["logic"], 1), Model({"judge": unavailable}))
        self.assertEqual((result["status"], result["execution_count"], result["selected_candidate_id"]),
                         ("provider_error", 1, None))

    def test_stress_repairs_and_duplicates(self):
        values = iter(["x", "2"])
        def script(req):
            value = next(values)
            if value == "2":
                prompt = req["messages"][-1]["content"]
                self.assertIn('print("x", end=\'\')', prompt)
                self.assertIn(STATEMENT, prompt)
            return {"generator_code": "print(" + json.dumps(value) + ", end='')", "hypothesis": "Probe.", "target": "answer"}
        model = Model({"generate": lambda _: {"input": "2", "hypothesis": "Original."}, "stress": script})
        result = self.execute(config(["logic", "stress"], 1, 3), model)
        self.assertEqual((result["unique_inputs"], result["python_jobs"], result["execution_count"]), (2, 2, 2))
        duplicate = next(e for e in self.events if e["name"] == "candidate.duplicate")
        self.assertEqual(duplicate["input"]["parent_id"], next(d["draft_id"] for d in result["drafts"] if d["status"] == "input_rejected"))
        self.assertEqual(duplicate["output"]["first_candidate_id"], result["selected_candidate_id"])
        self.assertEqual(result["eligible_candidate_ids"], [result["selected_candidate_id"]])
        for switch in ("input_validation", "submission", "output_validation"):
            cfg = config(["logic"], 1)
            cfg["modules"][switch] = False
            result = self.execute(cfg)
            self.assertEqual(result["status"], "semantic_unknown" if switch != "submission" else "unexecuted")
            self.assertEqual(result["judge_calls"], 1)
            self.assertEqual(len(self.box.jobs), 2 * int(switch != "submission"))

    def test_failed_materialization_does_not_spend_unique_slots(self):
        for outcome in ("invalid_utf8", "time_seconds", "script_error", "output_bytes_per_stream"):
            box = Box()
            box.materialize = lambda code, directory, **limits: ({"status": outcome, "artifacts": {}}, None)
            box.warnings = []
            cfg = config(["stress", "logic"], 2, 3)
            report = self.execute(cfg, box=box)
            self.assertEqual(report["status"], "semantic_unknown")
            self.assertEqual((report["unique_inputs"], report["execution_count"], report["python_jobs"]), (2, 3, 2))
            self.assertEqual([m["status"] for m in report["materializations"]], [outcome] * 2)
        box.materialize = lambda code, d, **limits: ({"status": "infrastructure_error", "artifacts": {}}, None)
        result = self.execute(cfg, box=box)
        self.assertEqual((result["materializations"][0]["status"], result["judge_calls"]), ("infrastructure_error", 1))

    def test_compiler_repair_keeps_binding_and_boundary_actual_quota(self):
        box = Box()
        box.warnings = [warning(), warning("-Wbool-compare")]
        requests = []
        def propose(req):
            ids = req["response_format"]["json_schema"]["schema"]["properties"]["diagnostic_id"]["enum"]
            requests.append(ids)
            if len(requests) == 2:
                self.assertEqual(ids, ["d02", None])
            return {"input": "x" if len(requests) == 1 else "2", "hypothesis": "Test equality.", "diagnostic_id": "d02"}
        result = self.execute(config(["compiler_guided"], 1), Model({"compiler_guided": propose}), box)
        self.assertEqual(requests[0], ["d01", "d02", None])
        self.assertEqual(result["selected_candidate_id"], "c0002")
        self.assertEqual(len(self.box.jobs), 2)
        invalid = Model({"boundary": lambda _: {"candidates": [{"input": str(i), "hypothesis": "Probe."}
                                                              for i in range(2)]}})
        result = self.execute(config(LEGACY_STRATEGIES), invalid)
        self.assertEqual(result["status"], "semantic_unknown")
        self.assertIn("c0001", result["eligible_candidate_ids"])
        self.assertEqual(result["judge_calls"], 1)

    def test_interruption_on_second_dispatch(self):
        box = Box()
        submit = box.submit
        def interrupt(source, input, limits, directory):
            if box.jobs:
                checkpoint = json.loads((directory / "result.json").read_bytes())
                self.assertIsNone(checkpoint["execution_count"])
                raise KeyboardInterrupt()
            return submit(source, input, limits, directory)
        box.submit = interrupt
        result = self.execute(config(["logic"], 2), box=box)
        self.assertEqual(result["drafts"][1]["status"], "interrupted")
        self.assertEqual((result["submission_jobs"], result["completed_executions"], result["execution_count"]), (3, 1, None))
        self.assertEqual([d["execution_count"] for d in result["drafts"]], [1, None])
        self.assertTrue((self.directory / result["drafts"][0]["artifacts"]["program.output"]).is_file())

    @unittest.skipUnless(os.environ.get("V2_DOCKER_TESTS") == "1", "requires real sandbox")
    def test_exact_large_generated_bytes_end_to_end(self):
        cfg = config(["stress"], 1)
        data = b"3 " * 40000 + b"\r\n"
        cfg["sandbox"]["generated_input_bytes"] = len(data)
        code = "print('3 ' * 40000, end='\\r\\n')"
        model = Model({"stress": lambda _: {"generator_code": code, "hypothesis": "Long equal run.", "target": "answer"}})
        real = Sandbox(cfg)
        digest = hashlib.sha256(data).hexdigest()
        def prepare(run):
            spec = dict.fromkeys(("time_seconds", "memory_mib", "time_clause", "memory_clause"))
            run.validators["input"] = {"code": f"import hashlib\ndef validate_input(input):\n return None if hashlib.sha256(input).hexdigest() == '{digest}' else 'changed'", "spec": spec}
            run.validators["output"] = {"code": f"def validate(input, output):\n return None if output == b'{len(data)} {sum(data)}' else 'changed'"}
        # A byte count and a byte sum exercise the entire input inside the actual C++ container.
        source = '#include <cstdio>\nint main(){long n=0,s=0;int c;while((c=getchar())!=EOF){n++;s+=c;}printf("%ld %ld",n,s);}'
        with patch.object(Run, "prepare", prepare), patch.object(
                Sandbox, "execute_program", autospec=True, side_effect=Sandbox.execute_program) as calls:
            result = run(STATEMENT, source, cfg, self.state, agent_factory=lambda c, t: Agents(c, t, model))
        self.directory = self.state / "runs" / result["run_id"]
        self.assertEqual(result["status"], "semantic_unknown", result.get("error", result["drafts"]))
        self.assertEqual(calls.call_args.args[2], data)
        self.assertEqual((self.directory/"candidate.input").read_bytes(), data)
        d = result["drafts"][0]
        self.assertEqual((d["bytes"], d["sha256"]), (len(data), digest))
        self.assertEqual((self.directory / d["path"]).with_name("generator.output").read_bytes(), data)
        row = collect_entry(STATEMENT, source, None, cfg, self.state, pipeline_run=lambda *args, language: result)
        self.assertEqual(row["candidate_input"].encode(), data)
        req = next(r for op, r in model.requests if op == "judge")
        prompt = req["messages"][-1]["content"]
        self.assertIn(digest, prompt)
        self.assertIn(json.dumps(code), prompt)
        self.assertIn(base64.b64encode(data[-512:]).decode(), prompt)
        self.assertLess(len(prompt.encode()), len(data))
        for generator, status in [("print(' ' * 80002)", "output_bytes_per_stream"), ("x =", "script_error"),
                                  ("print(open('/job/generator.py').read())", "script_error")]:
            with tempfile.TemporaryDirectory() as tmp:
                result, raw = real.materialize(generator, Path(tmp))
                self.assertEqual((result["status"], raw), (status, None))
