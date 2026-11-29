"""Reissue only the transport-failed generation and the generation skipped after it."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
from unittest.mock import patch
frozen,data,manifest,translations,out=map(Path,sys.argv[1:])
sys.path.insert(0,str(frozen.resolve()/'ablation'))
import argparse, demo
initial=json.loads((out/'demo/results.json').read_bytes())
failed=initial['abc156_c']['generated']
assert failed['http']==429 and failed['diagnostic']['error']['code']=='proxy_concurrency_limit'
assert initial['abc127_e']['generated']['status']=='not_run_provider_stop'
assert initial['agc034_a']['generated']['status']=='parse_error'
recovery=out/'recovered_demo'
recovery.mkdir(exist_ok=False)
(recovery/'ledger.sqlite').symlink_to((out/'ledger.sqlite').resolve())
with closing(sqlite3.connect(out/'ledger.sqlite')) as db:
    assert db.execute('select count(*) from calls').fetchone()[0] <= 94
args=argparse.Namespace(data=data,manifest=manifest,translations=translations,out=recovery)
with patch.object(demo,'TASKS',('abc156_c','abc127_e')):
    demo.run(args)
