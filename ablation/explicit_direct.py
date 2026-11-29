"""One separate direct attempt per frozen task, using an explicit objective and the same JSON contract."""
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
import argparse, json, sqlite3, sys

frozen,data,manifest,translations,out=map(Path,sys.argv[1:])
sys.path.insert(0,str(frozen.resolve()/'ablation'))
import study
import os
os.umask(0o077)
with closing(sqlite3.connect(out/'ledger.sqlite')) as db:
    remaining=99-db.execute("select count(*) from calls").fetchone()[0]
path=out/'explicit_direct'
path.mkdir(exist_ok=False)
(path/'ledger.sqlite').symlink_to((out/'ledger.sqlite').resolve())
report={'remaining_before':remaining,'tasks':{}}
args=argparse.Namespace(data=data,manifest=manifest,translations=translations,out=path)
orig=study.context_policy
reserve=study.Ledger.reserve
def instruction(task):
    return orig(task)+" Find one valid input for which the submission gives a mathematically wrong answer and the reference gives a correct answer."
def charge(self,task,arm):
    reserve(self,task,'explicit_direct')
if remaining>=len(study.TASKS):
    with patch.object(study,'CAP',1),patch.object(study,'context_policy',instruction),patch.object(study.Ledger,'reserve',charge):
        for task in study.TASKS:
            study.run_arm(args,task,'direct_multi')
            r=json.loads((path/task/'direct_multi/result.json').read_bytes())
            report['tasks'][task]=dict(calls=r['calls'],chosen=r['chosen'],outcomes=r['outcomes'],stop=r['stop'])
            if any(c['http']!=200 for c in r['calls']):
                break
study.write(path/'summary.json',report)
