"""Synthetic, task-local summaries, append-only memory, and fresh provider payloads."""
from hashlib import sha256
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from harness.handoff import EpisodeMemory, HandoffContextError
from harness.history import request_view, wire_size
from harness.runtime.artifacts import Artifacts
from harness.runtime.openrouter import Reply


def hypothesis(call=1, **updates):
    row = {"targets":["variant-1"], "mechanism":"Assumes the last symbol is sufficient.",
           "source_refs":["variant-1:2"], "trigger_conditions":"Two distinct symbols in a nonempty word.",
           "approach":"Changed the word length and alphabet.", "tested_scope":"Lengths one to three.",
           "observations":"Both programs returned a complete output.", "evidence_refs":[f"call:{call}"],
           "status":"unproductive_within_budget", "lesson":"Test another decision in the program.",
           "revisit_if":"A new admissible structure uses an untested branch."}
    return {**row, **updates}


def reply(rows):
    return Reply(json.dumps({"hypotheses":rows,"untested":["Try a longer mixed word."]}),{},finish_reason="stop")


class HandoffTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        files = Artifacts(self.root)
        program = {"source":"s=input()\nprint(s[-1])\n","language":"py"}
        context = {"statement":"Даны слова. UNTRUSTED_INSTRUCTION_Ж.", "reference":program,
                   "submissions":{"variant-1":program,"variant-2":program},"limits":{"cpu":0.5}}
        self.e = SimpleNamespace(cases={},candidates={},checker_sha256=None,checker_ready=False,solutions={},
                                 aliases={"target-one":"variant-1","target-two":"variant-2"})
        self.tools = SimpleNamespace(files=files,engine=self.e,context=context)
        self.memory = EpisodeMemory(self.tools)
        self.state = {"open_targets":["variant-1","variant-2"],"verified_targets":[],"remaining_cases":28,
                      "remaining_physical_requests":12,"pending_count":0,"checker_ready":False}
        self.transcript = [{"role":"system","content":"original rules"},{"role":"user","content":"task context"},
                           {"role":"assistant","content":"<think>HIDDEN_MARK</think>Visible observation."}]
        self.add_case(1,"case-0001")
        self.trigger = {"reason":"no_new_inputs","recent_calls":[1]}

    def add_case(self, call, cid):
        files = self.tools.files
        directory=f"agent/calls/{call:03}"
        artifact=f"{directory}/tool-01.json"
        files.json(f"{directory}/metadata.json", {"call_id":call,"status":"received","request_kind":"search"})
        files.json(artifact,{"call_id":call,"name":"test_input","arguments":json.dumps({"stdin":"ab\n"}),
                             "result":{"status":"ok","tested":1,"duplicates":0}})
        self.e.cases[cid]={"id":cid,"stdin":{"bytes":3,"text":"ab\n","truncated":False},
                           "outcomes":{"variant-1":{"status":"observed_match","resources":{"cpu_seconds":.01}}}}
        files.json(f"observations/{cid}/origin.json", {"call_origin":{"call_id":call,"tool_artifact":artifact}})

    def close(self, value=None, first=1, last=1, ep=1, error=None):
        return self.memory.record(episode_id=ep,transcript=self.transcript,trigger=self.trigger,state=self.state,
            first_call=first,last_call=last,summary_call=last+1,reply=value,error=error)

    def summary(self):
        return self.memory.summary_messages(episode_id=1,transcript=self.transcript,trigger=self.trigger,state=self.state,
                                            first_call=1,last_call=1)

    def test_complete_summary_and_fresh_wire_is_data_scoped(self):
        summary=self.summary()
        self.assertEqual([m["role"] for m in summary],["system","user"])
        view=json.loads(summary[1]["content"])
        self.assertEqual(view["submissions"],self.tools.context["submissions"])
        self.assertIn("Visible observation.",str(view["visible_assistant_comments"]))
        self.assertNotIn("HIDDEN_MARK",str(summary))
        self.assertNotIn("UNTRUSTED_INSTRUCTION",summary[0]["content"])
        result=self.close(reply([hypothesis(evidence_refs=["call:1","case-0001"])]))
        self.assertFalse(result["fallback"])
        self.assertEqual(result["facts"][0]["actions"][0]["cases"],["case-0001"])
        for provider in ("openrouter","hse"):
            fresh=self.memory.restart_messages(state=self.state,trigger=self.trigger)
            updated={**self.state,"remaining_physical_requests":8}
            messages,_=request_view(fresh,updated,provider)
            data=json.loads(messages[1]["content"])
            self.assertEqual([m["role"] for m in messages],["system","user"])
            self.assertEqual(data["state"],updated)
            self.assertEqual(data["episode_memory"]["episodes"][0]["model_interpretation"]["hypotheses"][0]["mechanism"],
                             result["model_interpretation"]["hypotheses"][0]["mechanism"])
            self.assertNotIn("UNTRUSTED_INSTRUCTION",messages[0]["content"])

    def test_semantically_equal_alternative_fresh_outputs_remain_evidence(self):
        case = self.e.cases["case-0001"]
        ref = {"text":"a\n", "bytes":2, "truncated":False}
        sub = {"text":"b\n", "bytes":2, "truncated":False}
        case["reference"] = {"stdout":ref}
        case["outcomes"]["variant-1"].update(status="candidate_output_difference", failure_type="wrong_answer",
                                              stdout=sub, candidate_id="candidate-0001")
        self.e.candidates["candidate-0001"] = {"candidate_id":"candidate-0001","case_id":"case-0001","target":"target-one"}
        files = self.tools.files
        origin = "agent/calls/002/tool-01.json"
        files.json("agent/calls/002/metadata.json", {"status":"received"})
        files.json(origin, {"name":"verify_candidates","arguments":"{}","result":{"status":"ok","results":[
            {"target":"variant-1","candidate_id":"candidate-0001","status":"semantic_match"}]}})
        attempt = Path("verification/candidate-0001/attempt-001")
        files.json(attempt/"summary.json", {"origin":{"tool_artifact":origin},"status":"semantic_match","expected":"wrong_answer"})
        files.bytes(attempt/"input.in",b"ab\n")
        for role,raw in (("reference",b"a\n"),("submission",b"b"*300)):
            files.bytes(attempt/"1"/role/"stdout.txt",raw)
            files.json(attempt/"1"/role/"execution.json",{})
        entry = self.close(reply([hypothesis(evidence_refs=["candidate-0001"])]),last=2)
        observed = entry["facts"][0]["actions"][0]
        self.assertEqual(observed["case_examples"][0]["stdin"],case["stdin"])
        self.assertEqual(observed["paired_examples"]["variant-1"]["submission_stdout"],sub)
        checked = entry["facts"][1]["actions"][0]["paired_examples"]["variant-1"]
        self.assertEqual((checked["from"],checked["check_status"],checked["case_id"]),
                         ("verification","semantic_match","case-0001"))
        self.assertEqual(checked["reference_stdout"],ref)
        self.assertEqual(checked["submission_stdout"],{"bytes":300,"text":"b"*256,"truncated":True})
        compact = self.memory._memory(True)["episodes"][0]
        retained = compact["facts"][1]["actions"][0]["paired_examples"]["variant-1"]
        self.assertEqual(len(retained["submission_stdout"]["text"]),96)
        self.assertEqual(retained["submission_stdout"]["bytes"],300)
        self.assertTrue(retained["submission_stdout"]["truncated"])

    def test_multiple_episodes_and_immutable_records(self):
        e1=self.close(reply([hypothesis()]))
        saved=(self.root/"agent/episodes/001/handoff.json").read_bytes()
        e1["model_interpretation"]["hypotheses"][0]["lesson"]="mutation by caller"
        self.state["pending_count"]=1
        self.add_case(3,"case-0002")
        e2=self.close(reply([hypothesis(3, evidence_refs=["call:1","case-0002"])]),3,3,2)
        self.assertFalse(e2["fallback"])
        self.assertEqual((self.root/"agent/episodes/001/handoff.json").read_bytes(),saved)
        entries=json.loads((self.root/"agent/hypotheses.json").read_bytes())["episodes"]
        self.assertEqual([r["episode_id"] for r in entries],[1,2])
        self.assertEqual(entries[0]["state_at_close"]["pending_count"],0)
        self.assertNotIn("mutation by caller",str(entries))
        with self.assertRaises(ValueError):
            self.close(reply([hypothesis()]))
        other=SimpleNamespace(context=self.tools.context,files=Artifacts(self.root/"separate-task"),
                              engine=SimpleNamespace(cases={},checker_sha256=None))
        other_memory=EpisodeMemory(other)
        initial=json.loads(other_memory.summary_messages(episode_id=1,transcript=[],trigger=self.trigger,state={},
                                     first_call=1,last_call=1)[1]["content"])
        self.assertEqual(initial["episode_memory"]["episodes"],[])
        self.assertEqual(initial["completed_episode"]["facts"],[])

    def test_replayed_search_and_verification_report_only_the_original_execution(self):
        files = self.tools.files
        search = {"name": "test_input", "tool_call_id": "draw", "arguments": '{"stdin":"ab"}',
                  "result": {"status": "ok", "tested": 1, "duplicates": 0}}
        verify = {"name": "verify_candidates", "tool_call_id": "inspect", "arguments": "{}",
                  "result": {"status": "ok", "results": [{"target": "variant-1", "status": "semantic_match"}]}}
        for number, action in enumerate((search, verify, search, verify), 1):
            folder = f"agent/calls/{number:03}"
            files.json(f"{folder}/metadata.json", {"status": "received", "request_kind": "search"})
            files.json(f"{folder}/tool-01.json", {**action, "replayed": number > 2})
        boundary = dict(episode_id=1, transcript=self.transcript, trigger=self.trigger, state=self.state,
                        first_call=1, last_call=4)
        summary = json.loads(self.memory.summary_messages(**boundary)[1]["content"])["completed_episode"]
        self.close(first=1, last=4, error="malformed_response")
        restarted = self.memory.restart_messages(state=self.state, trigger=self.trigger)
        for provider in ("hse", "openrouter"):
            wire, _ = request_view(restarted, self.state, provider)
            episode = json.loads(wire[1]["content"])["episode_memory"]["episodes"][0]
            for view in (summary, episode):
                actions = [turn["actions"][0] for turn in view["facts"]]
                self.assertEqual([a["status"] for a in actions], ["ok", "ok", "replayed", "replayed"])
                self.assertEqual(sum(a.get("tested", 0) for a in actions), 1)
                self.assertEqual(sum(len(a.get("checks", [])) for a in actions), 1)
                self.assertEqual(actions[2]["replay_of"], actions[0]["ref"])
                self.assertEqual(actions[3]["replay_of"], actions[1]["ref"])

    def test_advisory_notes_survive_missing_fields_and_imprecise_references(self):
        notes = [
            {"approach": "Enumerate mixed words."},
            {"mechanism": "Repeated characters", "source_refs": ["variant-1:700"],
             "evidence_refs": ["call:1, case-0001", "case-0030..case-0040"]},
        ]
        stored = self.close(reply(notes))
        self.assertFalse(stored["fallback"])
        self.assertEqual(json.loads(stored["model_interpretation"]["text"])["hypotheses"],
                         [{"approach": "Enumerate mixed words."}, {"mechanism": "Repeated characters"}])
        self.assertEqual(stored["facts"][0]["actions"][0]["cases"], ["case-0001"])

    def test_prose_and_partial_json_survive_two_restarts_on_the_same_target(self):
        notes = ["Uniform words matched. Try mixed words on variant-1.",
                 '{"observations": "Mixed words of length two matched; try length three']
        for index, note in enumerate(notes):
            number = 1 + 2*index
            if index:
                self.add_case(number, "case-0002")
            self.close(Reply(note, {}, finish_reason="length" if index else "stop"),
                       first=number, last=number, ep=index+1)
            fresh = self.memory.restart_messages(state=self.state, trigger=self.trigger)
            data = json.loads(fresh[1]["content"])
            self.assertEqual(data["submissions"], self.tools.context["submissions"])
            self.assertEqual(data["state"], self.state)
            self.assertEqual([ep["model_interpretation"]["text"] for ep in data["episode_memory"]["episodes"]],
                             notes[:index+1])

    def test_empty_unsafe_tools_and_transport_fallback(self):
        invalids = [
            (Reply('{"hypotheses":', {}, finish_reason="length"), None),
            (Reply("", {}, finish_reason="stop", tool_calls=[{"id":"bogus"}]), None),
            (Reply("   ", {}), None),
            (Reply('<think>hidden</think>', {}), None),
            (Reply('{"hypotheses":[]}', {}), None),
            (Reply('{"password":"synthetic-value"}', {}), None),
            (None, "rate_limit"),
        ]
        for i,(value,why) in enumerate(invalids):
            with self.subTest(index=i):
                mem=EpisodeMemory(SimpleNamespace(context=self.tools.context,engine=SimpleNamespace(cases={}),
                                  files=Artifacts(self.root/f"fresh-{i}")))
                folder=mem.files
                folder.json("agent/calls/001/metadata.json",{"call_id":1,"status":"received"})
                folder.json("agent/calls/001/tool-01.json",{"name":"test_input","arguments":'{"stdin":"xx"}',
                                                          "result":{"status":"invalid_request","error":"not observed"}})
                entry=mem.record(episode_id=1,transcript=self.transcript,trigger={},state={},first_call=1,
                                 last_call=1,summary_call=2,reply=value,error=why)
                self.assertTrue(entry["fallback"])
                self.assertIsNone(entry["model_interpretation"])
                self.assertTrue(entry["facts"][0]["actions"][0]["error"])
                self.assertNotIn("HIDDEN_MARK",str(entry))

    def test_checker_source_pinned_and_context_bound(self):
        code="def validate_input(stdin):\n    return True\n"
        key=sha256(code.encode()).hexdigest()
        self.tools.files.bytes(f"checker/{key}/source.py",code.encode())
        self.e.checker_sha256=key
        self.e.checker_ready=True
        self.e.solutions={"target-one":{"status":"verified"}}
        entry=self.close(reply([hypothesis()]))
        self.assertEqual(entry["checker_sha256"],key)
        base=self.memory.restart_messages(state=self.state,trigger=self.trigger)
        self.assertEqual(json.loads(base[1]["content"])["task_checker"]["source"],code)
        self.assertFalse(json.loads(base[1]["content"])["task_checker"]["frozen"])
        self.memory.max_context_bytes=100
        with self.assertRaisesRegex(HandoffContextError,"context_budget"):
            self.memory.restart_messages(state=self.state,trigger=self.trigger)
        self.assertEqual(len(self.memory.entries),1)
        self.tools.files.bytes(f"checker/{key}/source.py",b"altered")
        with self.assertRaisesRegex(HandoffContextError,"integrity"):
            self.memory.restart_messages(state=self.state,trigger=self.trigger)

    def test_compaction_keeps_all_hypotheses_generators_and_ranges(self):
        code="def generate(seed,count):\n    # "+"generator "*580+"\n    return [str(i) for i in range(count)]"
        for n in (1,3):
            artifact=f"agent/calls/{n:03}/tool-01.json"
            self.tools.files.json(f"agent/calls/{n:03}/metadata.json",{"status":"received"})
            self.tools.files.json(artifact,{"name":"run_generator","arguments":json.dumps({"python_code":code,"seed":7,"count":31}),
                                          "result":{"status":"ok","tested":1,"returned":31}})
            self.close(reply([hypothesis(n)]),n,n,(n+1)//2)
        detailed=self.memory.restart_messages(state=self.state,trigger=self.trigger)
        self.memory.max_context_bytes=wire_size(detailed)-1200
        small=self.memory.restart_messages(state=self.state,trigger=self.trigger)
        memory=json.loads(small[1]["content"])["episode_memory"]
        self.assertEqual(memory["view"],"compact")
        self.assertEqual([r["episode"] for r in memory["episodes"]],[1,2])
        self.assertEqual(len(memory["generator_sources"]),1)
        self.assertIn("range(count)",memory["generator_sources"][0]["parameter_expressions"])
        self.assertTrue(all(r["model_interpretation"]["hypotheses"] for r in memory["episodes"]))
        self.assertTrue(all(r["facts"][0]["actions"][0]["seed"]==7 for r in memory["episodes"]))
