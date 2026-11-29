#!/usr/bin/env python3
"""Index run_generator calls in a measured logs ZIP or unpacked measurement/out without running model code."""
import argparse
import ast
from collections import Counter, defaultdict, deque
import copy
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import re
import sys
from zipfile import ZipFile


def digest(data):
    return sha256(data).hexdigest()


class Store:
    def __init__(self, path):
        self.path = path
        self.zip = ZipFile(path) if path.is_file() else None
        self.names = set(self.zip.namelist()) if self.zip else None

    def find(self, prefix, pattern):
        if self.zip is None:
            return sorted(f.relative_to(self.path).as_posix() for f in (self.path/prefix).glob(pattern) if f.is_file())
        regex = re.compile(re.escape(prefix+pattern).replace(r"\*", "[^/]*") + "$")
        return sorted(n for n in self.names if regex.fullmatch(n))

    def tasks(self):
        paths = self.names if self.zip else (p.relative_to(self.path).as_posix() for p in self.path.rglob("task.json"))
        paths = sorted(n for n in paths if re.search(r"(?:^|/)tasks/[^/]+/task\.json$",n))
        for scope in ("measurement/out/", "out/"):
            in_scope = [p for p in paths if p.startswith(scope)]
            if in_scope:
                paths = in_scope
                break
        return [p[:-len("task.json")] for p in paths]

    def raw(self, key):
        return self.zip.read(key) if self.zip else (self.path/key).read_bytes()

    def read(self, key, fallback=None):
        if not (key in self.names if self.zip else (self.path/key).is_file()):
            return fallback
        return json.loads(self.raw(key))


def name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return name(node.value) + "." + node.attr
    if isinstance(node, ast.Subscript):
        return name(node.value)
    return "?"


class Mask(ast.NodeTransformer):
    """A readable operator/name sketch that cannot print source strings or input arrays."""
    def visit_Constant(self,node):
        if isinstance(node.value,(str,bytes)):
            return ast.Constant(value=f"<text {len(node.value)}>")
        return node
    def visit_List(self,node):
        if len(node.elts)>3 and all(isinstance(x,ast.Constant) for x in node.elts):
            return ast.Name(id=f"literal_list_{len(node.elts)}",ctx=ast.Load())
        return self.generic_visit(node)
    visit_Tuple=visit_List
    visit_Set=visit_List


def sketch(expr):
    try:
        return ast.unparse(Mask().visit(copy.deepcopy(expr))).replace("\n"," ")[:155]
    except (ValueError,TypeError,RecursionError):
        return type(expr).__name__


def children(block, guards=()):
    """Walk this function's statements, carrying explicit enclosing branch/loop expressions."""
    for stmt in block:
        if isinstance(stmt,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)):
            continue
        yield stmt,guards
        for key,value in ast.iter_fields(stmt):
            if isinstance(value,list) and value and isinstance(value[0],ast.stmt):
                guard=None
                if isinstance(stmt,(ast.If,ast.While)):
                    guard=stmt.test
                elif isinstance(stmt,(ast.For,ast.AsyncFor)):
                    guard=stmt.iter
                extra=((guard,type(stmt).__name__.lower()+"."+key),) if guard is not None else ()
                yield from children(value, guards+extra)
            elif key=="handlers":
                for handler in value:
                    yield from children(handler.body, guards)


MUTATE={"append","extend","insert","add","update","sort","reverse","shuffle","heappush","heappop","discard","remove","clear"}
RANK={"min","max","sorted","sort","nlargest","nsmallest","heappush","heappop","bisect","bisect_left","bisect_right"}
RANDOM={"random","choice","choices","sample","randrange","randint","shuffle","uniform","getrandbits"}
COMBINATIONS={"permutations","combinations","product","combinations_with_replacement"}
def bindings(target):
    if isinstance(target,(ast.List,ast.Tuple)):
        return [x for el in target.elts for x in bindings(el)]
    return [name(target).split(".")[0]]


def flow(source):
    try:
        tree=ast.parse(source)
        norm=digest(ast.dump(tree,include_attributes=False).encode())
    except (SyntaxError,ValueError,RecursionError) as e:
        return {"parse_error":type(e).__name__}
    functions={f.name:f for f in ast.walk(tree) if isinstance(f,ast.FunctionDef)}
    if "generate" not in functions:
        return {"ast_sha256":norm,"parse_error":"no generate definition"}
    sections=[]
    todo=["generate"]
    visited=set()
    flags=set()
    while todo:
        key=todo.pop()
        if key in visited:
            continue
        visited.add(key)
        fn=functions[key]
        defs=defaultdict(list)
        for outer in tree.body:
            if isinstance(outer,(ast.Assign,ast.AnnAssign)) and outer.value is not None:
                targets=outer.targets if isinstance(outer,ast.Assign) else [outer.target]
                for target in targets:
                    for bound in bindings(target):
                        defs[bound].append((outer.value,(),"global "+bound))
        outputs=[]
        for statement,guards in children(fn.body):
            if isinstance(statement,ast.Return) and statement.value is not None:
                outputs.append((statement.value,guards,"return"))
            elif isinstance(statement,(ast.Assign,ast.AnnAssign,ast.AugAssign)) and statement.value is not None:
                targets=statement.targets if isinstance(statement,ast.Assign) else [statement.target]
                for target in targets:
                    for bound in bindings(target):
                        defs[bound].append((statement.value,guards,"set "+bound))
            elif isinstance(statement,(ast.For,ast.AsyncFor)):
                for bound in bindings(statement.target):
                    defs[bound].append((statement.iter,guards,"iterate "+bound))
            elif (isinstance(statement,ast.Expr) and isinstance(statement.value,ast.Call)
                  and name(statement.value.func).split(".")[-1] in MUTATE):
                call=statement.value
                meth=name(call.func)
                bound=meth.split(".")[0]
                if meth.endswith(("shuffle","heappush","heappop")) and call.args:
                    bound=name(call.args[0]).split(".")[0]
                defs[bound].append((call,guards,meth))

        work=deque(outputs)
        used=set()
        seen_names=set()
        sinks=[]; guardsites={}; ranking={}; calls=Counter(); literals=Counter(); ops=set(); guard_kinds=set(); cutoffs=[]
        fixed_text=[]; conditional=[]; sequence_literals=[]; loops=[]
        while work:
            expr,guards,kind=work.popleft()
            if (id(expr),kind) in used:
                continue
            used.add((id(expr),kind))
            section=f"{expr.lineno}: {kind} {sketch(expr)}"
            if kind=="return" or kind.split(".")[-1] in {"append","extend","insert"}:
                sinks.append(section)
            nodes=[expr]
            for guard,arm in guards:
                guard_kinds.add(arm.split(".")[0])
                guardsites[guard.lineno]=f"{guard.lineno} ({arm}): {sketch(guard)}"
                nodes.append(guard)
            for root in nodes:
                for node in ast.walk(root):
                    if isinstance(node,ast.Name):
                        ident=node.id
                        if ident in functions and ident not in visited:
                            todo.append(ident)
                        if ident not in seen_names:
                            seen_names.add(ident)
                            work.extend(defs.get(ident,()))
                    if isinstance(node,ast.Call):
                        op=name(node.func)
                        leaf=op.split(".")[-1]
                        calls[(op,node.lineno)]=1
                        if leaf in RANK:
                            ranking[(node.lineno,op)]=f"{node.lineno}: {sketch(node)}"
                    if isinstance(node,ast.BinOp):
                        ops.add(type(node.op).__name__)
                    if isinstance(node,ast.Subscript) and isinstance(node.slice,ast.Slice):
                        cutoffs.append(f"{node.lineno}: {sketch(node)}")
                    if isinstance(node,ast.IfExp):
                        conditional.append(f"{node.lineno}: {sketch(node.test)}")
                    if isinstance(node,ast.comprehension):
                        loops.append(f"{node.iter.lineno}: {sketch(node.iter)}")
                        conditional.extend(f"{g.lineno}: {sketch(g)}" for g in node.ifs)
                    if isinstance(node,ast.Constant) and isinstance(node.value,(str,bytes)) and len(node.value)>1:
                        val=node.value.encode() if isinstance(node.value,str) else node.value
                        if b"\n" in val or val.strip().isdigit():
                            fixed_text.append((node.lineno,len(val),digest(val)[:12]))
                    if isinstance(node,(ast.List,ast.Tuple,ast.Set)) and node.elts and all(isinstance(el,ast.Constant) for el in node.elts):
                        sequence_literals.append((node.lineno,len(node.elts)))
                    if isinstance(node,ast.Constant) and type(node.value) is int:
                        literals[(node.lineno,node.value)]=1
        reachable_calls=sorted({op for op,line in calls})
        numeric=[v for _,v in literals]
        if "if" in guard_kinds or conditional:
            flags.add("ветвление на пути к результату")
        if guard_kinds & {"for","asyncfor","while"} or any(kind.startswith("iterate ") for _,kind in used) or loops:
            flags.add("построение в цикле")
        if fixed_text or sequence_literals:
            flags.add("фиксированные литералы")
        if any(c.split(".")[-1] in RANDOM for c in reachable_calls):
            flags.add("выборка/перемешивание")
        if any(c.split(".")[-1] in COMBINATIONS for c in reachable_calls):
            flags.add("комбинаторный перебор")
        if ops & {"BitXor","BitAnd","BitOr","LShift","RShift"}:
            flags.add("битовые формулы")
        if cutoffs:
            flags.add("срез коллекции")
        if ranking:
            flags.add("сортировка/экстремум на пути к результату")
        sections.append({"function":key,"line":fn.lineno,
          "parameters_in_static_return_slice":[a.arg for a in (*fn.args.posonlyargs,*fn.args.args,*fn.args.kwonlyargs) if a.arg in seen_names],
          "return_or_mutation":sorted(set(sinks)),
          "enclosing_control":list(guardsites.values()),"expression_conditions":sorted(set(conditional)),"slice_sites":sorted(set(cutoffs)),
          "arithmetic_operators":sorted(ops),
          "comprehension_iterators":sorted(set(loops)),"order_or_extremum":list(ranking.values()),
          "reachable_calls":reachable_calls,"integer_literal_bounds":[min(numeric),max(numeric)] if numeric else [],
          "fixed_sequences_line_and_size":sorted(set(sequence_literals)),
          "input_like_text_literal_line_bytes_hash":sorted(set(fixed_text))})
    return {"ast_sha256":norm,"syntactic_review_hints":sorted(flags),"functions":sections}


def source_key(row):
    return (row.get("call_id"),row.get("tool_artifact"))


def counts(rows):
    return dict(Counter(rows))


def audit_module(path):
    if path is None:
        return None
    sys.path.insert(0,str(path.resolve().parent))
    spec=importlib.util.spec_from_file_location("generation_input_auditor",path)
    mod=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def review_task(store, prefix, auditor):
    inventory=store.read(prefix+"task.json")
    task=inventory["problem_id"]
    result=store.read(prefix+"result.json",{}) or store.read(prefix+"progress.json",{})
    # Production bundles contain the independent report at audit/<task>/result.json.
    # Bind it to the session and exact batch result before using any verdict.
    independent=store.read(f"audit/{task}/result.json",{}) or {}
    if not independent and store.zip is None and store.path.name=="out" and store.path.parent.name=="measurement":
        auditpath=store.path.parent.parent/"audit"/task/"result.json"
        if auditpath.is_file():
            independent=json.loads(auditpath.read_bytes())
    audit_rows={}
    if independent.get("auditor_sha256"):
        batch_path=prefix.rsplit("tasks/",1)[0]+"result.json"
        batch=store.read(batch_path)
        if (independent["run_id"]!=batch["run_id"] or independent["run_result_sha256"]!=digest(store.raw(batch_path))):
            raise ValueError("offline audit belongs to another batch: "+prefix)
        for sid,r in independent["tasks"][task]["solutions"].items():
            for c in r["candidates"]:
                audit_rows[c["id"]]=(sid,c)
    selected={r.get("candidate_id") for r in result.get("solutions",{}).values() if r.get("status")=="verified"}
    calls={}
    helpers={}
    by_hash={}
    by_case={}
    candidates=defaultdict(list)
    input_candidates=defaultdict(list)
    event_status=Counter()
    groups={}
    unmatched=[]
    wire_count=0
    for p in store.find(prefix,"helpers/*/manifest.json"):
        h=store.read(p)
        if h.get("entries")==["generate"]:
            helpers[source_key(h.get("origin") or {})]=(p,h)
    for p in store.find(prefix,"observations/*/origin.json"):
        orig=store.read(p)
        cmp=store.read(p.rsplit("/",1)[0]+"/comparison.json",{})
        origin=orig.get("call_origin") or {}
        row={"case":orig["id"],"sha256":orig["sha256"],"bytes":orig["size"],"origin":source_key(origin),
             "generator_index":origin.get("generator_index"),"ref":None if "reference_issue" not in cmp else not cmp["reference_issue"],
             "pair_states":{k:v["status"] for k,v in cmp.get("outcomes",{}).items() if v.get("executed")}}
        by_case[row["case"]]=by_hash[row["sha256"]]=row
    for p in store.find(prefix,"candidates/candidate-*.json"):
        c=store.read(p)
        if c["case_id"] not in by_case or c["sha256"]!=by_case[c["case_id"]]["sha256"]:
            raise ValueError("candidate digest or case mismatch at "+p)
        orig=c.get("discovery_origin") or c.get("call_origin") or {}
        item={"case":c["case_id"],"target":c["target"],"id":c["candidate_id"],"class":c["failure_type"],
              "local_selected":c["candidate_id"] in selected}
        if c["candidate_id"] in audit_rows:
            target,checked=audit_rows[c["candidate_id"]]
            if target!=c["target"] or c["sha256"]!=checked["sha256"] or c["case_id"]!=checked["case"]:
                raise ValueError("offline candidate provenance mismatch at "+p)
            item["independent_outcome"]=checked["outcome"]
        item["discovery_call"]=orig.get("call_id")
        item["discovery_tool"]=orig.get("tool_artifact")
        candidates[source_key(orig)].append(item)
        input_candidates[source_key(c.get("call_origin") or {})].append(item)
    for p in store.find(prefix,"agent/calls/*/tool-*.json"):
        record=store.read(p)
        if record.get("name")!="run_generator":
            continue
        wire_count+=1
        event_status[(record.get("result") or {}).get("status","missing")]+=1
        relative=p[len(prefix):]
        key=(record["call_id"],relative)
        try:
            arguments=record["arguments"]
            args=json.loads(arguments) if isinstance(arguments,str) else arguments
            src=args["python_code"]
            if not isinstance(src,str):
                raise TypeError("python_code")
        except (KeyError,ValueError,TypeError):
            unmatched.append({"call":key[0],"artifact":relative,"status":(record.get("result") or {}).get("status"),"error":"arguments unavailable"})
            continue
        sha=digest(src.encode())
        row=groups.setdefault(sha,{"sha256":sha,"source_artifacts":[],"calls":[]})
        if "flow" not in row:
            row["flow"]=flow(src)
        res=record.get("result") or {}
        seen=[v for v in by_case.values() if v["origin"]==key]
        later_reused=res.get("reused_case_pairs") or {}
        entry={"call":key[0],"artifact":relative,"episode":record.get("episode_id"),"focus":record.get("focused_target"),
               "mode":record.get("search_mode"),"seed":args.get("seed"),"count":args.get("count"),
               "status":res.get("status"),"repeat_of_call":res.get("repeat_of_call"),"replayed":bool(record.get("replayed")),
               "returned":res.get("returned"),"known_skipped":res.get("known_inputs_skipped"),"tested":res.get("tested"),
               "pairs":res.get("executed_target_pairs"),"pair_counter_source":"tool result",
               "ref_success_new":sum(c["ref"] is True for c in seen),"new_cases":[c["case"] for c in seen],
               "new_case_bytes":[c["bytes"] for c in seen],"ref_failure_new":sum(c["ref"] is False for c in seen),
               "ref_missing_new":sum(c["ref"] is None for c in seen),"reused_for_new_pairs":later_reused,
               "new_candidates":candidates[key],
               "candidates_from_first_origin_cases":input_candidates[key]}
        if entry["pairs"] is None and not later_reused:
            entry["pairs"]=sum(len(c["pair_states"]) for c in seen)
            entry["pair_counter_source"]="saved target executions on first-origin cases (legacy)"
        if entry["replayed"]:
            entry["known_skipped"]=0
            entry["pairs"]=0
            entry["pair_counter_source"]="tool replay"
        if key in helpers:
            mp,m=helpers[key]
            folder=mp.rsplit("/",1)[0]
            source=folder+"/source.py"
            if digest(store.raw(source))!=sha or m["sha256"]!=sha:
                raise ValueError("generator source digest mismatch at "+mp)
            row["source_artifacts"].append(source)
            entry["helper_manifest"]=mp
            e=store.read(folder+"/1/execution.json",{})
            entry["helper_status"]=e.get("status")
            if e.get("status")=="success" and not e.get("stdout_truncated"):
                try:
                    payload=json.loads(store.raw(folder+"/1/stdout"))
                except (ValueError,KeyError,FileNotFoundError):
                    payload=None
                if isinstance(payload,list) and all(isinstance(s,str) for s in payload):
                    if entry["returned"] is not None and len(payload)!=entry["returned"]:
                        raise ValueError("returned count disagrees with saved payload at "+mp)
                    for c in seen:
                        idx=c["generator_index"]
                        if idx is not None and (not 0<=idx<len(payload) or digest(payload[idx].encode())!=c["sha256"]):
                            raise ValueError("case source index disagrees with emitted bytes at "+mp+":"+c["case"])
                    digest_counts=Counter()
                    scales=[]; validity=Counter(); ids=Counter()
                    for text in payload:
                        buf=text.encode(); sig=digest(buf); item=by_hash.get(sig)
                        digest_counts[sig]+=1
                        scales.append((len(buf),buf.count(b"\n")+(bool(buf) and not buf.endswith(b"\n"))))
                        if item:
                            ids[item["case"]]+=1
                        if auditor and digest_counts[sig]==1:
                            try:
                                auditor.parse(task,buf); verdict="valid"
                            except auditor.Invalid:
                                verdict="invalid"
                            except auditor.Unsupported:
                                verdict="unsupported"
                            validity[verdict]+=1
                    entry["payload"]={"emitted":len(payload),"distinct":len(digest_counts),
                       "within_call_repeats":len(payload)-len(digest_counts),"linked_case_ids":dict(ids),
                       "distinct_observed_other_origin":sum(sig in by_hash and by_hash[sig]["origin"]!=key for sig in digest_counts),
                       "distinct_never_observed":sum(sig not in by_hash for sig in digest_counts),
                       "max_bytes":max((s[0] for s in scales),default=0),"max_lines":max((s[1] for s in scales),default=0),
                       "distinct_input_validity":dict(validity) if auditor else None}
        if not row["source_artifacts"]:
            entry["source_in_arguments"]=p
        row["calls"].append(entry)
        calls[key]=sha
    missed=set(helpers)-set(calls)
    for key in sorted(missed,key=str):
        unmatched.append({"call":key[0],"artifact":key[1],"error":"helper manifest with no parsed tool call"})
    ast_hashes=defaultdict(list)
    for h,g in groups.items():
        if g["flow"].get("ast_sha256"):
            ast_hashes[g["flow"]["ast_sha256"]].append(h)
    for g in groups.values():
        g["same_ast_other_sources"]=[h for h in ast_hashes.get(g["flow"].get("ast_sha256"),[]) if h!=g["sha256"]]
        g["source_artifacts"]=sorted(set(g["source_artifacts"]))
    entries=[e for g in groups.values() for e in g["calls"]]
    discoveries=[r for e in entries for r in e["new_candidates"]]
    summary={"new_cases":sum(len(e["new_cases"]) for e in entries),
             "reference_successes_on_new_cases":sum(e["ref_success_new"] for e in entries),
             "executed_pairs":sum(e["pairs"] or 0 for e in entries),"raw_candidates":len(discoveries),
             "confirmed_targets":sorted({r["target"] for r in discoveries if r.get("independent_outcome")=="confirmed"}) if audit_rows else None,
             "helper_payloads":sum("payload" in e for e in entries),
             "distinct_normalized_syntax_trees":len(ast_hashes),
             "tool_event_status_counts":dict(event_status),"indexed_status_counts":counts([e["status"] for e in entries])}
    return {"task":task,"summary":summary,"session_path":prefix,"tool_events":wire_count,"tool_calls":len(calls),"generator_manifests":len(helpers),
            "distinct_sources":len(groups),"generators":list(groups.values()),"unindexed":unmatched}


def span(ids):
    if not ids:
        return "—"
    return ",".join(str(x) for x in ids[:8])+("…" if len(ids)>8 else "")


def markdown(report):
    lines=["# Индекс генераторов","",
       "Строка соответствует одному исходнику в одной задаче. Указаны номера вызовов модели, фокус адресного поиска, зафиксированные исполнения и номера сырых кандидатов. Полные SHA256, пути, seed, номера строк кода и списки case ID приведены в JSON.",
       "", "Признаки кода получены статическим обходом зависимостей от возвращаемого значения, включая условия ветвей и изменения коллекций. Совпадение AST игнорирует форматирование. Ссылки между вызовами функций статические и могут включать недостижимые ветви. Число выполненных внутренних испытаний и смысл функции оценки требуют отдельного наблюдения.",
       "", "В столбце повторов указаны пропуски уже известных входов по ответу инструмента. Максимальный размер измерен по сохранённому JSON-выводу генератора. Допустимость приведена для различных входов внутри вызова, когда передан офлайн-оценщик.", ""]
    lines+=["| Задача | Вызовы инструмента | Исходники | Новые входы | Эталон завершён | Исполнено пар | Сырые кандидаты | Подтверждённые цели |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for t in report["tasks"]:
        s=t["summary"]; accepted=s["confirmed_targets"]
        lines.append(f'| {t["task"]} | {t["tool_events"]} | {t["distinct_sources"]} | {s["new_cases"]} | '
                     f'{s["reference_successes_on_new_cases"]} | {s["executed_pairs"]} | {s["raw_candidates"]} | '
                     +("аудит отсутствует" if accepted is None else str(len(accepted)))+" |")
    lines.append("")
    for t in report["tasks"]:
        lines += [f'## Задача {t["task"]}',"",
          f'Обращения к инструменту — {t["tool_events"]}, с доступным кодом — {t["tool_calls"]}, сохранённые helper-манифесты — {t["generator_manifests"]}, разные исходники — {t["distinct_sources"]}.',
          "", "| SHA · вызовы / фокус | Статические признаки · фрагмент выбора | Входы · масштаб | Эталон / пары / кандидаты |",
          "| --- | --- | --- | --- |"]
        for g in t["generators"]:
            calls=g["calls"]; flow=g["flow"]; funcs=flow.get("functions",[])
            ranks=[x for fn in funcs for x in fn["order_or_extremum"]]
            guards=[x for fn in funcs for x in fn["enclosing_control"]+fn["expression_conditions"]]
            sinks=[x for fn in funcs for x in fn["return_or_mutation"]]
            inspect=(ranks or guards or sinks or [""])[0]
            valid=Counter()
            for c in calls:
                valid.update(c.get("payload",{}).get("distinct_input_validity") or {})
            focus=sorted(set(c["focus"] or "general" for c in calls))
            records=[r for c in calls for r in c["new_candidates"]]
            candidates=[r["id"] for r in records]
            confirmed=sorted({r["target"] for r in records if r.get("independent_outcome")=="confirmed"})
            def total(key):
                return sum(c.get(key) or 0 for c in calls)
            payloads=[c["payload"] for c in calls if "payload" in c]
            scale=max((p["max_bytes"] for p in payloads),default=None)
            n=sum(len(c["new_cases"]) for c in calls)
            features=", ".join(flow.get("syntactic_review_hints",[])) or flow.get("parse_error","—")
            firstcase=next((cid for c in calls for cid in c["new_cases"]),"—")
            text=(f'| {g["sha256"][:12]} · {span([c["call"] for c in calls])} / {", ".join(focus)} | '
                  +features+" · "+inspect.replace("|","\\|").replace("`","")+
                  f' | новые {n}, пропуски {total("known_skipped")}, макс. {scale if scale is not None else "н/д"} Б'
                  +(f', V/I/U {valid["valid"]}/{valid["invalid"]}/{valid["unsupported"]}' if valid else "")+
                  f' | {total("ref_success_new")}/{n} · пары {total("pairs")} · кандидаты {len(candidates)} '
                  +f'({span(candidates)}), пример {firstcase}'
                  +(f', подтверждены {", ".join(confirmed)}' if confirmed else "")+" |")
            lines.append(text)
        lines.append("")
    return "\n".join(lines)


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("input",type=Path)
    cli.add_argument("--json",type=Path,required=True)
    cli.add_argument("--markdown",type=Path,required=True)
    cli.add_argument("--auditor",type=Path,help="Optional trusted offline reliability.py for exact validity per distinct emitted input")
    args=cli.parse_args()
    store=Store(args.input)
    try:
        auditor=audit_module(args.auditor)
        prefixes=store.tasks()
        if not prefixes:
            cli.error("no tasks/*/task.json in this directory or ZIP")
        report={"analysis":"static generator flow and observed tool executions","internal_trial_count_observed":False,
                "auditor_sha256":digest(args.auditor.read_bytes()) if auditor else None,
                "tasks":[review_task(store,prefix,auditor) for prefix in prefixes]}
        args.json.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
        args.markdown.write_text(markdown(report))
        print(json.dumps([{"task":t["task"],"tool_events":t["tool_events"],"calls":t["tool_calls"],"sources":t["distinct_sources"],"unindexed":len(t["unindexed"])} for t in report["tasks"]]))
    finally:
        if store.zip:
            store.zip.close()
