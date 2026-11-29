"""Audit the completed four-call study directly from its private evidence ZIP."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import zipfile


def audit(archive):
    calls, stops, direct_formats = Counter(), Counter(), Counter()
    arms, full_traces = defaultdict(Counter), {}
    with zipfile.ZipFile(archive) as z:
        checksum_error = z.testzip()
        if checksum_error:
            raise ValueError("Invalid archive CRC")
        def read(name):
            return json.loads(z.read(name))
        for path in z.namelist():
            match = re.fullmatch(r"run/(\w+)/(\w+)/effective.json", path)
            if not match:
                continue
            task, arm = match.groups()
            folder = path.rsplit("/", 1)[0]
            effective = read(path)
            completed = read(folder + "/result.json")
            meta = completed["calls"]
            stops[completed["stop"]] += 1
            arms[arm]["runs"] += 1
            first = None
            for i, req in enumerate(meta, 1):
                response = read(f"{folder}/wire/{i:03}/response.json")
                choice, = response["choices"]
                has_tool = bool(choice["message"].get("tool_calls"))
                key = ("length_without_tool" if choice["finish_reason"] == "length" and not has_tool
                       else "native_tool" if has_tool else "other")
                calls[key] += 1
                arms[arm][key] += 1
                arms[arm]["physical"] += 1
                if i == 1:
                    first = dict(finish_reason=choice["finish_reason"], native_tool=has_tool,
                                 output_tokens=response["usage"]["completion_tokens"])
            if arm == "direct_multi":
                continue
            search = read(folder + "/search.json")
            stats = search["agent"]
            arms[arm]["restarts"] += stats["restarts"]
            arms[arm]["restart_attempts"] += stats["restart_attempts"]
            arms[arm]["target_calls"] += stats.get("target_search", {}).get("target_calls", 0)
            if arm == "full":
                events = [json.loads(line) for line in z.read(folder + "/search/events.jsonl").splitlines()]
                tools = [dict(call_id=e["input"]["call_id"], tool=e["input"]["name"],
                              status=e["output"]["status"], tested=e["output"].get("tested"),
                              domain_rejections=e["output"].get("domain_rejections", 0))
                         for e in events if e["name"] == "tool_completed"]
                full_traces[task] = dict(first_response=first, calls=len(meta), tools=tools,
                                        stop=completed["stop"], outcomes=Counter(completed["outcomes"].values()),
                                        request_cap=effective["ceiling"], output_cap=effective["config"]["model"]["max_tokens"],
                                        case_cap=effective["max_cases"], restart=effective["config"]["restart"],
                                        target=effective["config"]["target_search"])
        direct = read("direct-format/aggregates.json")
        for items in direct.values():
            direct_formats.update(item["format"] for item in items.values())
        sample_one = sum(item.get("official_sample") == "sample-1" for r in direct.values() for item in r.values())
        finite = read("finite-domain/counts.json")
    return dict(archive_sha256=hashlib.sha256(archive.read_bytes()).hexdigest(), calls=calls, stop=stops,
                arms=arms, full=full_traces, direct_formats=direct_formats, direct_first_sample=sample_one,
                exhaustive_small_domain=finite)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.write_text(json.dumps(audit(args.archive), indent=2, ensure_ascii=False) + "\n")
