#!/usr/bin/python3 -I
"""Place runsc's sandbox and gofer in a resource-limited user systemd scope.

Docker's delegated user manager owns the scope. No host cgroup write is needed
by runsc. The limits come from the trusted broker's OCI config.
"""
import json
import os
import sys
import uuid
from pathlib import Path

args=[a for a in sys.argv[1:] if a!="--systemd-cgroup"]
runtime=["/usr/local/bin/runsc","--ignore-cgroups",*args]
if "create" in args:
    bundle=Path.cwd()
    for i,arg in enumerate(args):
        if arg in ("-b","--bundle"):
            bundle=Path(args[i+1])
        if arg.startswith("--bundle="):
            bundle=Path(arg.partition("=")[2])
    conf=json.loads((bundle/"config.json").read_bytes())
    resources=conf["linux"]["resources"]
    memory=int(resources["memory"]["limit"])
    pids=int(resources["pids"]["limit"])
    cpu=resources["cpu"]
    if not (32*2**20<=memory<=1536*2**20 and 1<=pids<=64 and cpu["quota"]==cpu["period"]):
        sys.exit("unexpected sandbox limits")
    name="ch-sandbox-"+uuid.uuid4().hex
    runtime=["/usr/bin/systemd-run","--scope","--user","--quiet","--unit="+name,
             "-p","CPUQuota=100%","-p",f"MemoryMax={memory}","-p","MemorySwapMax=0",
             "-p",f"TasksMax={pids}",*runtime]
os.execv(runtime[0],runtime)
