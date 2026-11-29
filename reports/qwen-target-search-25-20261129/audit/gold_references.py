from pathlib import Path
import hashlib, json, sys, time, zipfile
sys.path.insert(0,str(Path('hse-agent-v3').resolve()))
from harness.dataset import TaskSet
from harness.runtime.config import configuration
from harness.runtime.sandbox import Docker
root = Path('reference-check')
root.mkdir(exist_ok=True)
cfg = configuration(Path('config.json'),harness=True,llm='openrouter-coder-next')
rows = {}
with zipfile.ZipFile('counterexamples.zip') as z:
    for i in range(1,6):
        task = TaskSet.load(Path('problems')/str(i),cfg)
        with Docker(cfg['sandbox'],task.limits,time.monotonic()+120) as box:
            prog=task.reference
            build=box.perform('build','reference',prog.language,prog.source)
            if build.status != 'success':
                raise RuntimeError((i,build.status,build.stderr[:160]))
            for j in range(1,6):
                sid=f'{i}-{j}'
                inp=z.read(sid+'.in')
                ans=z.read(sid+'.ans')
                run=box.perform('run','reference',prog.language,inp)
                (root/(sid+'.stdout')).write_bytes(run.stdout)
                rows[sid]={'status':run.status,'input_sha256':hashlib.sha256(inp).hexdigest(),'byte_match':ans==run.stdout,'token_match':ans.split()==run.stdout.split(),'cpu_seconds':run.metrics.get('cpu_seconds')}
        (root/'comparison.json').write_text(json.dumps(rows,indent=2))
