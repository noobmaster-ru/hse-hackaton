"""Container entrypoint. All writable files live in the per-run tmpfs."""
import base64
import json
import os
import subprocess
import sys
from pathlib import Path

job = json.load(sys.stdin)
if job["op"] == "compile":
    Path("source.cpp").write_bytes(base64.b64decode(job["files"]["source"]))
    result = subprocess.run(["g++","-O2","-pipe","-std="+job["std"],"source.cpp","-o","program"],
                            stdout=sys.stderr)
    if result.returncode:
        sys.exit(1)
    sys.stdout.buffer.write(Path("program").read_bytes())
else:
    for name, content in job["files"].items():
        Path(name).write_bytes(base64.b64decode(content))
    os.chmod("program",0o500)
    with open("input","rb") as input_stream:
        os.dup2(input_stream.fileno(),0)
    sys.stderr.buffer.write(b"CODEHACKER_READY\n")
    sys.stderr.buffer.flush()
    os.execv("./program",["./program",*job.get("args",[])])
