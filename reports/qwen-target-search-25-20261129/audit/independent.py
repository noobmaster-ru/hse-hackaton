"""Audit the model's actual search inputs on fresh sandboxes and score submitted programs."""
import hashlib,json,sys,time
from collections import Counter
from functools import lru_cache
from pathlib import Path
sys.path.insert(0,str(Path('hse-agent-v3').resolve()))
from harness.dataset import TaskSet
from harness.runtime.config import configuration
from harness.runtime.sandbox import Docker
from semantics import accepts,inputs

def read(path):
    return json.loads(path.read_bytes())
def verdict(t,parsed,ref,stdout,status,metrics):
    if status=='success':
        return 'accepted' if accepts(t,parsed,ref,stdout) else 'wrong_answer'
    if status=='time_limit' and metrics.get('cpu_seconds',0)>2:return status
    if status=='memory_limit' and metrics.get('oom_kills',0)>0:return status
    if status=='runtime_error' and metrics.get('signal') is None and (metrics.get('exit_code') or 0)>0:return status
    return 'unconfirmed'
t=sys.argv[1];root=next((Path('out')/t).iterdir());files=root/'tasks'/t
report=read(files/'result.json');cfg=read(root/'config.json')
task=TaskSet.load(Path('problems')/t,cfg)
save=Path('independent')/t;save.mkdir(parents=True,exist_ok=True)
rows={}
@lru_cache(maxsize=8)
def parse(case):
    d=(files/'observations'/case/'input.txt').read_bytes()
    return d,inputs(t,d)
for sid,prog in task.submissions.items():
    row=report['solutions'][sid]
    originals=sorted(read(p)['case_id'] for p in (files/'candidates').glob('*.json') if read(p)['target']==sid)
    cases=list(dict.fromkeys(([row['case_id']] if row.get('case_id') else [])+originals))
    out=rows[sid]={'harness_status':row['status'],'harness_case':row.get('case_id'),'harness_failure':row.get('failure_type'),'checked_cases':0,'discarded':{},'status':'no_confirmed_witness'}
    rejected=Counter()
    for case in cases:
        out['checked_cases']+=1
        try:d,parsed=parse(case)
        except (ValueError,IndexError,OverflowError):
            rejected['invalid_or_unchecked_input']+=1;continue
        obs=files/'observations'/case
        ref=(obs/'reference/stdout.txt').read_bytes()
        if not accepts(t,parsed,ref,ref):
            rejected['reference_output']+=1;continue
        ex=read(obs/sid/'execution.json')
        v=verdict(t,parsed,ref,(obs/sid/'stdout.txt').read_bytes(),ex['status'],ex)
        if v in ('accepted','unconfirmed'):
            rejected[v]+=1;continue
        with Docker(cfg['sandbox'],task.limits,time.monotonic()+120) as box:
            refprog=task.reference
            for name,p in (('reference',refprog),('submission',prog)):
                b=box.perform('build',name,p.language,p.source)
                if b.status!='success':raise RuntimeError((sid,name,b.status))
            fresh=box.perform('run','reference',refprog.language,d)
            got=box.perform('run','submission',prog.language,d)
        repeat=verdict(t,parsed,fresh.stdout,got.stdout,got.status,got.metrics)
        if fresh.status!='success' or not accepts(t,parsed,ref,fresh.stdout) or repeat!=v:
            rejected['did_not_repeat']+=1;continue
        m=read(obs/'origin.json')['call_origin']; meta=read(files/'agent/calls'/f"{m['call_id']:03}"/'metadata.json')
        out.update(status='confirmed',case=case,failure=v,sha256=hashlib.sha256(d).hexdigest(),
                   source_call=m['call_id'],search_mode=meta['search_mode'],focused_target=meta.get('focused_target'),
                   in_harness_final=row.get('case_id')==case,cpu_seconds=got.metrics.get('cpu_seconds'),oom_kills=got.metrics.get('oom_kills'))
        (save/(sid+'.in')).write_bytes(d);(save/(sid+'.ans')).write_bytes(fresh.stdout)
        break
    out['discarded']=dict(rejected)
    (save/'results.json').write_text(json.dumps(rows,indent=2))
