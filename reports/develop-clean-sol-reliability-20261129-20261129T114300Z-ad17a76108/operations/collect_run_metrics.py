#!/usr/bin/env python3
"""Read a run root or logs.zip. Emit measurements and evidence IDs, never raw stdin, source, or response text."""
import argparse
import ast
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
import hashlib
import importlib.util
import sys
import json
from pathlib import Path, PurePosixPath
import re
from statistics import median
from zipfile import ZipFile


class Store:
    def __init__(self, path):
        self.path = path
        self.zip = ZipFile(path) if path.is_file() else None
        self.names = {n for n in self.zip.namelist() if not n.endswith('/')} if self.zip else None

    def files(self, prefix, pattern):
        if self.zip:
            return sorted(n for n in self.names if n.startswith(prefix)
                          and PurePosixPath(n[len(prefix):]).match(pattern)
                          and n[len(prefix):].count('/') == pattern.count('/'))
        return sorted(p.relative_to(self.path).as_posix() for p in (self.path / prefix).glob(pattern) if p.is_file())

    def raw(self, name):
        if self.zip:
            return self.zip.read(name)
        return (self.path / name).read_bytes()

    def read(self, name, default=None):
        if self.zip:
            if name not in self.names:
                return default
            with self.zip.open(name) as stream:
                return json.load(stream)
        file = self.path / name
        if file.is_file():
            with file.open() as stream:
                return json.load(stream)
        return default


def shape(values):
    values = [v for v in values if isinstance(v, (int, float))]
    return {'n': len(values), 'p50': median(values) if values else None, 'max': max(values, default=None)}


def family(code):
    """Describe syntax of returned generators. Never claim executed internal trials or semantic scoring."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError):
        return 'unparsed'
    nodes = list(ast.walk(tree))
    if any(isinstance(n, ast.Call) and ((isinstance(n.func, ast.Name) and n.func.id in ('sorted','min','max')) or
           (isinstance(n.func, ast.Attribute) and n.func.attr in ('sort','nlargest','nsmallest'))) for n in nodes):
        return 'contains_order_or_extremum'
    if any(isinstance(n, (ast.For,ast.While,ast.comprehension)) for n in nodes):
        return 'loop_or_comprehension'
    return 'straight_line'


def summary_by_kind(rows):
    return dict(Counter(str(row.get('kind')) + '/' + str(row.get('mode')) for row in rows))


def bill(rows):
    result = {'physical_calls': len(rows), 'by_kind_mode': summary_by_kind(rows)}
    for key in ('prompt_tokens','completion_tokens','total_tokens','cached_tokens','reasoning_tokens','cost_usd'):
        values = [r[key] for r in rows if r.get(key) is not None]
        result[key + '_observed'] = (str(sum((Decimal(str(x)) for x in values), Decimal(0))) if key == 'cost_usd' else sum(values))
        result[key + '_missing_calls'] = len(rows)-len(values)
    result['request_bytes'] = shape(r.get('bytes') for r in rows)
    result['prompt_tokens'] = shape(r.get('prompt_tokens') for r in rows)
    result['http'] = dict(Counter(str(r['http']) for r in rows))
    result['status'] = dict(Counter(str(r['status']) for r in rows))
    result['retry_calls'] = sum(r['retry_of'] is not None for r in rows)
    return result


def call_row(store, path):
    m = store.read(path)
    response = store.read(path.rsplit('/',1)[0] + '/response.json', {})
    usage = response.get('usage') or {}
    fallback = m.get('usage') or {}
    return {'id':m['call_id'],'episode':m.get('episode_id'),'kind':m.get('request_kind'),
            'mode':m.get('search_mode'),'focus':m.get('focused_target'),'retry_of':m.get('retry_of'),
            'status':m.get('status'),'http':m.get('http_status'),'finish':m.get('finish_reason'),
            'started_at':m.get('started_at'),'finished_at':m.get('finished_at'),'bytes':m.get('request_bytes'),
            'context_view':m.get('context_view'),'effective_context_bytes':m.get('effective_context_bytes'),
            'forced_tool':m.get('forced_tool'), 'cost_usd':usage.get('cost'),
            'cost_source':'response.usage.cost' if usage.get('cost') is not None else None,
            'cached_tokens':(usage.get('prompt_tokens_details') or {}).get('cached_tokens'),
            'reasoning_tokens':(usage.get('completion_tokens_details') or {}).get('reasoning_tokens'),
            **{k:usage.get(k,fallback.get(k)) for k in ('prompt_tokens','completion_tokens','total_tokens')}}


def collect(store, prefix, auditor=None):
    def read(name, default=None):
        return store.read(prefix+name, default)
    def paths(pattern):
        return store.files(prefix, pattern)
    inventory = read('task.json')
    result = read('result.json') or read('progress.json',{})
    run_prefix = prefix.split('/tasks/')[0]
    batch = store.read(run_prefix+'/result.json',{})
    calls = [call_row(store,p) for p in paths('agent/calls/*/metadata.json')]
    names = inventory['solutions']
    aliases = {f'variant-{i}':sid for i,sid in enumerate(names,1)}
    pairs = {sid:{'execution_outcomes':Counter(),'outcome_example':{},'candidate_count':0,
                  'raw_candidate_examples':[], 'verifications':Counter(),'verification_example':{},
                  'executed_pairs':0,'max_cpu_seconds':None,'max_peak_memory_bytes':None,
                  'search_cpu_seconds':0.,'oom_observations':0} for sid in names}
    cases_by_call, ref_reasons = defaultdict(Counter), Counter()
    failure_ids, observed_cases = {}, 0
    admissibility, input_reasons, scale = Counter(), Counter(), {}
    for path in paths('observations/*/comparison.json'):
        obs = store.read(path)
        case = obs['id']
        origin = store.read(path.rsplit('/',1)[0]+'/origin.json',{}).get('call_origin') or {}
        call = origin.get('call_id')
        seen = cases_by_call[call]
        seen['unique'] += 1
        valid = None
        if auditor is not None:
            data = store.raw(path.rsplit('/',1)[0]+'/input.txt')
            if hashlib.sha256(data).hexdigest() != store.read(path.rsplit('/',1)[0]+'/origin.json')['sha256']:
                raise ValueError(f'input digest mismatch at {path}')
            try:
                auditor.parse(inventory['problem_id'], data)
                valid = 'valid'
            except auditor.Invalid as exc:
                valid = 'invalid'
                input_reasons[str(exc)] += 1
            except auditor.Unsupported as exc:
                valid = 'unsupported'
                input_reasons[str(exc)] += 1
            admissibility[valid] += 1
            seen['inputs_'+valid] += 1
            if valid == 'valid' and len(data) > scale.get('bytes',-1):
                scale = {'bytes':len(data),'case':case,'call':call}

        observed_cases += 1
        if obs.get('reference_issue',True):
            ref = obs.get('reference',{}).get('execution_status','unknown')
            reason = ref if ref != 'success' else 'incomplete'
            ref_reasons[reason] += 1
            failure_ids.setdefault(reason,{'call':call,'case':case})
            seen['reference_failures'] += 1
        else:
            seen['reference_successes'] += 1
        for alias,row in obs.get('outcomes',{}).items():
            if alias not in aliases:
                continue
            pair = pairs[aliases[alias]]
            cls = row.get('status','unknown')
            pair['execution_outcomes'][cls] += 1
            pair['outcome_example'].setdefault(cls,{'case':case,'call':call})
            if not row.get('executed'):
                continue
            pair['executed_pairs'] += 1
            if valid:
                k = valid + '_executed_pairs'
                pair[k] = pair.get(k, 0) + 1
            seen['executed_pairs'] += 1
            measured = row.get('resources',{})
            for key in ('cpu_seconds','peak_memory_bytes'):
                v = measured.get(key)
                if v is not None and (pair['max_'+key] is None or v>pair['max_'+key]):
                    pair['max_'+key] = v
                    pair['max_'+key+'_at'] = {'case':case,'call':call}
            if 'cpu_seconds' in measured:
                pair['search_cpu_seconds'] += measured['cpu_seconds']
            if row.get('failure_type') == 'memory_limit':
                pair['oom_observations'] += 1
    for path in paths('candidates/candidate-*.json'):
        c = store.read(path)
        pair = pairs[c['target']]
        pair['candidate_count'] += 1
        if len(pair['raw_candidate_examples'])<3:
            pair['raw_candidate_examples'].append({'id':c['candidate_id'],'case':c['case_id'],
                'call':(c.get('call_origin') or {}).get('call_id'),'sha256':c['sha256'],'class':c['failure_type']})
    for path in paths('verification/candidate-*/attempt-*/summary.json'):
        v = store.read(path)
        key = v.get('reason') or v['status']
        pair = pairs[v['target']]
        pair['verifications'][key] += 1
        pair['verification_example'].setdefault(key,{'case':v['case_id'],'candidate':v['candidate_id'],
               'attempt':PurePosixPath(path).parent.name,'call':(v.get('origin') or {}).get('call_id'),
               'checker':v['checker_sha256']})
    for sid,pair in pairs.items():
        solution=result.get('solutions',{}).get(sid,{})
        pair['selected'] = {k:solution[k] for k in ('status','stop_reason','candidate_id','case_id','failure_type',
                             'verification','checker_sha256','pending_candidates') if k in solution}
    groups = []
    for p in paths('verification/groups/group-*.json'):
        g=store.read(p)
        if any(k in g for k in ('revision_status','final_review')) or g.get('active_checker_before')!=g.get('active_checker_after'):
            groups.append({'group':PurePosixPath(p).stem,'call':(g.get('origin') or {}).get('call_id'),
                        'hash':g.get('checker_sha256'),'before':g.get('active_checker_before'),
                        'after':g.get('active_checker_after'),'revision':g.get('revision_status'),
                        'review':bool(g.get('final_review')),'controls':[{k:c.get(k) for k in ('control','entry','actual','expected','status') if k in c} for c in g.get('controls',[])],
                        'replayed':{sid:r.get('status') for sid,r in g.get('staged_replays',{}).items()}})
    built = set()
    for p in paths('helpers/*/manifest.json'):
        h=store.read(p)
        if h.get('entries')==['generate'] and store.read(p.rsplit('/',1)[0]+'/1/execution.json',{}).get('status')=='success':
            origin=h.get('origin') or {}
            built.add((origin.get('call_id'),origin.get('tool_call_id')))
    tools = []
    for p in paths('agent/calls/*/tool-*.json'):
        event=store.read(p)
        r=event.get('result') or {}
        name=event['name']
        entry={'call':event['call_id'],'tool':name,'status':r.get('status'),'focus':event.get('focused_target'),
               'replayed':bool(event.get('replayed'))}
        for k in ('tested','duplicates','reference_issues','returned','requested','executed_pairs','reference_successes','repeat_of_call'):
            if k in r:
                entry[k]=r[k]
        if name=='run_generator':
            try:
                args=json.loads(event.get('arguments','{}')); src=args.get('python_code','')
                entry.update(source_sha256=hashlib.sha256(src.encode()).hexdigest(),seed=args.get('seed'),
                             count=args.get('count'),syntax=family(src))
            except (ValueError,TypeError,AttributeError):
                entry['syntax']='unparsed'
            entry['helper_executed_successfully']=(entry['call'],event.get('tool_call_id')) in built and not entry['replayed']
        tools.append(entry)
    episodes=[]
    for p in paths('agent/episodes/*/episode.json'):
        ep=store.read(p)
        episodes.append({k:ep.get(k) for k in ('episode_id','search_mode','focused_target','status','first_search_call','last_search_call','trigger')})
    search_calls=sorted({r['call'] for r in tools if r['tool'] in ('test_input','run_generator')})
    for entry in tools:
        if entry.get('reference_issues') and entry['reference_issues']==entry.get('tested'):
            nxt=next((c for c in search_calls if c>entry['call']),None)
            entry['next_search_call']=nxt
            entry['next_search_new_cases']=dict(cases_by_call.get(nxt,{}))
    by_call = defaultdict(list)
    for tool in tools:
        by_call[tool['call']].append(tool)
    repeated_only = [cid for cid,rows in by_call.items()
                     if all(r['tool'] in ('run_generator','test_input') and r.get('status') in
                            ('duplicate_input','no_new_inputs','duplicate_generator') for r in rows)]
    only_invalid = [cid for cid,rs in cases_by_call.items() if rs['unique'] and rs['unique']==rs.get('inputs_invalid')
                    and all(r['tool'] in ('run_generator','test_input') for r in by_call[cid])]
    only_ref_failure = [cid for cid,rs in cases_by_call.items() if rs['unique'] and rs['unique']==rs.get('reference_failures')
                        and all(r['tool'] in ('run_generator','test_input') for r in by_call[cid])]
    agent=result.get('agent',{})
    return {'task':inventory['problem_id'],'session':PurePosixPath(run_prefix).name,
        'started_at':batch.get('started_at'),'finished_at':batch.get('finished_at'),
        'status':result.get('status','partial'),'stop':result.get('stop_reason'),'elapsed_seconds':result.get('elapsed_seconds'),
        'code_fingerprint':batch.get('source_sha256'),'config_sha256':batch.get('config_sha256'),
        'budgets':batch.get('budgets'),'image_id':read('build/reference/environment.json',{}).get('image_id'),
        'counts':result.get('counts',{}),'context_recoveries':agent.get('context_recoveries'),
        'locally_verified':result.get('locally_verified_pairs'),'local_unspent_physical_calls':
              result.get('max_total_calls',0)-len(calls) if 'max_total_calls' in result else None,
        'admissibility':admissibility if auditor is not None else None,'invalid_or_unsupported_causes':input_reasons,
        'largest_valid_input':scale or None,'only_duplicate_search_calls':repeated_only,
        'only_invalid_new_inputs_search_calls':only_invalid if auditor is not None else None,
        'only_failed_references_search_calls':only_ref_failure,'observed_unique_inputs':observed_cases,'reference_failures':ref_reasons,'reference_failure_examples':failure_ids,
        'cases_by_original_call':dict(cases_by_call),'calls':calls,'billing':bill(calls),'pairs':pairs,
        'checker_transitions':groups,'episodes':episodes,'tools':tools}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path,help="Directory containing out/, out/ itself, or logs.zip")
    parser.add_argument('--out',required=True,type=Path)
    parser.add_argument('--tasks',nargs='+',default=list('12345'),help='Official session labels; default 1 2 3 4 5')
    parser.add_argument('--input-auditor',type=Path,help='Trusted offline reliability.py to classify every unique input. Run only after search.')
    args=parser.parse_args()
    auditor=None
    if args.input_auditor:
        p=args.input_auditor.resolve()
        sys.path.insert(0,str(p.parent))
        spec=importlib.util.spec_from_file_location('offline_input_auditor',p)
        auditor=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(auditor)
    store=Store(args.root)
    sessions=[]
    for t in args.tasks:
        possible=[]
        for base in ('out/',''):
            possible.extend(store.files(base+t+'/', '*/tasks/'+t+'/task.json'))
        if len(possible)>1:
            parser.error(f'ambiguous multiple sessions for task {t}; use a root containing the measured run only')
        if possible:
            sessions.append(collect(store,possible[0][:-len('task.json')],auditor))
    if not sessions:
        parser.error('no matching tasks found')
    rows = [row for s in sessions for row in s['calls']]
    starts = [datetime.fromisoformat(s['started_at']) for s in sessions if s['started_at']]
    ends = [datetime.fromisoformat(s['finished_at']) for s in sessions if s['finished_at']]
    report = {'format':'run-trace-metrics/1','tasks_seen':len(sessions),'tasks_planned':len(args.tasks),
              'input_auditor_sha256':hashlib.sha256(args.input_auditor.read_bytes()).hexdigest() if auditor else None,
              'billing':bill(rows),'wall_seconds':(max(ends)-min(starts)).total_seconds()
              if len(starts)==len(ends)==len(sessions)==len(args.tasks) else None, 'sessions':sessions,
              'notes':['Billing uses observed response.usage.cost in USD; missing calls are counted separately.',
                       'Syntax labels are candidates for manual inspection. Internal trials and executed score selection are unknown.',
                       'Pair execution counts come from observation outcomes with executed=true; local statuses require independent replay.']}
    args.out.write_text(json.dumps(report,indent=2,ensure_ascii=False)+'\n')
    print(json.dumps({k:report[k] for k in ('tasks_seen','tasks_planned','billing','wall_seconds')},ensure_ascii=False))

if __name__=='__main__':
    main()
