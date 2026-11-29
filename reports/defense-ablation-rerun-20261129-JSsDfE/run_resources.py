"""Read a frozen run and publish aggregate usage and execution metadata only."""
import hashlib,json,sqlite3,sys
from collections import Counter,defaultdict
from datetime import datetime,timezone
from pathlib import Path
base=Path(sys.argv[1]).resolve(); out=Path(sys.argv[2])
def read(p):return json.loads(p.read_bytes())
def stamp(t):return datetime.fromtimestamp(t,timezone.utc).isoformat()
run=base/'run'; pilot=read(base/'pilot.json'); pb=read(next((base/'pilot-run').glob('*/result.json')))
pre=read(base/'controls/preflight/results.json')
stages=defaultdict(lambda:dict(execution_records=0,cpu_known=0,cpu_seconds=0.0,wall_seconds=0.,status=Counter()))
for root,key in [(run,'search'),(base/'controls','preflight'),(base/'pilot-run','pilot')]:
 for p in root.rglob('execution.json'):
  try:j=read(p)
  except (OSError,ValueError):continue
  parts=p.relative_to(root).parts
  if 'cpu_seconds' not in j and 'wall_seconds' not in j:continue
  stage=key
  if key=='search':
   if parts[0]=='_offline':stage='independent_replay'
   elif 'helpers' in parts:stage='helper'
   elif 'verification' in parts:stage='verification'
   elif 'local' in parts:stage='direct_selection'
   else:stage='agent_search'
  stage+=('_build' if j.get('phase')=='build' or 'build' in parts else '_run')
  s=stages[stage];s['execution_records']+=1;s['status'][j.get('status','unknown')]+=1
  if j.get('cpu_seconds') is not None:
   s['cpu_known']+=1;s['cpu_seconds']+=j['cpu_seconds']
  s['wall_seconds']+=j.get('wall_seconds') or 0.
for s in stages.values():
 for name in ('cpu_seconds','wall_seconds'):s[name]=round(s[name],6)
calls=[read(p) for p in run.glob('*/*/wire/*/meta.json')]
ledger=sqlite3.connect(run/'ledger.sqlite').execute('select count(*) from calls').fetchone()[0]
usages=[x.get('usage') or {} for x in calls]+[x.get('usage') or {} for x in pilot]
pmeta=[read(p) for p in (base/'pilot-run').glob('*/tasks/*/agent/calls/*/metadata.json')]
usages+= [x.get('usage') or {} for x in pmeta]
http=Counter(str(x.get('http')) for x in calls);exits={role:Counter() for role in ('reference','submission')}
for row in pre['pairs'].values():
 for role in exits:exits[role].update(row[role]['sample_status_counts'])
q=read(next((base/'controls/preflight').glob('*/reference/environment.json')))
z={'physical_calls':ledger+len(pilot)+pb['llm_calls'],'main_calls':ledger,'wire_meta':len(calls),'main_http':http,'main_finish':Counter(str(x.get('finish_reason')) for x in calls),
 'tokens_known':{k:sum(x.get(k,0) for x in usages) for k in ('total_tokens','prompt_tokens','completion_tokens')},'usage_unknown':ledger+len(pilot)+pb['llm_calls']-sum('total_tokens' in x for x in usages),
 'cost_usd':None,'provider_returns_price':False,'pilot':{'parallel_short_calls':len(pilot),'parallel_seconds':[x['seconds'] for x in pilot],'harness_calls':pb['llm_calls'],'harness_seconds':pb['elapsed_seconds'],'harness_http':dict(Counter(str(x.get('http_status')) for x in pmeta)), 'harness_finish':dict(Counter(str(x.get('finish_reason')) for x in pmeta))},
 'preflight':exits,'toolchain':q['toolchain'],'image':q['image_id'],'worker_cpu':stages,'search_first_utc':stamp(min(x['start'] for x in calls)),'search_last_utc':stamp(max(x['end'] for x in calls)),
 'usage_note':'Search + both pilot components. CPU sums cover saved process executions inside cgroups; no scheduler or provider CPU.'}
out.write_text(json.dumps(z,indent=2)+'\n')
