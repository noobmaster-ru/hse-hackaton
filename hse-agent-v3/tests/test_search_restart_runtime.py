"""Completed native turns drive episode boundaries under one physical budget."""
from contextlib import ExitStack
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from harness.agent import run_agent
from harness.episodes import ProgressTracker
from harness.handoff import HandoffContextError
from harness.profile import PROMPT
from harness.runtime.openrouter import ProviderError, Reply
from tests.fixtures.session import CHECKER, GENERATOR, new_session
from tests.test_harness_agent import FakeClock, QueueProvider, answer, call


POLICY = {"enabled": True, "hard_turns": 2, "soft_turns": 4, "min_episode_turns": 3,
          "min_remaining_calls": 3, "min_remaining_seconds": 0, "max_context_bytes": 262144}


def search(cid, stdin):
    return answer(call(cid, "test_input", {"stdin": stdin}))


def summary_reply(ref="call:1"):
    entry = {"targets":["shared"], "mechanism":"Repeated-letter coverage", "approach":"Repeated a single letter",
             "tested_scope":"Uniform strings", "observations":"The observed programs agreed on the reported input.",
             "lesson":"Try a nonuniform word.", "evidence_refs":[ref], "status":"unproductive_within_budget"}
    text=json.dumps({"hypotheses":[entry]})
    return Reply(text, {"prompt_tokens":2}, finish_reason="stop",
                 envelope={"choices":[{"message":{"role":"assistant","content":text},"finish_reason":"stop"}]})


def final():
    return Reply("Complete.", {}, finish_reason="stop")


def stall():
    return [search("shared","aa\n"), search("repeat","aa\n"), search("again","aa\n")]


class TrackerTests(unittest.TestCase):
    def setUp(self):
        self.tracker=ProgressTracker(POLICY)
        self.state={"open_targets":["a","b"],"pending_by_target":{}}

    def turn(self, number, *, tested=1, ratio=0, candidate=False, status="ok", replayed=False, other=None):
        action={"tool":"run_generator","status":status,"tested":tested,"duplicates":int(not tested),
                "tested_targets":["a","b"] if tested else [], "family":"same-source",
                "samples":{"a":{"cpu":{"ratio":ratio,"case_id":"case-example"}}} if tested else {},
                "candidates":{"a":["wrong_answer"]} if candidate else {}, "verification":[], "replayed":replayed}
        return self.tracker.observe(number,[action,*([] if other is None else [other])],self.state,self.state,["a","b"])

    def test_soft_window_and_sustained_resource_signal_prevent_early_global_trigger(self):
        for i,value in enumerate((.05,.11,.24,.50),1):
            self.assertIsNone(self.turn(i,ratio=value))
        self.assertEqual(self.tracker.last_signal,{"a":4})
        # One target's real growth deferred a trigger, without resetting the other target's window.
        reason=self.turn(5,ratio=.50)
        self.assertEqual(reason["reason"],"soft_stagnation")
        self.assertEqual(reason["targets"],["b"])
        self.assertEqual(reason["window"],[1,2,3,4,5])

        self.tracker=ProgressTracker(POLICY)
        for i,value in enumerate((.01,.4,.01,.4),1):
            reason=self.turn(i,ratio=value)
        self.assertEqual(reason["reason"],"soft_stagnation")
        self.assertNotIn("a",self.tracker.last_signal)

    def test_multiple_tools_one_turn_and_protocol_or_helper_errors_independent(self):
        duplicate={"tool":"test_input","status":"duplicate_input","tested":0,"duplicates":1,
                   "tested_targets":[],"samples":{},"candidates":{},"verification":[],"replayed":False}
        self.assertIsNone(self.turn(1,other=duplicate))
        self.assertIsNone(self.turn(2,tested=0,status="invalid_request"))
        self.assertIsNone(self.turn(3,tested=0,status="no_new_inputs",other=duplicate))
        reason=self.turn(4,tested=0,status="duplicate_generator",replayed=True)
        self.assertEqual((reason["reason"],reason["window"]),("hard_stagnation",[3,4]))
        self.tracker.reset()
        self.assertEqual(self.tracker.turns,[])
        self.assertIsNone(self.turn(10,candidate=True))

    def test_productive_target_cannot_hide_another_stale_target_forever(self):
        for i in range(1,9):
            signal=self.turn(i,candidate=True)
            if i<8:
                self.assertIsNone(signal)
        self.assertEqual((signal["reason"],signal["targets"]),("soft_stagnation",["b"]))
        # A direct input does not establish a comparable resource series via a source hash.
        act={"tool":"test_input","samples":{"a":{"cpu":{"ratio":.1}}},"family":"direct"}
        for r in (.05,.1,.25,.6):
            act["samples"]["a"]["cpu"]["ratio"]=r
            self.assertFalse(self.tracker.resource_signals(act))

    def test_valid_action_breaks_the_invalid_argument_streak_in_a_multi_tool_turn(self):
        self.assertIsNone(self.turn(1, tested=0, status="invalid_request"))
        self.assertIsNone(self.turn(2, tested=0, status="invalid_request"))
        valid = {"tool": "test_input", "status": "ok", "tested": 1, "tested_targets": ["a"],
                 "samples": {}, "candidates": {}, "verification": [], "replayed": False}
        self.assertIsNone(self.turn(3, tested=0, status="invalid_request", other=valid))
        self.assertIsNone(self.turn(4, tested=0, status="invalid_request"))
        reason = self.turn(5, tested=0, status="invalid_request")
        self.assertEqual((reason["reason"], reason["window"], reason["hard_turns"]),
                         ("invalid_tool_arguments", [4, 5], 0))


class RestartTests(unittest.TestCase):
    def run_session(self, root, replies, *, budget=30, policy=None, extra=None):
        provider=QueueProvider(*replies)
        with ExitStack() as stack:
            engine, tools = new_session(root, stack)
            stats=run_agent(tools,provider=provider,max_calls=budget,restart_config=POLICY if policy is None else policy,
                            model_config={"max_wall_seconds":15,"request_interval_seconds":0,**(extra or {})})
            return stats,engine,provider.requests

    def test_bad_arguments_after_valid_input_restart_and_preserve_diagnostics(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            replies = [search("first", "aa\n"), answer(call("bad1", "test_input", {})),
                       answer(call("bad2", "test_input", {})), summary_reply(),
                       search("repaired", "bb\n"), final()]
            stats, engine, requests = self.run_session(root, replies)
            self.assertEqual((stats["argument_errors"], stats["restarts"], engine.report()["unique_inputs"]),
                             (2, 1, 2))
            journal = json.loads((root / "agent/hypotheses.json").read_bytes())["episodes"][0]
            self.assertEqual(journal["trigger"]["reason"], "invalid_tool_arguments")
            self.assertEqual(journal["trigger"]["window"], [2, 3])
            self.assertEqual(journal["facts"][-1]["actions"][0]["status"], "invalid_request")
            self.assertIn("episode_memory", json.loads(requests[4]["messages"][1]["content"]))

    @patch("harness.agent.time", new_callable=FakeClock)
    def test_technical_restart_before_first_case_is_bounded_and_ignores_transport(self, clock):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            invalid = [answer(call(f"invalid{i}", "test_input", {})) for i in range(6)]
            replies = [invalid[0], ProviderError("busy", http_status=429, retry_after="0"),
                       *invalid[1:3], summary_reply(), *invalid[3:]]
            stats, engine, _ = self.run_session(root, replies)
            self.assertEqual((stats["llm_calls"], stats["summary_calls"], stats["provider_errors"]), (8, 1, 1))
            self.assertEqual((stats["stop_reason"], engine.report()["unique_inputs"]),
                             ("repeated_invalid_tool_arguments", 0))
            journal = json.loads((root / "agent/hypotheses.json").read_bytes())["episodes"][0]
            self.assertEqual(journal["trigger"]["search_turns"], 0)
            self.assertEqual(journal["trigger"]["window"], [1, 3, 4])

    def test_repeated_invalid_tools_still_allow_pending_verification_after_summary_cap(self):
        with tempfile.TemporaryDirectory() as path:
            invalid = [answer(call(f"bad{i}", "test_input", {})) for i in range(6)]
            replies = [search("candidate", "ab\n"), *invalid[:3], summary_reply(), *invalid[3:],
                       answer(call("check", "verify_candidates", {"python_code": CHECKER})), final()]
            stats, engine, requests = self.run_session(Path(path), replies, budget=10)
            self.assertEqual((stats["summary_calls"], stats["pending_verification_graces"]), (1, 2))
            self.assertEqual(requests[8]["tool_choice"]["function"]["name"], "verify_candidates")
            verified = json.loads((Path(path) / "agent/calls/009/tool-01.json").read_bytes())
            self.assertEqual(verified["result"]["results"][0]["status"], "semantic_match")
            self.assertEqual(engine.report()["locally_verified_pairs"], 0)

    def test_two_restarts_fresh_wire_task_wide_facts_and_episode_scoped_native_id(self):
        for provider,model in (("openrouter","qwen/qwen3-coder-next"),("hse","Qwen/Qwen3-Coder-Next")):
            with self.subTest(provider=provider), tempfile.TemporaryDirectory() as path:
                root=Path(path)
                replies=[*stall(), summary_reply(), search("shared","bb\n"),search("shared","bb\n"),
                         search("again","bb\n"),answer(call("ignored","test_input",{"stdin":"never-executed\n"})),
                         answer(call("shared","run_generator",{"python_code":GENERATOR,"count":1,"seed":0})),
                         answer(call("verify","verify_candidates",{"python_code":CHECKER})),final()]
                stats, engine, requests = self.run_session(root,replies,extra={"provider":provider,"model":model})
                self.assertEqual((stats["llm_calls"],stats["summary_calls"],stats["search_calls"]), (11,2,9))
                self.assertEqual((stats["restarts"],stats["summary_fallbacks"]),(2,1))
                self.assertEqual((engine.report()["unique_inputs"],engine.report()["locally_verified_pairs"]),(3,1))
                self.assertEqual(engine.report()["solutions"]["p-good"]["status"],"open")
                for i in (3,7):
                    self.assertNotIn("tools",requests[i])
                    self.assertNotIn("tool_choice",requests[i])
                examples = PROMPT.with_name("search-few-shots.md").read_text()
                for index, request in enumerate(requests):
                    occurrences = sum((message.get("content") or "").count(examples)
                                      for message in request["messages"])
                    self.assertEqual(occurrences, 0 if index in (3, 7) else 1)
                initial=json.loads(requests[0]["messages"][1]["content"])
                for i,n in ((4,1),(8,2)):
                    self.assertEqual([m["role"] for m in requests[i]["messages"]],["system","user"])
                    next_context=json.loads(requests[i]["messages"][1]["content"])
                    self.assertEqual(next_context["submissions"],initial["submissions"])
                    self.assertEqual(next_context["reference"],initial["reference"])
                    self.assertEqual(next_context["statement"],initial["statement"])
                    self.assertEqual(len(next_context["episode_memory"]["episodes"]),n)
                    self.assertEqual(next_context["state"]["remaining_physical_requests"],30-i)
                    self.assertEqual(requests[i]["tools"],requests[0]["tools"])
                self.assertTrue(json.loads((root/"agent/calls/006/tool-01.json").read_bytes())["replayed"])
                first_after=json.loads((root/"agent/calls/005/tool-01.json").read_bytes())
                self.assertFalse(first_after.get("replayed",False))
                self.assertEqual(first_after["episode_id"],2)
                journal=json.loads((root/"agent/hypotheses.json").read_bytes())["episodes"]
                self.assertFalse(journal[0]["fallback"])
                self.assertEqual(journal[1]["fallback_reason"],"unexpected_tool_call")
                transcripts=[json.loads(p.read_bytes()) for p in sorted(root.glob("agent/episodes/*/messages.json"))]
                self.assertEqual(sum(transcripts,[]),json.loads((root/"agent/messages.json").read_bytes()))

    @patch("harness.agent.time", new_callable=FakeClock)
    def test_summary_retry_shares_transport_budget_and_preserves_reserve(self, clock):
        with tempfile.TemporaryDirectory() as path:
            stats,_,requests=self.run_session(Path(path),[*stall(),ProviderError("busy",http_status=429,retry_after="0"),
                                                       summary_reply(),final()])
            self.assertEqual((stats["llm_calls"],stats["summary_calls"],stats["provider_errors"]),(6,2,1))
            self.assertEqual(stats["restarts"],1)
            replay=json.loads((Path(path)/"agent/calls/005/metadata.json").read_bytes())
            self.assertEqual((replay["retry_of"],replay["episode_id"],replay["request_kind"]),(4,1,"episode_summary"))
            self.assertEqual(requests[3]["model"],requests[4]["model"])
            self.assertNotIn("tools",requests[4])
        with tempfile.TemporaryDirectory() as path:
            stats,_,req=self.run_session(Path(path),[*stall(),ProviderError("busy",http_status=429),final()],budget=6)
            self.assertEqual((stats["summary_calls"],stats["summary_fallbacks"],stats["search_calls"]),(1,1,4))
            self.assertIn("tools",req[-1])

    def test_last_requests_and_case_budget_skip_summary(self):
        with tempfile.TemporaryDirectory() as path:
            stats,_,requests=self.run_session(Path(path),[*stall(),final()],budget=4)
            self.assertTrue(all("tools" in r for r in requests))
            self.assertEqual(stats["restart_skips"],{"call_reserve":1})
        with tempfile.TemporaryDirectory() as path, ExitStack() as stack:
            root=Path(path)
            e,tools=new_session(root,stack)
            e.max_cases=1
            p=QueueProvider(search("one","aa\n"))
            stats=run_agent(tools,provider=p,max_calls=30,model_config={"request_interval_seconds":0},
                            restart_config=POLICY)
            self.assertEqual((stats["stop_reason"],stats["summary_calls"]),("case_budget",0))

    def test_unavailable_fresh_context_keeps_original_dialogue_and_disables_repeated_attempts(self):
        with tempfile.TemporaryDirectory() as path, patch("harness.handoff.EpisodeMemory.restart_messages",
                                                          side_effect=HandoffContextError("context_budget")):
            stats, _, requests=self.run_session(Path(path),[*stall(),summary_reply(),search("extra","aa\n"),final()])
            self.assertEqual((stats["summary_calls"],stats["restarts"],stats["restart_contexts_prepared"]),(1,0,0))
            self.assertGreater(len(requests[4]["messages"]),2)
            self.assertEqual(stats["restart_attempts"],1)

    def test_quota_and_cancel_during_summary_save_old_episode_without_phantom_fresh_request(self):
        with tempfile.TemporaryDirectory() as path:
            stats,_,req=self.run_session(Path(path),[*stall(),ProviderError("quota",http_status=402)])
            self.assertEqual((stats["stop_reason"],stats["llm_calls"],stats["restarts"]),("insufficient_quota",4,0))
            self.assertNotIn("tools",req[-1])
            self.assertTrue((Path(path)/"agent/episodes/001/messages.json").is_file())
        with tempfile.TemporaryDirectory() as path:
            def cancel(_):
                raise KeyboardInterrupt
            with self.assertRaises(KeyboardInterrupt):
                self.run_session(Path(path),[*stall(),cancel])
            root=Path(path)
            stats=json.loads((root/"agent/summary.json").read_bytes())
            meta=json.loads((root/"agent/calls/004/metadata.json").read_bytes())
            self.assertEqual((stats["stop_reason"],stats["summary_calls"],stats["restarts"]),("cancelled",1,0))
            self.assertEqual(meta["status"],"cancelled")
            self.assertEqual(json.loads((root/"agent/messages.json").read_bytes()),
                             json.loads((root/"agent/episodes/001/messages.json").read_bytes()))

    def test_pending_gets_one_verify_chance_then_restarts_even_with_failed_checker(self):
        with tempfile.TemporaryDirectory() as path:
            root=Path(path)
            attempts=[search("p", "ab\n"),search("q", "ab\n"),search("r", "ab\n"),
                      answer(call("failed", "verify_candidates", {"python_code":"broken"})),
                      summary_reply(),answer(call("fixed","verify_candidates",{"python_code":CHECKER})),final()]
            stats,engine,requests=self.run_session(root,attempts)
            self.assertEqual((stats["pending_verification_graces"],stats["restarts"]),(1,1))
            self.assertEqual(requests[3]["tool_choice"]["function"]["name"],"verify_candidates")
            self.assertNotIn("tools",requests[4])
            pending=json.loads(requests[5]["messages"][1]["content"])["state"]
            self.assertEqual(pending["pending_count"],1)
            self.assertFalse(pending["checker_ready"])
            self.assertEqual(engine.report()["locally_verified_pairs"],0)
            self.assertTrue(engine.checker_ready)

    def test_checker_source_global_generator_cache_and_closed_target_survive_restart(self):
        with tempfile.TemporaryDirectory() as path:
            root=Path(path)
            def gen(cid):
                return answer(call(cid,"run_generator",{"python_code":GENERATOR,"count":1,"seed":0}))
            sequence=[search("x","ab\n"),answer(call("first","verify_candidates",{"python_code":CHECKER})),
                      gen("g"),answer(call("confirm","verify_candidates",{})),gen("g2"),gen("g3"),
                      summary_reply(),gen("g"),final()]
            stats,engine,requests=self.run_session(root,sequence)
            self.assertEqual((stats["restarts"],engine.report()["locally_verified_pairs"]),(1,1))
            self.assertEqual(engine.report()["counts"]["checker_builds"],1)
            fresh=json.loads(requests[7]["messages"][1]["content"])
            self.assertEqual(fresh["state"]["checker_sha256"],engine.checker_sha256)
            self.assertFalse(fresh["task_checker"]["frozen"])
            self.assertEqual(fresh["task_checker"]["source"],CHECKER)
            self.assertEqual(fresh["state"]["verified_targets"],["variant-1"])
            row=json.loads((root/"agent/calls/008/tool-01.json").read_bytes())
            self.assertEqual(row["result"]["status"],"duplicate_generator")
            self.assertFalse(row.get("replayed",False))
            self.assertTrue((root/"solutions/p-bad/final_counterexample.in").is_file())

    def test_cancelled_multi_call_turn_has_complete_native_archive(self):
        with tempfile.TemporaryDirectory() as path, ExitStack() as stack:
            root=Path(path)
            _,tools=new_session(root,stack)
            dispatch=tools.dispatch
            def interrupt(name,args):
                if args["stdin"]=="interrupt":
                    raise KeyboardInterrupt
                return dispatch(name,args)
            tools.dispatch=interrupt
            packet=answer(*(call(k,"test_input",{"stdin":v}) for k,v in (
                ("a","aa\n"),("b","interrupt"),("c","not run"))))
            with self.assertRaises(KeyboardInterrupt):
                run_agent(tools,provider=QueueProvider(packet),max_calls=30,restart_config=POLICY,
                          model_config={"request_interval_seconds":0})
            transcript=json.loads((root/"agent/messages.json").read_bytes())
            tools=[m for m in transcript if m["role"]=="tool"]
            self.assertEqual([m["tool_call_id"] for m in tools],["a","b","c"])
            self.assertEqual([json.loads(m["content"])["status"] for m in tools],["ok","interrupted","skipped"])
            self.assertEqual(transcript,json.loads((root/"agent/episodes/001/messages.json").read_bytes()))

    def test_summary_on_expiring_deadline_cannot_start_another_physical_request(self):
        with tempfile.TemporaryDirectory() as path:
            clock=[100.]
            def delayed(_):
                clock[0]+=40
                return summary_reply()
            with patch("time.monotonic",side_effect=lambda:clock[0]):
                stats,_,requests=self.run_session(Path(path),[*stall(),delayed],extra={"max_wall_seconds":30})
            self.assertEqual((stats["llm_calls"],stats["restarts"],stats["stop_reason"]),(4,0,"wall_budget"))
            self.assertEqual(len(requests),4)

    def test_disabled_profile_keeps_native_context_and_search_only(self):
        with tempfile.TemporaryDirectory() as p:
            stats,_,requests=self.run_session(Path(p),[*stall(),final()],policy={"enabled":False})
            self.assertEqual((stats["summary_calls"],stats["restarts"]),(0,0))
            self.assertTrue(all("tools" in r for r in requests))
            self.assertNotIn("episode_memory",json.loads(requests[-1]["messages"][1]["content"]))
