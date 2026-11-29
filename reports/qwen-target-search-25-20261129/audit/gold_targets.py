from pathlib import Path
import json,sys,time,zipfile
sys.path.insert(0,str(Path('hse-agent-v3').resolve()))
from harness.dataset import TaskSet
from harness.runtime.config import configuration
from harness.runtime.sandbox import Docker
from semantics import accepts,inputs
cfg=configuration(Path('config.json'),harness=True,llm='openrouter-coder-next')
r={}
z=zipfile.ZipFile('counterexamples.zip')
for t in map(str,range(1,6)):
    task=TaskSet.load(Path('problems')/t,cfg)
    for sid,prog in task.submissions.items():
        if sid=='5-5':
            r[sid]={'status':'reference_only'}
            continue
        d=z.read(sid+'.in');a=z.read(sid+'.ans');parsed=inputs(t,d)
        with Docker(cfg['sandbox'],task.limits,time.monotonic()+120) as box:
            build=box.perform('build','submission',prog.language,prog.source)
            if build.status!='success':r[sid]={'status':'build_'+build.status};continue
            x=box.perform('run','submission',prog.language,d)
            status=('accepted' if accepts(t,parsed,a,x.stdout) else 'wrong_answer') if x.status=='success' else x.status
            r[sid]={'status':status,'cpu_seconds':x.metrics.get('cpu_seconds'),'oom_kills':x.metrics.get('oom_kills')}
    Path('reference-check/variants.json').write_text(json.dumps(r,indent=2))
