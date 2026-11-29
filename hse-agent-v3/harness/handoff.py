"""An in-memory journal for one task, with immutable per-episode evidence on disk."""
import ast
from collections import Counter, defaultdict
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import re

from .history import wire_size
from .profile import initial_messages
from .runtime.trace import environment_secrets, sanitize


PROMPTS = Path(__file__).with_name("prompts")
MAX_CONTEXT_BYTES = 640 * 1024


class HandoffContextError(ValueError):
    """The task and all essential episode records cannot be safely sent."""


def read(path):
    return json.loads(path.read_bytes())


def content(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def excerpt(value, limit):
    """Retain both ends of a long observation and disclose its full byte count."""
    raw = value.encode("utf-8")
    if len(raw) <= limit:
        return value
    half = limit // 2
    return {"first": raw[:half].decode("utf-8", "ignore"), "last":raw[-half:].decode("utf-8", "ignore"),
            "total_bytes":len(raw), "excerpted":True}


def ranges(refs):
    """Lossless compact representation of contiguous case or candidate IDs."""
    if not refs:
        return []
    groups = []
    first = last = None
    for ref in sorted(set(refs), key=lambda s: int(s.rsplit("-", 1)[1])):
        if last and int(ref.rsplit("-",1)[1]) == int(last.rsplit("-",1)[1])+1:
            last = ref
            continue
        if first:
            groups.append(first if first==last else first+".."+last)
        first = last = ref
    groups.append(first if first==last else first+".."+last)
    return groups


def clean(value):
    if sanitize(value, environment_secrets()) != value:
        raise HandoffContextError("sensitive_context: unsafe value in episode data")
    return value


def visible_comment(text):
    if not isinstance(text,str):
        return ""
    return re.sub(r"(?is)<(think|analysis|reasoning)\b[^>]*>.*?(?:</\1>|$)", "", text).strip()


def strict_json(text):
    def pairs(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError("duplicate summary key")
        return result
    def invalid(_):
        raise ValueError("invalid JSON constant")
    # A fenced single JSON document still has exactly one unambiguous value.
    raw=text.strip()
    fence=re.fullmatch(r"```(?:json)?\s*\n(.*?)\n```",raw,re.DOTALL)
    if fence:
        raw=fence[1]
    return json.loads(raw,object_pairs_hook=pairs,parse_constant=invalid)


def has_note(value):
    if isinstance(value, dict):
        return any(has_note(item) for item in value.values())
    if isinstance(value, list):
        return any(has_note(item) for item in value)
    return isinstance(value, str) and any(c.isalnum() for c in value)


def parse_interpretation(reply, sources=None, refs=None, current_refs=None):
    """Keep visible notes as advisory data, independently of the factual journal."""
    if reply is None:
        raise ValueError("absent_response")
    if reply.tool_calls or reply.has_tool_calls:
        raise ValueError("unexpected_tool_call")
    if reply.finish_reason not in ("stop", "length"):
        raise ValueError("incomplete_summary")
    raw = visible_comment(reply.text)
    fence = re.fullmatch(r"```(?:json|markdown|text)?[ \t]*\n(.*?)(?:\n```|$)", raw, re.DOTALL)
    if fence:
        raw = fence[1].strip()
    clean(raw).encode("utf-8")
    try:
        value = strict_json(raw)
    except ValueError:
        # A truncated JSON key alone has no note; keep a partial value or prose.
        if not has_note(re.sub(r'"[^"\n]*"\s*:', '', raw)):
            raise ValueError("empty_summary") from None
        return {"text": raw}
    clean(value)
    content(value).encode("utf-8")
    if not has_note(value):
        raise ValueError("empty_summary")
    # Keep structured hypotheses readable by existing journal consumers.
    if isinstance(value, dict) and isinstance(value.get("hypotheses"), list) and all(
            isinstance(h, dict) for h in value["hypotheses"]):
        for hypothesis in value["hypotheses"]:
            hypothesis.pop("source_refs", None)
            hypothesis.pop("evidence_refs", None)
        if not has_note(value):
            raise ValueError("empty_summary")
        if all(isinstance(h.get("mechanism"), str) and isinstance(h.get("targets", []), list)
               and all(isinstance(t, str) for t in h.get("targets", [])) for h in value["hypotheses"]):
            return value
        return {"text": content(value)}
    return {"text": value if isinstance(value, str) else raw}


def parameter_expressions(source):
    # These are recorded source expressions, never a claim about code coverage.
    try:
        tree=ast.parse(source)
    except (SyntaxError,ValueError,RecursionError):
        return []
    found=[]
    for node in ast.walk(tree):
        if isinstance(node,ast.Call):
            name=getattr(node.func,"id",getattr(node.func,"attr",""))
            if name in ("range","randint","randrange","sample","product","combinations"):
                value=" ".join((ast.get_source_segment(source,node) or "").split())
                if value and value not in found:
                    found.append(value[:160])
            if len(found)>=8:break
    return found


def bounded_preview(value, cap=160):
    """Preserve the original stream length and propagate incomplete capture."""
    text = value["text"]
    encoded = text.encode("utf-8")
    return {"text": encoded[:cap].decode("utf-8", "ignore"), "bytes": value["bytes"],
            "truncated": bool(value["truncated"] or len(encoded) > cap)}


def file_preview(path):
    """Read no more than the engine's preview window from a captured stream."""
    size = path.stat().st_size
    with path.open("rb") as stream:
        head = stream.read(256)
    return {"text": head.decode("utf-8", "backslashreplace"), "bytes": size, "truncated": size > len(head)}


def search_samples(cases):
    """One informative original output pair per target, with its case and candidate."""
    samples = {}
    priorities = {}
    for case in cases:
        for target, row in case.get("outcomes", {}).items():
            # A non-identical pair can teach output semantics even when accepted.
            priority = (not bool(row.get("candidate_id")), not row.get("whitespace_equivalent", False),
                        case["stdin"]["bytes"])
            if target in priorities and priorities[target] <= priority:
                continue
            reference = case.get("reference", {}).get("stdout")
            if reference is None or "stdout" not in row:
                continue
            priorities[target] = priority
            sample = {"from": "search", "case_id": case["id"], "observation": row["status"],
                      "stdin": case["stdin"], "reference_stdout": reference, "submission_stdout": row["stdout"]}
            for key in ("candidate_id", "failure_type"):
                if row.get(key):
                    sample[key] = row[key]
            samples[target] = sample
    return samples


def interval(values):
    return [min(values),max(values)] if values else None


def facts_for_action(cases):
    """A factual digest of all inputs actually processed by one native action."""
    facts, per_target = {}, defaultdict(list)
    case_ids = []
    candidates = defaultdict(list)
    for c in cases:
        case_ids.append(c["id"])
        for alias, result in c.get("outcomes",{}).items():
            per_target[alias].append(result)
            if result.get("candidate_id"):
                candidates[alias].append(result["candidate_id"])
    facts["cases"]=ranges(case_ids)
    failures = [c for c in cases if c.get("reference_issue")]
    if failures:
        facts["reference_failure_example"] = {"case_id": failures[0]["id"],
                                             "reference": failures[0].get("reference", {})}
    if cases:
        facts["input_bytes_range"]=interval([c["stdin"]["bytes"] for c in cases])
    for alias, results in per_target.items():
        target={"statuses":dict(Counter(r["status"] for r in results)), "candidates":ranges(candidates[alias])}
        for field in ("cpu_seconds","peak_memory_bytes"):
            vals=[r["resources"][field] for r in results if field in r.get("resources",{})]
            if vals:target[field+"_range"]=interval(vals)
        facts.setdefault("outcomes",{})[alias]=target
    return facts


def failure_sample(sample):
    example = {k:v for k,v in sample.items() if k in ("case_id", "reason", "execution_status", "returncode")}
    for key in ("stdin", "stderr", "stdout"):
        preview = sample.get(key)
        if isinstance(preview, dict) and {"bytes", "text", "truncated"} <= preview.keys():
            example[key] = bounded_preview(preview, 96)
    return example


def digest_episode(entry):
    """Aggregate detailed historical results; preserve ID ranges and measurement extrema."""
    counts, coverage, failures = Counter(), Counter(), Counter()
    sample = None
    evidence = defaultdict(lambda: {"cases": [], "candidates": [], "statuses": Counter(), "measurements": {}})
    for row in entry["facts"]:
        for action in row["actions"]:
            repeats = len(row.get("calls", [None]))
            counts[action["status"]] += repeats
            for key in ("new_unique_inputs", "reference_successes", "executed_target_pairs"):
                if key in action:
                    coverage[key] += action[key] * repeats
            for key, value in action.get("reference_failures", {}).items():
                failures[key] += value * repeats
            if sample is None and action.get("reference_failure_example"):
                record = action["reference_failure_example"]
                sample = failure_sample({**record.get("reference", {}), **record})
            for alias, outcome in action.get("outcomes", {}).items():
                item = evidence[alias]
                item["cases"].extend(action.get("cases", []))
                item["candidates"].extend(outcome.get("candidates", []))
                item["statuses"].update(outcome.get("statuses", {}))
                for key, value in {**outcome, "input_bytes_range": action.get("input_bytes_range")}.items():
                    if key.endswith("_range") and isinstance(value, list) and len(value) == 2:
                        old = item["measurements"].get(key, value)
                        item["measurements"][key] = [min(old[0], value[0]), max(old[1], value[1])]
            for check in action.get("checks", []):
                item = evidence[check.get("target") or "shared"]
                if check.get("candidate_id"):
                    item["candidates"].append(check["candidate_id"])
                item["statuses"][check.get("status", "unknown")] += 1
    for item in evidence.values():
        for key in ("cases", "candidates"):
            item[key] = list(dict.fromkeys(item[key]))
    return {k: v for k, v in entry.items() if k not in ("facts", "state_at_close", "trigger")} | {
        "reason": entry.get("trigger", {}).get("reason"), "action_statuses": counts, "evidence": dict(evidence),
        "coverage": coverage, "reference_failures": failures, "reference_failure_example": sample}


def deduplicate_notes(memory):
    """Keep each identical interpretation or hypothesis once, with an episode backreference."""
    seen = {}
    def distinct(value, episode):
        key = content(value)
        if key in seen:
            return {"see_episode": seen[key]} if len(key) > 24 else value
        seen[key] = episode
        return value

    for entry in memory["episodes"]:
        number = entry["episode"]
        note = entry.get("model_interpretation")
        if isinstance(note, dict) and isinstance(note.get("hypotheses"), list):
            note = {**note, "hypotheses": [distinct(h, number) for h in note["hypotheses"]]}
        if note:
            entry["model_interpretation"] = distinct(note, number)
        entry["visible_fallback_notes"] = [distinct(n, number) for n in entry.get("visible_fallback_notes", [])]
    return memory


def digest_memory(memory):
    if memory.get("view") == "digest":
        return memory
    return deduplicate_notes({**memory, "view": "digest",
        "detail_policy": "Per-episode outcomes and measurement ranges. Exact records remain in each handoff.json.",
        "episodes": [digest_episode(e) for e in memory["episodes"]],
        "generator_sources": [{k:v for k,v in g.items() if k != "source"}
                              for g in memory.get("generator_sources", [])]})


class EpisodeMemory:
    def __init__(self, engine, *, max_context_bytes=MAX_CONTEXT_BYTES):
        self.tools=engine
        self.files=engine.files
        self.max_context_bytes=max_context_bytes
        self.entries=[]
        self._prepared=None

    def checker(self):
        engine=getattr(self.tools,"engine",None)
        digest=getattr(engine,"checker_sha256",None)
        if digest is None:
            return {"ready":False,"frozen":False,"sha256":None,"source":None}
        if not re.fullmatch(r"[0-9a-f]{64}",digest):
            raise HandoffContextError("invalid_task_checker_identity")
        src=(self.files.root/"checker"/digest/"source.py").read_bytes()
        if sha256(src).hexdigest()!=digest:
            raise HandoffContextError("task_checker_integrity_mismatch")
        return {"ready":engine.checker_ready,"frozen":False,
                "sha256":digest,"source":src.decode("utf-8")}

    def _verified_sample(self, candidate, item, tool_artifact):
        """Use fresh streams only when this call really replayed both programs."""
        cid = candidate["candidate_id"]
        if item.get("status") in ("already_checked", "already_verified") or not re.fullmatch(r"candidate-[0-9]+", cid):
            return None
        for manifest in sorted((self.files.root/"verification"/cid).glob("attempt-*/summary.json"), reverse=True):
            saved = read(manifest)
            if saved.get("origin", {}).get("tool_artifact") != tool_artifact:
                continue
            repeat = manifest.parent/"1"
            paths = (manifest.parent/"input.in", repeat/"reference/stdout.txt", repeat/"submission/stdout.txt")
            if not all(p.is_file() for p in paths):
                return None
            pair = {"from": "verification", "case_id": candidate["case_id"], "candidate_id": cid,
                    "check_status": saved["status"], "failure_type": saved["expected"],
                    "replay_ref": str(repeat.relative_to(self.files.root))}
            pair["stdin"], pair["reference_stdout"], pair["submission_stdout"] = map(file_preview, paths)
            for role in ("reference", "submission"):
                meta = read(repeat/role/"execution.json")
                pair[role+"_stdout"]["truncated"] |= bool(meta.get("stdout_truncated") or meta.get("capture_incomplete"))
            return pair
        return None

    def _episode(self, episode_id, transcript, first_call, last_call):
        key=(episode_id,first_call,last_call)
        if self._prepared is not None and self._prepared[0]==key:
            return self._prepared[1:]
        if not (type(episode_id) is int and episode_id==len(self.entries)+1 and
                type(first_call) is int and type(last_call) is int and 1<=first_call<=last_call):
            raise ValueError("invalid episode or search call range")
        if self.entries and first_call <= self.entries[-1]["last_search_call"]:
            raise ValueError("overlapping episode call ranges")
        cases=defaultdict(list)
        engine=getattr(self.tools,"engine",None)
        for case_id, observation in getattr(engine,"cases",{}).items():
            if not re.fullmatch(r"case-[0-9]+",case_id):
                raise ValueError("invalid internal case ID")
            origin=read(self.files.root/"observations"/case_id/"origin.json")["call_origin"] or {}
            number=origin.get("call_id")
            if type(number) is not int or not first_call<=number<=last_call: continue
            cases[origin.get("tool_artifact")].append(observation)

        rows, programs = [], {}
        first_tool_ref = {}
        for number in range(first_call,last_call+1):
            path=self.files.root/"agent/calls"/f"{number:03}"
            if not (path/"metadata.json").is_file(): continue
            meta=read(path/"metadata.json")
            if meta.get("request_kind","search")!="search":continue
            row={"call":number,"transport":meta["status"],"actions":[]}
            if meta.get("finish_reason"):row["finish"]=meta["finish_reason"]
            if meta.get("failure_kind"):row["failure_kind"]=meta["failure_kind"]
            for artifact in sorted(path.glob("tool-*.json")):
                record=read(artifact)
                relative=str(artifact.relative_to(self.files.root))
                result=record["result"]
                native_id = record.get("tool_call_id")
                if record.get("replayed"):
                    action = {"tool": record["name"], "ref": relative, "status": "replayed",
                              "cached_status": result["status"], "replayed": True, "tested": 0}
                    if native_id in first_tool_ref:
                        action["replay_of"] = first_tool_ref[native_id]
                    row["actions"].append(action)
                    continue
                if native_id:
                    first_tool_ref.setdefault(native_id, relative)
                try:
                    parsed=json.loads(record["arguments"])
                except (ValueError,TypeError,RecursionError):parsed=None
                args=parsed if isinstance(parsed,dict) else {}
                a={"tool":record["name"],"ref":relative,"status":result["status"], **facts_for_action(cases[relative])}
                for field in ("tested","duplicates","reference_issues","requested","returned","known_inputs_skipped","repeat_of_call",
                              "new_unique_inputs","reused_for_new_pairs","reference_successes","executed_target_pairs","reference_failures"):
                    if field in result:a[field]=result[field]
                if "error" in result:a["error"]=excerpt(str(result["error"]),512)
                if a["tool"]=="run_generator":
                    code=args.get("python_code")
                    if isinstance(code,str):
                        raw=code.encode("utf-8","backslashreplace")
                        digest=sha256(raw).hexdigest()
                        if digest not in programs:
                            programs[digest]={"sha256":digest,"bytes":len(raw),"source":code,
                                              "parameter_expressions":parameter_expressions(code)}
                        a["generator"]=digest
                    for n in ("seed","count"):
                        if type(args.get(n)) is int:a[n]=args[n]
                if a["tool"]=="test_input" and isinstance(args.get("stdin"),str):
                    a["input_example"]=excerpt(args["stdin"],360)
                if a["tool"]=="verify_candidates":
                    outcomes=[]
                    for r in result.get("results",[]):
                        item={k:r[k] for k in ("target","candidate_id","status","expected","observed","diagnostic","checker_error") if k in r}
                        # Can check an earlier episode's candidate in this episode.
                        cid=item.get("candidate_id")
                        verified_candidate=getattr(engine,"candidates",{}).get(cid)
                        if verified_candidate:
                            alias=engine.aliases[verified_candidate["target"]]
                            if alias not in a.get("paired_examples", {}):
                                sample = self._verified_sample(verified_candidate, item, relative)
                                if sample is not None:
                                    a.setdefault("paired_examples", {})[alias] = sample
                        outcomes.append(item)
                    a["checks"]=outcomes
                examples=cases[relative]
                if examples:
                    a["case_examples"]=[{"case_id":c["id"],"stdin":c["stdin"]} for c in
                                        ([examples[0],examples[-1]] if len(examples)>1 else [examples[0]])]
                    paired = search_samples(examples)
                    if paired:
                        a["paired_examples"] = paired
                row["actions"].append(a)
            rows.append(row)
        # Only the current episode's visible assistant comments; never provider reasoning fields.
        comments=[]
        for message in transcript[2:]:
            if message.get("role")=="assistant" and (text:=visible_comment(message.get("content"))):
                comments.append({"tool_call_ids":[c.get("id") for c in message.get("tool_calls",[])],
                                 "text":excerpt(text,1800)})
        self._prepared=(key,rows,programs,comments)
        return self._prepared[1:]

    def _journal_view(self, entry, compact, focus=None):
        """Keep every interpretation and action; compact repeated diagnostic details only."""
        facts=[]
        seen_sample_kinds=set()
        for row in entry["facts"]:
            actions=[]
            for a in row["actions"]:
                if focus:
                    a = dict(a)
                    for key in ("paired_examples", "outcomes"):
                        if key in a:
                            a[key] = {focus: a[key][focus]} if focus in a[key] else {}
                    if "checks" in a:
                        a["checks"] = [item for item in a["checks"] if item.get("target") in (None, focus)]
                if not compact:
                    actions.append(a)
                    continue
                small={k:v for k,v in a.items() if k not in ("case_examples","paired_examples","ref")}
                for alias,sample in a.get("paired_examples",{}).items():
                    kind = (alias,sample["from"],sample.get("check_status",sample.get("observation")),sample.get("failure_type"))
                    compact_pair = {k:v for k,v in sample.items() if k not in ("stdin","reference_stdout","submission_stdout")}
                    if kind in seen_sample_kinds:
                        compact_pair["streams_omitted"] = True
                    else:
                        for k in ("stdin","reference_stdout","submission_stdout"):
                            compact_pair[k] = bounded_preview(sample[k],96)
                        seen_sample_kinds.add(kind)
                    small.setdefault("paired_examples",{})[alias] = compact_pair
                if isinstance(small.get("input_example"),str):
                    small["input_example"]=excerpt(small["input_example"],140)
                actions.append(small)
            facts.append({**row,"actions":actions})
        if compact:
            # Repeated turns with exactly the same measurements, parameters and
            # evidence can share their payload. Every physical call ID is kept.
            distinct={}
            for row in facts:
                body={k:v for k,v in row.items() if k!="call"}
                serial=content(body)
                if serial not in distinct:distinct[serial]={**body,"calls":[]}
                distinct[serial]["calls"].append(row["call"])
            facts=list(distinct.values())
        notes=entry.get("visible_fallback_notes",[])
        selected_notes=notes if not compact or len(notes)<=4 else [*notes[:2],*notes[-2:]]
        notes_from_model = entry["model_interpretation"]
        if focus and isinstance(notes_from_model, dict) and "hypotheses" in notes_from_model:
            # Only discard entries explicitly scoped to other known aliases.
            aliases = self.tools.context["submissions"]
            def relevant(hypothesis):
                targets = hypothesis.get("targets")
                return (not targets or focus in targets
                        or any(t not in aliases for t in targets))
            notes_from_model = {**notes_from_model, "hypotheses": [
                h for h in notes_from_model["hypotheses"] if relevant(h)]}
        return {"episode":entry["episode_id"],"search_calls":[entry["first_search_call"],entry["last_search_call"]],
                "trigger":entry["trigger"],"checker_sha256":entry["checker_sha256"],
                "fallback":entry["fallback"],"fallback_reason":entry["fallback_reason"],
                "state_at_close":{k:v for k,v in entry.get("state_at_close",{}).items()
                                  if k in ("open_targets","verified_targets","pending_count","remaining_cases",
                                           "remaining_physical_requests","remaining_task_seconds")},
                "facts":facts,"visible_fallback_notes":selected_notes,
                "omitted_fallback_note_count":len(notes)-len(selected_notes),
                "model_interpretation":notes_from_model}

    def _memory(self, compact, active_programs=(), focus=None):
        # Store source text once per distinct generator across episodes.
        programs={}
        for episode in self.entries:
            programs.update(episode["generators"])
        programs.update(dict(active_programs))
        limit=600 if compact else 2400
        view = {"view":"compact" if compact else "detailed",
                "detail_policy":("Evidence about the focused alias and shared or uncertain notes are shown. "
                                 "Exact copies of other submissions in notes and evidence are omitted. "
                                 "Full records remain in the task journal." if focus else
                                 "All episode hypotheses, action counts, evidence ranges and measurements retained. "
                                 "Examples are bounded; repeated stream kinds retain their case/replay references. "
                                 "Long generator sources are excerpted."
                                 if compact else "Long generator sources and visible comments may be excerpted with byte counts."),
                "episodes":[self._journal_view(e,compact,focus) for e in self.entries],
                "generator_sources":[dict(p,source=excerpt(p["source"],limit)) for p in programs.values()]}

        return digest_memory(view) if compact == "digest" else view

    def _payload(self, focus, **records):
        context = self.tools.context
        if focus is None:
            return {**context, **records}
        selected = context["submissions"][focus]
        visible = [selected["source"], context["reference"]["source"], context["statement"]]
        omitted = {program["source"].strip() for name, program in context["submissions"].items()
                   if name != focus and program["source"].strip()}
        # Generated notes, stdout or checker code can quote entire files. The
        # original journal remains exact on disk, including ambiguous prose.
        literals = sorted((s for s in omitted if not any(s in v for v in visible)), key=len, reverse=True)
        def scoped(value):
            if isinstance(value, str):
                for literal in literals:
                    value = value.replace(literal, "[other submission source omitted]")
                return value
            if isinstance(value, list):
                return [scoped(item) for item in value]
            if isinstance(value, dict):
                return {k: scoped(item) for k, item in value.items()}
            return value
        return {**context, "focused_target": focus, "submissions": {focus: selected}, **scoped(records)}

    def summary_messages(self, *, episode_id, transcript, trigger, state, first_call, last_call, focus=None):
        rows,programs,comments=self._episode(episode_id,transcript,first_call,last_call)
        system=(PROMPTS/"episode-summary.prompt.md").read_text()
        last_bytes=0
        for mode in ("full", "unique", "compact", "digest"):
            compact = mode in ("compact", "digest")
            memory=self._memory("digest" if mode == "digest" else compact,programs,focus)
            if mode == "unique":
                memory = deduplicate_notes(memory)
                memory["view"] = "deduplicated"
            current=self._journal_view({"episode_id":episode_id,"first_search_call":first_call,"last_search_call":last_call,
                    "trigger":trigger,"checker_sha256":None,"fallback":False,"fallback_reason":None,
                    "facts":rows,"model_interpretation":None},compact,focus)
            if mode == "digest":
                current = digest_episode(current)
            notes=comments
            if compact and len(comments)>4:notes=comments[:2]+comments[-2:]
            payload=self._payload(focus, state=state, task_checker=self.checker(), episode_memory=memory,
                    completed_episode=current, visible_assistant_comments=notes,
                    omitted_visible_comments=len(comments)-len(notes))
            messages=[{"role":"system","content":system},{"role":"user","content":content(clean(payload))}]
            last_bytes=wire_size(messages)
            if last_bytes<=self.max_context_bytes:return messages
        raise HandoffContextError(f"context_budget: summary requires {last_bytes} bytes; limit {self.max_context_bytes}")

    def record(self, *, episode_id, transcript, trigger, state, first_call,last_call,summary_call,reply,error):
        rows,programs,comments=self._episode(episode_id,transcript,first_call,last_call)
        if episode_id!=len(self.entries)+1:
            raise ValueError("episode already journaled")
        interpretation=None
        why=sanitize(str(error),environment_secrets())[:240] if error else None
        if not why:
            try:
                interpretation = parse_interpretation(reply)
            except (ValueError,RecursionError,UnicodeError) as exc:
                why=str(exc)
        checker=self.checker()
        entry=clean({"episode_id":episode_id,"first_search_call":first_call,"last_search_call":last_call,
                     "summary_call":summary_call,"trigger":trigger,"state_at_close":state,"checker_sha256":checker["sha256"],
                     "facts":rows,"generators":programs,"model_interpretation":interpretation,
                     "visible_fallback_notes":comments if interpretation is None else [],
                     "fallback":interpretation is None,"fallback_reason":why})
        directory=Path("agent/episodes")/f"{episode_id:03}"
        if (self.files.root/directory/"handoff.json").exists():
            raise ValueError("episode record already exists in this task directory")
        self.files.json(directory/"handoff.json",entry)
        frozen=deepcopy(entry)
        self.files.json("agent/hypotheses.json",{"episodes":[*self.entries,frozen]})
        self.entries.append(frozen)
        self._prepared=None
        return entry

    def restart_messages(self, *, state, trigger, focus=None):
        # A zero-call base allowance starts directly with the first focused episode.
        instructions=(PROMPTS/"episode-restart.prompt.md").read_text().strip()
        if focus:
            instructions = (PROMPTS/"target-search.prompt.md").read_text().strip()
        required=0
        for mode in ("full", "unique", "compact", "digest"):
            compact = mode in ("compact", "digest")
            memory = self._memory("digest" if mode == "digest" else compact, focus=focus)
            if mode == "unique":
                memory = deduplicate_notes(memory)
                memory["view"] = "deduplicated"
            payload=self._payload(focus, restart={"episode_id":len(self.entries)+1,"reason":trigger},
                    task_checker={**self.checker(),"as_of_episode_start":len(self.entries)+1},
                    episode_memory=memory)
            messages=initial_messages(clean(payload),state)
            messages[0]={**messages[0],"content":messages[0]["content"].rstrip()+"\n\n"+instructions}
            required=wire_size(messages)
            if required<=self.max_context_bytes:return messages
        raise HandoffContextError(f"context_budget: fresh episode needs {required} bytes with all hypotheses; limit {self.max_context_bytes}")
