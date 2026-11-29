"""Focused episodes share one constructive contest task, with a distinct finite budget."""
from contextlib import ExitStack
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from harness import batch
from harness.agent import run_agent
from harness.handoff import EpisodeMemory, HandoffContextError
from harness.history import wire_size
from harness.runtime.sandbox import Deadline
from harness.runtime.requests import RequestTimeout
from harness.profile import PROMPT
from harness.runtime.config import ROOT, configuration
from harness.runtime.openrouter import ProviderError, Reply
from tests.fixtures.session import CHECKER, CORRECT, REFERENCE, SUBMISSION, new_session
from tests.test_harness_agent import FakeClock, answer, call
from tests.test_harness_batch import make_task


RESTART = {"enabled": True, "hard_turns": 1, "soft_turns": 4, "min_episode_turns": 1,
           "min_remaining_calls": 3, "min_remaining_seconds": 0, "max_context_bytes": 262144}
TARGET = {"enabled": True, "min_general_restarts": 2, "max_calls": 16, "max_cases_per_task": 10,
          "task_seconds": 60, "max_episode_turns": 2}


class Script:
    name = "scripted"

    def __init__(self, behavior, note):
        self.requests = []
        self.behavior = behavior
        self.note = note

    def complete(self, request):
        self.requests.append(request)
        if not request.get("tools"):
            return Reply(self.note, {}, finish_reason="stop")
        data = json.loads(request["messages"][1]["content"])
        result = self.behavior(data, len(self.requests))
        if isinstance(result, str):
            return answer(call("action-" + str(len(self.requests)), "test_input", {"stdin": result}))
        return result


class TargetEpisodes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.core, self.tools = new_session(self.root, stack)
        self.clock = FakeClock()
        self.clock.now = time.monotonic()
        timer = patch("harness.agent.time", self.clock)
        timer.start()
        self.addCleanup(timer.stop)

    def run_script(self, fn, target=None, restart=None, note="Uniform words matched. Try a mixed word."):
        self.provider = Script(fn, note)
        return run_agent(self.tools, provider=self.provider, max_calls=25,
                         model_config={"request_interval_seconds": 0, "max_wall_seconds": 100},
                         restart_config={**RESTART, **(restart or {})}, target_config={**TARGET, **(target or {})})

    def test_focus_wire_rotation_incidental_check_and_retry(self):
        focused_attempts = 0
        def behavior(data, call_no):
            nonlocal focused_attempts
            alias = data.get("focused_target")
            if alias:
                focused_attempts += 1
                if focused_attempts == 1:
                    raise ProviderError("temporarily busy", http_status=429)
                if data["state"]["pending_count"]:
                    return answer(call("check", "verify_candidates", {"python_code": CHECKER}))
                if alias == "variant-2":
                    return "abb\n"
            return "aa\n"
        stats = self.run_script(behavior)
        diag = stats["target_search"]
        self.assertEqual((diag["general_restarts"],diag["base_calls"],diag["target_calls"]), (2,6,16))
        self.assertEqual(diag["focus_history"][:3], ["variant-1","variant-2","variant-2"])
        self.assertNotIn("variant-1", diag["focus_history"][1:])
        self.assertEqual((stats["llm_calls"], stats["retry_calls"], stats["recovered_requests"]), (22,1,1))
        self.assertEqual((len(self.core.cases), self.core.counts["search_reference_executions"]), (2,2))
        self.assertEqual(self.core.solutions["p-bad"]["status"], "verified")
        self.assertEqual(self.core.solutions["p-good"]["status"], "open")
        self.assertEqual((diag["base_cases"],diag["target_cases"]), (1,1))
        examples = PROMPT.with_name("search-few-shots.md").read_text()
        for n, req in enumerate(self.provider.requests, 1):
            messages = req["messages"]
            data = json.loads(messages[1]["content"])
            meta = json.loads((self.root/f"agent/calls/{n:03d}/metadata.json").read_bytes())
            self.assertEqual(sum((m.get("content") or "").count(examples) for m in messages), int(bool(req.get("tools"))))
            self.assertEqual(data["reference"]["source"], REFERENCE.decode())
            if n <= 6:
                self.assertEqual(set(data["submissions"]), {"variant-1","variant-2"})
                self.assertEqual(meta["search_mode"],"general")
                self.assertEqual(data["state"]["remaining_physical_requests"], 26-n)
                continue
            alias = meta["focused_target"]
            self.assertEqual(meta["search_mode"], "target")
            self.assertEqual(list(data["submissions"]), [alias])
            self.assertEqual(data["submissions"][alias]["source"], (SUBMISSION if alias=="variant-1" else CORRECT).decode())
            self.assertEqual(data["state"]["remaining_physical_requests"], 23-n)
            if req.get("tools"):
                self.assertEqual(data["state"]["focused_target"], alias)
            if meta.get("first_search_in_episode"):
                self.assertEqual([m["role"] for m in messages],["system","user"])
                self.assertEqual(len(data["episode_memory"]["episodes"]),meta["episode_id"]-1)
        good = self.core.solutions["p-bad"]
        verification = json.loads((self.root/good["verification"]).read_bytes())
        self.assertEqual(verification["origin"]["focused_target"], "variant-2")
        progress = json.loads((self.root / "agent/episodes/005/progress.json").read_bytes())
        self.assertTrue(any(t["incidental_confirmations"] == ["variant-1"] for t in progress))
        previous = json.loads((self.root / "agent/episodes/003/handoff.json").read_bytes())
        self.assertEqual(previous["state_at_close"]["remaining_physical_requests"], 19)

    def test_focused_memory_redacts_full_other_sources_but_retains_ambiguous_notes(self):
        note = {"hypotheses":[{"targets":["variant-999"],"mechanism":"Keep this uncertain alias."},
                              {"targets":["variant-2"],"mechanism":"Clearly scoped to second implementation."}],
                "unresolved":[f"The other file said:\n{CORRECT.decode()}"]}
        self.run_script(lambda data,n:"aa\n", note=json.dumps(note))
        wire = next(json.loads(r["messages"][1]["content"]) for r in self.provider.requests
                    if r.get("tools") and "focused_target" in json.loads(r["messages"][1]["content"]))
        self.assertEqual(wire["focused_target"],"variant-1")
        memory = wire["episode_memory"]["episodes"][0]["model_interpretation"]
        self.assertEqual([h["targets"] for h in memory["hypotheses"]],[["variant-999"]])
        self.assertIn("[other submission source omitted]", memory["unresolved"][0])
        self.assertNotIn(CORRECT.decode().strip(),memory["unresolved"][0])
        stored=json.loads((self.root/"agent/episodes/001/handoff.json").read_bytes())
        self.assertEqual(stored["model_interpretation"],note)

    def test_focused_model_finish_rotates_after_one_reminder(self):
        def decline_first(data,n):
            if data.get("focused_target")=="variant-1":
                return Reply("The program seems correct.", {}, finish_reason="stop")
            return "aa\n"
        stats=self.run_script(decline_first)
        self.assertEqual(stats["target_search"]["focus_history"][:2],["variant-1","variant-2"])
        self.assertEqual(stats["target_search"]["target_calls"],16)
        self.assertTrue(any(json.loads(r["messages"][1]["content"]).get("focused_target")=="variant-2"
                            for r in self.provider.requests if r.get("tools")))

    def test_failed_wire_preparation_charges_reserve_but_does_not_claim_a_search(self):
        factory=EpisodeMemory.restart_messages
        def reject(instance, *, state, trigger, focus=None):
            if focus:
                raise HandoffContextError("context_budget: scripted test")
            return factory(instance, state=state, trigger=trigger, focus=focus)
        with patch.object(EpisodeMemory,"restart_messages",reject):
            stats=self.run_script(lambda data,n:"aa\n")
        diag=stats["target_search"]
        self.assertEqual(stats["stop_reason"],"context_budget")
        self.assertEqual((diag["status"],diag["base_calls"],diag["target_calls"]),
                         ("reserve_without_focused_reply",6,1))
        self.assertIsNone(diag["first_target_reply"])
        self.assertEqual(diag["focus_history"],[])
        last=self.provider.requests[-1]
        self.assertNotIn("tools",last)
        data=json.loads(last["messages"][1]["content"])
        self.assertEqual(data["state"]["focused_target"],data["focused_target"])
        self.assertEqual(list(data["submissions"]),[data["focused_target"]])

    def test_last_base_case_can_trigger_extra_cases_and_time(self):
        self.core.max_cases = 3
        def fresh(data, n):
            self.clock.sleep(10)
            return chr(97 + n) + "\n"
        stats = self.run_script(fresh, target={"max_cases_per_task": 2, "task_seconds": 90},
                                restart={"soft_turns": 1})
        diag = stats["target_search"]
        self.assertEqual((stats["stop_reason"],diag["base_cases"],diag["target_cases"]), ("case_budget",3,2))
        self.assertEqual(diag["general_restarts"], 2)
        self.assertEqual(self.tools.deadline, self.core.deadline)
        self.assertTrue(all(box.end == self.core.deadline for box in self.core.boxes.values()))

    def test_target_wall_deadline_and_general_only_finish(self):
        def expire(data, n):
            if data.get("focused_target"):
                self.clock.sleep(5)
            return "aa\n"
        stats = self.run_script(expire, target={"task_seconds": 3})
        self.assertEqual(stats["stop_reason"], "wall_budget")
        self.assertEqual(stats["target_search"]["target_cases"], 0)

    def test_model_finish_enters_reserved_phase_without_faking_stagnation(self):
        def finish(data,n):
            return Reply("All finished.",{},finish_reason="stop") if n < 3 else "aa\n"
        stats = self.run_script(finish)
        diag = stats["target_search"]
        self.assertEqual((diag["base_calls"], diag["target_calls"]), (1, 16))
        self.assertEqual(diag["transition"]["reason"], "model_finished")
        self.assertEqual(stats["finish_reminders"], 0)
        self.assertEqual(diag["status"], "entered")
        self.assertEqual(stats["target_search"]["general_restarts"], 0)


    def test_call_cap_before_stagnation_and_compile_error_exclusion(self):
        self.core.solutions["p-good"]["status"] = "error"
        provider = Script(lambda data,n: "aa\n", "Boundary values matched")
        stats = run_agent(self.tools, provider=provider, max_calls=1,
                          model_config={"request_interval_seconds": 0},
                          target_config={**TARGET,"max_calls":4}, restart_config=RESTART)
        diag = stats["target_search"]
        self.assertEqual(diag["transition"]["reason"], "llm_call_budget")
        self.assertEqual((diag["base_calls"],diag["target_calls"]), (1,4))
        self.assertEqual(set(diag["focus_history"]), {"variant-1"})

    def test_wall_cap_and_heavy_first_focus_get_distinct_time_slices(self):
        def work(data,n):
            if "focused_target" not in data:
                self.clock.sleep(101)
            elif data["focused_target"] == "variant-1":
                self.clock.sleep(32)
            return "aa\n"
        stats = self.run_script(work)
        diag = stats["target_search"]
        self.assertEqual(diag["transition"]["reason"], "wall_budget")
        self.assertEqual(diag["focus_history"][:2], ["variant-1","variant-2"])
        # The loop refused the first two stale calls; only a target with time ran the case.
        self.assertGreater(diag["target_cases"], 0)
        expired = json.loads((self.root / "agent/calls/001/tool-01.json").read_text())
        self.assertEqual(expired["result"]["reason"], "wall_budget")

    def test_http_request_interrupted_by_base_clock_unlocks_target_reserve(self):
        def work(data,n):
            if "focused_target" not in data:
                self.clock.sleep(101)
                raise RequestTimeout("base timer expired")
            return "aa\n"
        stats = self.run_script(work)
        self.assertEqual(stats["target_search"]["transition"]["reason"],"wall_budget")
        self.assertEqual(stats["provider_failure_counts"],{"request_timeout":1})
        self.assertEqual(stats["target_search"]["base_calls"],1)

    def test_sandbox_deadline_unlocks_reserved_search(self):
        dispatch = self.tools.dispatch
        def expire_once(name,args):
            if self.tools.call_origin["search_mode"] == "general":
                raise Deadline()
            return dispatch(name,args)
        with patch.object(self.tools,"dispatch",side_effect=expire_once):
            stats=self.run_script(lambda data,n:"aa\n")
        self.assertEqual(stats["target_search"]["transition"]["reason"],"wall_budget")
        self.assertIn("variant-2",stats["target_search"]["focus_history"])
        saved = json.loads((self.root / "agent/episodes/001/messages.json").read_text())
        self.assertEqual(json.loads(saved[-1]["content"])["reason"], "wall_budget")

    def test_zero_base_calls_enters_focus_without_summary_or_phantom_general_request(self):
        provider = Script(lambda data,n:"aa\n", "Check the endpoint")
        stats = run_agent(self.tools, provider=provider, max_calls=0, restart_config=RESTART,
                          target_config={**TARGET,"max_calls":2},model_config={"request_interval_seconds":0})
        self.assertEqual((stats["target_search"]["base_calls"],stats["target_search"]["target_calls"]),(0,2))
        self.assertEqual([json.loads(r["messages"][1]["content"])["focused_target"] for r in provider.requests],
                         ["variant-1","variant-2"])

    def test_case_boundary_with_pending_and_context_recovery_for_summary_and_focus(self):
        self.core.max_cases = 1
        rejected = {}
        def work(data,n):
            if data.get("focused_target") and data["state"]["pending_count"]:
                return answer(call("verify","verify_candidates",{"python_code":CHECKER}))
            return "ab\n"
        provider = Script(work,"Mixed words produced two different outputs")
        normal = provider.complete
        def reject_once(request):
            data = json.loads(request["messages"][1]["content"])
            kind = "summary" if not request.get("tools") else "focused" if data.get("focused_target") else None
            if kind and kind not in rejected:
                rejected[kind] = len(provider.requests)
                provider.requests.append(request)
                raise ProviderError("too large", http_status=413)
            return normal(request)
        provider.complete = reject_once
        stats = run_agent(self.tools,provider=provider,max_calls=20,model_config={"request_interval_seconds":0},
                          restart_config=RESTART,target_config=TARGET)
        self.assertEqual(stats["target_search"]["transition"]["reason"],"case_budget")
        self.assertEqual(stats["context_recoveries"],2)
        self.assertEqual(set(rejected),{"summary","focused"})
        for n in rejected.values():
            previous, smaller = provider.requests[n:n+2]
            self.assertLess(wire_size(smaller), wire_size(previous))
            for field in ("statement","submissions","reference"):
                self.assertEqual(json.loads(smaller["messages"][1]["content"])[field],
                                 json.loads(previous["messages"][1]["content"])[field])
        first = rejected["focused"] + 1
        self.assertEqual(provider.requests[first]["tool_choice"]["function"]["name"], "verify_candidates")

    def test_api_quota_does_not_activate_reserve(self):
        def unavailable(data, n):
            raise ProviderError("quota exhausted", http_status=402)
        stats = self.run_script(unavailable)
        self.assertEqual(stats["stop_reason"],"insufficient_quota")
        self.assertIsNone(stats["target_search"]["transition"])


class TargetBatch(unittest.TestCase):
    def test_focus_share_is_separate_from_base_allowance(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "data"
            data.mkdir()
            for name in ("a", "b", "c"):
                make_task(data, name)
            cfg = root / "test.json"
            cfg.write_text(json.dumps({"target_search": {"enabled": True, "max_calls": 8}}))
            allowances = []
            def search(task,cfg,files,trace,allowance,args,*,pacing):
                allowances.append((allowance,args.target_allowance))
                charges = (["general"] * (1 if task.problem_id=="a" else allowance)
                           + ["target"] * args.target_allowance)
                for n,mode in enumerate(charges,1):
                    files.json(f"agent/calls/{n:03}/request.json",{})
                    files.json(f"agent/calls/{n:03}/metadata.json",{"search_mode":mode})
                return {"status":"inconclusive","stop_reason":"llm_call_budget"}
            with patch.object(batch, "search", side_effect=search):
                rc=batch.main(["--dataset",str(data),"--llm","hse-coder-next","--max-calls","12",
                               "--config",str(cfg),"--runs-dir",str(root/"runs")])
            self.assertEqual(rc,0)
            self.assertEqual(allowances,[(4,3),(5,3),(6,2)])
            result=json.loads(next((root/"runs").glob("*/result.json")).read_bytes())
            self.assertEqual((result["llm_calls"],result["base_calls"],result["target_calls"]), (20,12,8))

    def test_reject_first_stagnation_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg=Path(tmp)/"test.json"
            cfg.write_text(json.dumps({"target_search":{"enabled":True,"min_general_restarts":1}}))
            with self.assertRaisesRegex(ValueError,"at least two"):
                configuration(cfg)
            self.assertFalse(configuration(ROOT/"config.json")["target_search"]["enabled"])
