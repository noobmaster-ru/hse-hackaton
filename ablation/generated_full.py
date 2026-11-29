"""Additional P2 cohort, specified before Qwen solution generation. Shares the physical ledger."""
import argparse
import json
from pathlib import Path
import sqlite3
import sys
from contextlib import closing
from unittest.mock import patch

frozen,data,manifest,translations,out = map(Path,sys.argv[1:])
sys.path.insert(0,str(frozen.resolve()/'ablation'))
import study
from dataset_eval import evaluate

def read(p):
    return json.loads(p.read_bytes())
def used():
    with closing(sqlite3.connect(out/'ledger.sqlite')) as db:
        return db.execute("select count(*) from calls").fetchone()[0]

before=used()
# Same budget for all three programs, independent of observed pass rates.
cap=min(study.CAP,(99-before)//len(study.TASKS))
demo=read(out/'demo/results.json')
result={'physical_before':before,'per_task_cap':cap,'tasks':{}}
extension=out/"generated_full"
extension.mkdir(exist_ok=False)
(extension/"ledger.sqlite").symlink_to((out/"ledger.sqlite").resolve())
args=argparse.Namespace(data=data,manifest=manifest,translations=translations,out=extension)
original=study.taskset
def generated(dataset, frozen_manifest, task, translation_dir, arm):
    programs=original(dataset,frozen_manifest,task,translation_dir,arm)
    source=(out/'demo'/task/'generate/solution.py').read_bytes()
    name,=programs.submissions
    programs.submissions={name:study.Program(source,'py')}
    return programs

for task in study.TASKS:
    if any(read(p).get('http') in (401,402,403,429) for p in out.rglob('error.json')):
        result['tasks'][task]={'status':'not_run_provider_stop'}
    elif cap==0 or demo.get(task,{}).get('generated',{}).get('status')!='generated':
        result['tasks'][task]={'status':'not_run_budget_or_no_program'}
    else:
        with patch.object(study,'taskset',generated), patch.object(study,'CAP',cap):
            study.run_arm(args,task,'demo_full')
        r=read(extension/task/'demo_full/result.json')
        result['tasks'][task]={'status':'finished','calls':len(r['calls']),'stop':r['stop'],
            'accepted':r['outcomes'].get(r['chosen'])=='accepted',
            'oracle':'accepted' in r['outcomes'].values(),'replayed_proposals':len(r['outcomes']),
            'tokens':{k:sum((c.get('usage') or {}).get(k,0) for c in r['calls']) for k in
                     ('prompt_tokens','completion_tokens','total_tokens')}}
    result['physical_after']=used()
    study.write(out/'demo_full_summary.json',result)
