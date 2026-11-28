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
MAX_CONTEXT_BYTES = 262144
STATUS = ("unproductive_within_budget", "unresolved", "promising", "contradicted_by_observation")
NOTES = ("constraints", "diagnostics", "unresolved", "untested")
TEXT_FIELDS = ("mechanism", "approach", "tested_scope", "observations", "lesson")
OPTIONAL_TEXT = ("trigger_conditions", "revisit_if")
SCHEMA = {"hypotheses": [{"targets": ["current alias, or shared"], "mechanism": "suspected source assumption",
           "source_refs": ["reference:1-3 or variant alias and actual line number(s), if applicable"],
           "trigger_conditions": "distinguishing legal condition", "approach": "input family or method actually used",
           "tested_scope": "tested parameters, scale and limits of coverage", "observations": "evidence-linked interpretation",
           "evidence_refs": ["call:N, case-NNNN or candidate-NNNN within this episode"],
           "status": "one of " + ", ".join(STATUS), "lesson": "what the sample suggests",
           "revisit_if": "what would justify revisiting this hypothesis"}], **{name: ["short evidence-based notes"] for name in NOTES}}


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


def text_list(value, name):
    if not isinstance(value,list) or not all(isinstance(s,str) and s.strip() for s in value):
        raise ValueError("expected nonempty text items in "+name)
    return value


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


def visible_comment(text):
    if not isinstance(text,str):
        return ""
    return re.sub(r"(?is)<(think|analysis|reasoning)\b[^>]*>.*?(?:</\1>|$)", "", text).strip()


def parse_interpretation(reply, sources, refs, current_refs=None):
    if reply is None:
        raise ValueError("absent_response")
    if reply.tool_calls or reply.has_tool_calls:
        raise ValueError("unexpected_tool_call")
    if reply.finish_reason != "stop" or not isinstance(reply.text,str):
        raise ValueError("incomplete_summary")
    try:
        clean(reply.text).encode("utf-8")
        obj=strict_json(reply.text)
        content(obj).encode("utf-8")  # reject lone surrogates introduced by JSON escapes
    except (ValueError, RecursionError, UnicodeError):
        raise ValueError("invalid_or_sensitive_summary_json") from None
    if not isinstance(obj,dict) or set(obj)-{"hypotheses",*NOTES} or not isinstance(obj.get("hypotheses"),list):
        raise ValueError("invalid_summary_schema")
    if not obj["hypotheses"]:
        raise ValueError("empty_summary")
    output = {"hypotheses":[],**{name:text_list(obj.get(name,[]),name) for name in NOTES}}
    for h in obj["hypotheses"]:
        allowed={"targets","source_refs","evidence_refs","status",*TEXT_FIELDS,*OPTIONAL_TEXT}
        if not isinstance(h,dict) or set(h)-allowed or h.get("status") not in STATUS:
            raise ValueError("invalid_hypothesis_schema")
        for field in TEXT_FIELDS:
            if not isinstance(h.get(field),str) or not h[field].strip():
                raise ValueError("missing_hypothesis_"+field)
        for field in OPTIONAL_TEXT:
            if field in h and not isinstance(h[field],str):
                raise ValueError("invalid_hypothesis_"+field)
        targets=text_list(h.get("targets"),"targets")
        if not targets or (targets!=["shared"] and not set(targets)<=set(sources)-{"reference"}):
            raise ValueError("unknown_target_reference")
        evidence=text_list(h.get("evidence_refs"),"evidence_refs")
        if not evidence or any(ref not in refs for ref in evidence):
            raise ValueError("unknown_episode_evidence_reference")
        if current_refs is not None and not any(ref in current_refs for ref in evidence):
            raise ValueError("hypothesis_lacks_this_episode_evidence")
        for ref in evidence:
            if refs[ref] and targets!=["shared"] and not refs[ref].intersection(targets):
                raise ValueError("evidence_belongs_to_different_target")
        for ref in text_list(h.get("source_refs",[]),"source_refs"):
            match=re.fullmatch(r"([a-zA-Z0-9_-]+):([0-9]{1,8})(?:-([0-9]{1,8}))?",ref)
            if not match or match[1] not in sources or not 1 <= int(match[2]) <= int(match[3] or match[2]) <= sources[match[1]]:
                raise ValueError("unknown_source_line_reference")
        mentioned=[h[k] for k in (*TEXT_FIELDS,*OPTIONAL_TEXT) if k in h]
        check_prose_refs(mentioned,sources,refs)
        output["hypotheses"].append(h)
    check_prose_refs([note for field in NOTES for note in output[field]],sources,refs)
    return output


def check_prose_refs(strings,sources,refs):
    for message in strings:
        for ref in re.findall(r"(?<![A-Za-z0-9_-])(?:call:[0-9]+|case-[0-9]+|candidate-[0-9]+|variant-[0-9]+)\b",message):
            if ref not in refs and ref not in sources:
                raise ValueError("unknown_reference_in_summary_text")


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
    if cases:
        facts["input_bytes_range"]=interval([c["stdin"]["bytes"] for c in cases])
    for alias, results in per_target.items():
        target={"statuses":dict(Counter(r["status"] for r in results)), "candidates":ranges(candidates[alias])}
        for field in ("cpu_seconds","peak_memory_bytes"):
            vals=[r["resources"][field] for r in results if field in r.get("resources",{})]
            if vals:target[field+"_range"]=interval(vals)
        facts.setdefault("outcomes",{})[alias]=target
    return facts


class EpisodeMemory:
    def __init__(self, engine, *, max_context_bytes=MAX_CONTEXT_BYTES):
        self.tools=engine
        self.files=engine.files
        self.max_context_bytes=max_context_bytes
        self.entries=[]
        self._prior_refs={}
        self._prepared=None

    def _checker(self):
        engine=getattr(self.tools,"engine",None)
        digest=getattr(engine,"checker_sha256",None)
        if digest is None:
            return {"ready":False,"frozen":False,"sha256":None,"source":None}
        if not re.fullmatch(r"[0-9a-f]{64}",digest):
            raise HandoffContextError("invalid_task_checker_identity")
        src=(self.files.root/"checker"/digest/"source.py").read_bytes()
        if sha256(src).hexdigest()!=digest:
            raise HandoffContextError("task_checker_integrity_mismatch")
        return {"ready":engine.checker_ready,"frozen":any(r["status"]=="verified" for r in engine.solutions.values()),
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
        refs={}
        engine=getattr(self.tools,"engine",None)
        for case_id, observation in getattr(engine,"cases",{}).items():
            if not re.fullmatch(r"case-[0-9]+",case_id):
                raise ValueError("invalid internal case ID")
            origin=read(self.files.root/"observations"/case_id/"origin.json")["call_origin"] or {}
            number=origin.get("call_id")
            if type(number) is not int or not first_call<=number<=last_call: continue
            cases[origin.get("tool_artifact")].append(observation)
            refs[case_id]=set(observation.get("outcomes",{}))
            for alias,outcome in observation.get("outcomes",{}).items():
                if "candidate_id" in outcome: refs[outcome["candidate_id"]]={alias}

        rows, programs = [], {}
        first_tool_ref = {}
        for number in range(first_call,last_call+1):
            path=self.files.root/"agent/calls"/f"{number:03}"
            if not (path/"metadata.json").is_file(): continue
            meta=read(path/"metadata.json")
            if meta.get("request_kind","search")!="search":continue
            ref=f"call:{number}"
            refs[ref]=set()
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
                for field in ("tested","duplicates","reference_issues","requested","returned","known_inputs_skipped","repeat_of_call"):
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
                            refs[cid]={alias}
                            refs[verified_candidate["case_id"]]={alias}|refs.get(verified_candidate["case_id"],set())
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
                refs[ref].update(a.get("outcomes",{}))
                refs[ref].update(r["target"] for r in a.get("checks",[]) if "target" in r)
                row["actions"].append(a)
            rows.append(row)
        # Only the current episode's visible assistant comments; never provider reasoning fields.
        comments=[]
        for message in transcript[2:]:
            if message.get("role")=="assistant" and (text:=visible_comment(message.get("content"))):
                comments.append({"tool_call_ids":[c.get("id") for c in message.get("tool_calls",[])],
                                 "text":excerpt(text,1800)})
        self._prepared=(key,rows,programs,refs,comments)
        return self._prepared[1:]

    @staticmethod
    def _journal_view(entry, compact):
        """Keep every interpretation and action; compact repeated diagnostic details only."""
        facts=[]
        seen_sample_kinds=set()
        for row in entry["facts"]:
            actions=[]
            for a in row["actions"]:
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
        return {"episode":entry["episode_id"],"search_calls":[entry["first_search_call"],entry["last_search_call"]],
                "trigger":entry["trigger"],"checker_sha256":entry["checker_sha256"],
                "fallback":entry["fallback"],"fallback_reason":entry["fallback_reason"],
                "state_at_close":{k:v for k,v in entry.get("state_at_close",{}).items()
                                  if k in ("open_targets","verified_targets","pending_count","remaining_cases",
                                           "remaining_physical_requests","remaining_task_seconds")},
                "facts":facts,"visible_fallback_notes":selected_notes,
                "omitted_fallback_note_count":len(notes)-len(selected_notes),
                "model_interpretation":entry["model_interpretation"]}

    def _memory(self, compact, active_programs=()):
        # Store source text once per distinct generator across episodes.
        programs={}
        for episode in self.entries:
            programs.update(episode["generators"])
        programs.update(dict(active_programs))
        limit=600 if compact else 2400
        return {"view":"compact" if compact else "detailed",
                "detail_policy":("All episode hypotheses, action counts, evidence ranges and measurements retained. "
                                 "Examples are bounded; repeated stream kinds retain their case/replay references. "
                                 "Long generator sources are excerpted."
                                 if compact else "Long generator sources and visible comments may be excerpted with byte counts."),
                "episodes":[self._journal_view(e,compact) for e in self.entries],
                "generator_sources":[dict(p,source=excerpt(p["source"],limit)) for p in programs.values()]}

    def summary_messages(self, *, episode_id, transcript, trigger, state, first_call, last_call):
        rows,programs,_,comments=self._episode(episode_id,transcript,first_call,last_call)
        system=(PROMPTS/"episode-summary.prompt.md").read_text()
        last_bytes=0
        for compact in (False,True):
            memory=self._memory(compact,programs)
            current=self._journal_view({"episode_id":episode_id,"first_search_call":first_call,"last_search_call":last_call,
                    "trigger":trigger,"checker_sha256":None,"fallback":False,"fallback_reason":None,
                    "facts":rows,"model_interpretation":None},compact)
            notes=comments
            if compact and len(comments)>4:notes=comments[:2]+comments[-2:]
            payload={**self.tools.context,"state":state,"task_checker":self._checker(),"episode_memory":memory,
                     "completed_episode":current,"visible_assistant_comments":notes,
                     "omitted_visible_comments":len(comments)-len(notes),"summary_schema":SCHEMA}
            messages=[{"role":"system","content":system},{"role":"user","content":content(clean(payload))}]
            last_bytes=wire_size(messages)
            if last_bytes<=self.max_context_bytes:return messages
        raise HandoffContextError(f"context_budget: summary requires {last_bytes} bytes; limit {self.max_context_bytes}")

    def record(self, *, episode_id, transcript, trigger, state, first_call,last_call,summary_call,reply,error):
        rows,programs,refs,comments=self._episode(episode_id,transcript,first_call,last_call)
        if episode_id!=len(self.entries)+1:
            raise ValueError("episode already journaled")
        context=self.tools.context
        sources={name:len(p["source"].splitlines()) for name,p in context.get("submissions",{}).items()}
        if "reference" in context:sources["reference"]=len(context["reference"]["source"].splitlines())
        interpretation=None
        why=sanitize(str(error),environment_secrets())[:240] if error else None
        if not why:
            try:
                valid_refs = dict(self._prior_refs)
                for reference, targets in refs.items():
                    valid_refs[reference] = valid_refs.get(reference, set()) | targets
                interpretation = parse_interpretation(reply, sources, valid_refs, refs)
            except (ValueError,RecursionError,UnicodeError) as exc:
                why=str(exc)
        checker=self._checker()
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
        for reference, targets in refs.items():
            self._prior_refs.setdefault(reference, set()).update(targets)
        self._prepared=None
        return entry

    def restart_messages(self, *, state, trigger):
        if not self.entries:raise ValueError("cannot restart without a closed episode")
        instructions=(PROMPTS/"episode-restart.prompt.md").read_text().strip()
        required=0
        for compact in (False,True):
            payload={**self.tools.context,"restart":{"episode_id":len(self.entries)+1,"reason":trigger},
                     "task_checker":{**self._checker(),"as_of_episode_start":len(self.entries)+1},
                     "episode_memory":self._memory(compact)}
            messages=initial_messages(clean(payload),state)
            messages[0]={**messages[0],"content":messages[0]["content"].rstrip()+"\n\n"+instructions}
            required=wire_size(messages)
            if required<=self.max_context_bytes:return messages
        raise HandoffContextError(f"context_budget: fresh episode needs {required} bytes with all hypotheses; limit {self.max_context_bytes}")
