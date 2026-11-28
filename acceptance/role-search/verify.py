"""Exercise both launchers with a deterministic Chat Completions transport and real Docker."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from v2 import __main__ as single
from v2.collector import main as collect
from v2.generation import STRATEGIES
from v2.provider import OpenRouter, Reply

STATEMENT = "Read an integer n from 0 through 9. Print n. Time limit: 0.5 seconds. Memory limit: 128 MiB."
TARGET = """#include <cstdio>
#include <unistd.h>
int main() { int n; if (scanf("%d",&n)!=1) return 1;
if(n==1) usleep(180000); else if(n==1) return 1;
if(n==9) usleep(2000000);
printf("%d\\n", n == 2 ? 0 : n); }
"""
REFERENCE = "print(int(input()))\n"


def block(prompt, name):
    start = prompt.index("\n", prompt.index(name + " ("))
    marker, body = prompt[start+1:].split("\n", 1)
    return body.split("\n" + marker, 1)[0]


def respond(_transport, request):
    contract = request["response_format"]["json_schema"]
    name, props = contract["name"], contract["schema"]["properties"]
    prompt = request["messages"][-1]["content"]
    if name == "judge":
        cards = json.loads(block(prompt, "Candidate records"))
        selected = next((c for c in cards if c["comparison"].get("difference")), cards[0])
        value = {"selected_candidate_id": selected["candidate_id"]}
    elif name == "round_feedback":
        snap = json.loads(block(prompt, "Round observations"))
        records = snap["records"]
        subject = records[-1]["candidate_id"] if records else "No new input"
        value = {"comment": f"{subject} was observed. Does the adjacent value change its output?"}
    elif name == "knowledge_profile":
        value = {k: [] for k in props}
    else:
        assert block(prompt, "Reference source") == REFERENCE
        trials = json.loads(block(prompt, "Local attempts"))
        prior = json.loads(block(prompt, "Prior round feedback"))
        n = {"generate": 1, "boundary": 3, "compiler_guided": 4, "stress": 5,
             "knowledge_guided": 1, "differential": 6}[name]
        if prior.get("round"):
            n = (0 if trials else 9) if name == "boundary" else 2
        elif name == "differential" and len(json.loads(block(prompt, "Peer submissions"))) == 4 and trials:
            n = 2
        value = {"input": f" {n}\r\n", "hypothesis": "The equality branch may print zero for a nonzero input."}
        if name == "boundary":
            value = {"candidates": [value]}
        elif name == "stress":
            value = {"generator_code": f"import random\nprint(' ' + str({n} + random.Random(seed + case_index).randrange(1)), end='\\r\\n')",
                     "case_count": 2, "seed": 17, "target": "answer", "hypothesis": value["hypothesis"],
                     "selected_candidate_id": None}
        elif name == "compiler_guided":
            value["diagnostic_id"] = props["diagnostic_id"]["enum"][0]
        elif name == "differential":
            value.update(generator_code=None, case_count=None, seed=None, selected_candidate_id=None, peer_id=next(iter(json.loads(block(prompt, "Peer submissions")))))
        elif name == "knowledge_guided":
            fields = props["candidates"]["items"]["properties"]
            value.update(pattern_id=fields["pattern_id"]["enum"][0], recipe_id=None)
            value = {"candidates": [value]}
    return Reply(json.dumps(value), {})


def evidence(report, directory):
    selected = next(d for d in report["drafts"] if d["candidate_id"] == report["selected_candidate_id"])
    data = (directory / "candidate.input").read_bytes()
    assert data == (directory / selected["path"]).read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    check = report["final_check"]
    assert digest == selected["sha256"] == check["reference"]["input_sha256"] == check["sandbox"]["input_sha256"]
    assert check["path"] != selected["path"]
    assert check["comparison"]["verdict"] == "confirmed"
    assert selected["validation"]["status"] == "skipped" and report["validators"] == {}
    assert report["selected_comparison"]["verdict"] == "confirmed"
    return selected


def verify(out, image):
    out.mkdir(parents=True, exist_ok=False)
    (out / "task.txt").write_text(STATEMENT)
    (out / "ref.py").write_text(REFERENCE)
    members = []
    for i in range(5):
        filename = f"wrong-{i}.cpp"
        (out / filename).write_text(TARGET + f"// member {i}\n")
        members.append(dict(problem_id="1", target_id=f"1-{i+1}", submission=filename, statement="task.txt",
                            reference="ref.py", comparison="tokens"))
    config = json.loads((ROOT / "profile.json").read_bytes())
    config["sandbox"]["image"] = image
    config["tracing"]["enabled"] = False
    config["knowledge"] = {"path": str(ROOT / "knowledge_trickybugs")}
    profile = out / "profile.json"
    totals = []
    for rounds, group_size, all_roles in ((3, 2, True), (2, 2, True), (1, 5, False)):
        state = out / f"state-{rounds}"
        manifest, dataset = out / "manifest.json", out / f"group-{rounds}.jsonl"
        config["generation"].update(max_rounds=rounds, strategies={k: all_roles or k == "differential" for k in STRATEGIES})
        profile.write_text(json.dumps(config))
        manifest.write_text(json.dumps(members[:group_size]))
        collect([str(manifest), str(dataset), "--config", str(profile), "--state", str(state)])
        rows = [json.loads(line) for line in dataset.read_text().splitlines()]
        assert [r["target_id"] for r in rows] == [m["target_id"] for m in members[:group_size]]
        for path in sorted(state.glob("runs/*/report.json")):
            report = json.loads(path.read_text())
            assert not report.get("error"), report.get("error")
            cached = report["target_id"] != "1-1"
            expected = 0 if cached else 12 if all_roles else 1
            assert len(report["exchanges"]) == report["feedback_calls"] == expected
            assert all(e["feedback"]["status"] == "ok" for e in report["exchanges"])
            assert report["judge_calls"] == int(not cached)
            selected = evidence(report, path.parent)
            row = next(r for r in rows if r["target_id"] == report["target_id"])
            assert row["candidate_input"].encode() == (path.parent / selected["path"]).read_bytes()
            assert row["reference_output"] == "2\n" and row["submission_output"] == "0\n"
            events = [json.loads(line) for line in (path.parent / "events.jsonl").read_text().splitlines()]
            jobs = [e for e in events if e["name"] == "role.execute"]
            assert len(report["judge_checks"]) == 1
            assert len([e for e in jobs if e["input"]["role"] == "judge"]) == 2
            if cached:
                assert report["selected_source"] == "cache"
                assert report["cache_inputs"] == 1 and report["generator_calls"] == report["model_calls"] == 0
            else:
                assert any(e["input"]["role"] == "differential" and e["input"]["program"] in report["peer_ids"] for e in jobs)
                assert any(e["input"]["role"] != "judge" and e["input"]["program"] == "reference" for e in jobs)
            if all_roles and not cached:
                boundary = [e for e in jobs if e["input"]["role"] == "boundary" and e["input"]["program"] == report["target_id"]]
                timeout = next(i for i,e in enumerate(boundary) if e["output"]["wall_timeout"])
                assert boundary[timeout+1]["output"]["status"] == "normal"
                assert len({e["output"]["container"] for e in boundary}) == 1
                second = next(e for e in events if e["input"].get("strategy") == "logic" and
                              e["input"].get("round") == 2 and e["name"] == "generator.generate")
                actual = second["input"]["request"]
                previous = json.loads(block(actual["messages"][-1]["content"], "Prior round feedback"))
                assert previous == next(e for e in report["exchanges"] if e["strategy"] == "logic" and e["round"] == 1)
                (out / f"actual-round-two-{rounds}.json").write_text(json.dumps(actual, ensure_ascii=False, indent=2))
            totals.append(dict(run=report["run_id"], target=report["target_id"], exchanges=expected,
                               selection=report["selected_candidate_id"], reference_jobs=report["reference_jobs"],
                               cache_inputs=report["cache_inputs"], new_inputs=report["new_unique_inputs"],
                               duplicates=report["duplicates"], generator_calls=report["generator_calls"],
                               verdict=report["error_confirmation"], hypotheses=report["hypotheses_path"]))
            print(json.dumps(totals[-1]), flush=True)
    config["generation"].update(max_rounds=2, strategies={k:k == "logic" for k in STRATEGIES})
    profile.write_text(json.dumps(config))
    with patch.object(sys, "argv", ["v2", str(out/"task.txt"), str(out/"wrong-0.cpp"), "--reference",
                                   str(out/"ref.py"), "--comparison", "tokens", "--config", str(profile),
                                   "--state", str(out/"single")]):
        assert single.main() == 0
    path, = (out/"single").glob("runs/*/report.json")
    evidence(json.loads(path.read_text()), path.parent)
    (out / "verified.json").write_text(json.dumps(totals, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--image", default="hackathon-v2-sandbox:2")
    args = parser.parse_args()
    with patch.object(OpenRouter, "complete", respond):
        verify(args.output.resolve(), args.image)
