"""Post-hoc, non-scoring audit of responses consisting solely of a fenced JSON object."""
import json
import re
import sys
from pathlib import Path
frozen, run, manifest, dataset, translations, out = map(Path, sys.argv[1:])
sys.path.insert(0,str(frozen.resolve() / 'ablation'))
from study import TASKS, parse_stdin, replay, study_config, taskset, write
from preflight import official_samples

manifest = json.loads(manifest.read_bytes())
report={}
for task in TASKS:
    folder=run/task/'direct_multi'
    if not (folder/'result.json').exists():
        continue
    data=taskset(dataset,manifest,task,translations,'direct_multi')
    row=next(r for r in manifest['pairs'] if r['task']==task)
    samples=official_samples(data.statement,row['official_sample_count'])
    keys,proposals={},{}
    for path in sorted(folder.glob('wire/*/response.json')):
        obj=json.loads(path.read_bytes())['choices'][0]
        content=(obj['message'].get('content') or '').strip()
        key=path.parent.name
        keys[key]=dict(finish_reason=obj['finish_reason'],format='other')
        raw=parse_stdin(content)
        if raw is not None:
            keys[key]['format']='strict'
        else:
            match=re.fullmatch(r'```(?:json)?\s*\n(.*?)\n```',content,re.S)
            if match:
                raw=parse_stdin(match[1])
                if raw is not None:
                    keys[key]['format']='fenced_json'
                    proposals[key]=raw.encode()
        if raw is not None:
            keys[key]['official_sample']=next((s.label for s in samples if s.stdin.rstrip(b'\n')==raw.encode().rstrip(b'\n')),None)
    verdicts=replay(data,study_config('direct_multi'),out/task,proposals)
    for key,v in verdicts.items():
        keys[key]['unwrapped_verdict']=v
    report[task]=keys
write(out/'aggregates.json',report)
