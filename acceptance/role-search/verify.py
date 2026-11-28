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
        value = {"selected_candidate_id": props["selected_candidate_id"]["enum"][0]}
    elif name == "round_feedback":
        snap = json.loads(block(prompt, "Round observations"))
        record = snap["records"][-1]
        value = {"comment": f"{record['candidate_id']} tests a fixed-value branch. Does the adjacent value change its output?"}
    elif name == "knowledge_profile":
        value = {k: [] for k in props}
    else:
        assert block(prompt, "Reference source") == REFERENCE
        trials = json.loads(block(prompt, "Local attempts"))
        prior = json.loads(block(prompt, "Prior round feedback"))
        n = 1
        if trials:
            n = 2 if trials[-1]["target"]["stdout"].get("content") == "1\n" else 3
        elif prior.get("round") == 1:
            n = 9 if name == "boundary" else 3
        elif prior.get("round") == 2:
            n = 4
        value = {"input": f" {n}\r\n", "hypothesis": "The equality branch may print zero for a nonzero input."}
        if name == "boundary":
            value = {"candidates": [value]}
        elif name == "stress":
            value = {"generator_code": f"print(' {n}', end='\\r\\n')", "target": "answer", "hypothesis": value["hypothesis"]}
        elif name == "compiler_guided":
            value["diagnostic_id"] = props["diagnostic_id"]["enum"][0]
        elif name == "differential":
            value.update(generator_code=None, peer_id=next(iter(json.loads(block(prompt, "Peer submissions")))))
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
    assert digest == selected["reference"]["input_sha256"] == selected["sandbox"]["input_sha256"]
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
        members.append(dict(problem_id="identity", target_id=f"w{i}", submission=filename, statement="task.txt",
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
            expected = rounds * (6 if all_roles else 1)
            assert len(report["exchanges"]) == report["feedback_calls"] == expected
            assert all(e["feedback"]["status"] == "ok" for e in report["exchanges"])
            assert report["judge_calls"] == 1
            selected = evidence(report, path.parent)
            row = next(r for r in rows if r["target_id"] == report["target_id"])
            assert row["candidate_input"].encode() == (path.parent / selected["path"]).read_bytes()
            assert row["reference_output"] == "2\n" and row["submission_output"] == "0\n"
            events = [json.loads(line) for line in (path.parent / "events.jsonl").read_text().splitlines()]
            jobs = [e for e in events if e["name"] == "role.execute"]
            assert any(e["input"]["role"] == "differential" and e["input"]["program"] in report["peer_ids"] for e in jobs)
            assert all(e["input"]["role"] == "judge" for e in jobs if e["input"]["program"] == "reference")
            if all_roles:
                boundary = [e for e in jobs if e["input"]["role"] == "boundary"]
                timeout = next(i for i,e in enumerate(boundary) if e["output"]["wall_timeout"])
                assert boundary[timeout+1]["output"]["status"] == "normal"
                assert len({e["output"]["container"] for e in boundary}) == 1
                def interval(d):
                    phase = d["sandbox"]["execute"]
                    return phase["container"], phase["docker_state"]["StartedAt"], phase["docker_state"]["FinishedAt"]
                intervals = [interval(d) for d in report["drafts"] if d["round"] == 1]
                assert any(a != b and start < end2 and start2 < end for a,start,end in intervals for b,start2,end2 in intervals)
                second = next(e for e in events if e["input"].get("strategy") == "logic" and
                              e["input"].get("round") == 2 and e["name"] == "generator.generate")
                actual = second["input"]["request"]
                previous = json.loads(block(actual["messages"][-1]["content"], "Prior round feedback"))
                assert previous == next(e for e in report["exchanges"] if e["strategy"] == "logic" and e["round"] == 1)
                (out / f"actual-round-two-{rounds}.json").write_text(json.dumps(actual, ensure_ascii=False, indent=2))
            totals.append(dict(run=report["run_id"], target=report["target_id"], exchanges=expected,
                               selection=report["selected_candidate_id"], reference_jobs=report["reference_jobs"]))
            print(json.dumps(totals[-1]), flush=True)
    config["generation"]["strategies"] = {k:k == "logic" for k in STRATEGIES}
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
