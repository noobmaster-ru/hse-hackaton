#!/usr/bin/env python3
"""Stream a finished run into a separate, verified ZIP without exposing credential matches."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import zipfile

BLOCK=1024*1024
PATTERNS=[re.compile(p,re.I) for p in (
    rb'sk-or-v1-[a-z0-9]{24,}', rb'(?<![a-z0-9])sk-(?:proj-)?[a-z0-9_-]{32,}',
    rb'gh[pousr]_[a-z0-9]{30,}', rb'github_pat_[a-z0-9_]{36,}',
    rb'authorization\s*["\x27]?\s*[:=]\s*["\x27]?\s*bearer\s+[a-z0-9._~+/=-]{15,}',
    rb'-----BEGIN (?:OPENSSH |RSA |EC |DSA |ENCRYPTED )?PRIVATE KEY-----')]
SENSITIVE={"openrouter.key","hse-team.key",".env",".netrc","credentials.json","id_rsa","id_ed25519"}


def secrets():
    names=("OPENROUTER_API_KEY","HSE_API_KEY","LANGFUSE_SECRET_KEY","GITHUB_TOKEN","GH_TOKEN")
    values=[os.environ[k].encode() for k in names if os.environ.get(k)]
    for name in ("openrouter.key","hse-team.key"):
        path=Path("/etc/codehacker")/name
        if path.is_file(): values.append(path.read_bytes().strip())
    return [v for v in values if len(v)>=8]


def inputs(root):
    folder = root/"measurement"
    for path in sorted(folder.iterdir()):
        if path.name not in {"code","dataset"}:
            yield path,"measurement/"+path.name
    for name in ("offline","audit","independent-audit"):
        if (root/name).exists(): yield root/name,name


def descendants(path, name):
    if path.is_symlink() or path.name in SENSITIVE:
        raise ValueError("Unexpected sensitive filename or symbolic link; no ZIP published")
    if path.is_dir():
        for child in sorted(path.iterdir()):
            yield from descendants(child,name+"/"+child.name)
    elif path.is_file(): yield path,name
    else: raise ValueError("Unexpected non-regular file; no ZIP published")


def pack(root, output, floor):
    folder=root/"measurement"
    manifest=json.loads((folder/"manifest.json").read_bytes())
    if manifest.get("status") not in ("partial","finished") or not manifest.get("finished_at"):
        raise ValueError("Run has no terminal manifest")
    if output.exists() or any(output.is_relative_to(p) for p,_ in inputs(root)):
        raise ValueError("Select a new destination outside the directories being packed")
    output.parent.mkdir(parents=True,exist_ok=True)
    values=secrets()
    overlap=max(512,*(len(v) for v in values)) if values else 512
    count=raw=0
    def space():
        if shutil.disk_usage(output.parent).free<floor:
            raise ValueError("Insufficient free disk space; no ZIP published")
    space()
    with tempfile.TemporaryDirectory(prefix=".private-pack-",dir=output.parent) as tmp:
        staging=Path(tmp)/"logs.zip"
        sums=Path(tmp)/"files.sha256.jsonl"
        with zipfile.ZipFile(staging,"x",zipfile.ZIP_DEFLATED,compresslevel=5,allowZip64=True) as z, sums.open("w") as ledger:
            for top, prefix in inputs(root):
                for path, name in descendants(top,prefix):
                    before=path.stat()
                    digest=sha256()
                    size=0
                    tail=b""
                    if count%128==0: space()
                    with path.open("rb") as src,z.open(name,"w",force_zip64=True) as dst:
                        while block:=src.read(BLOCK):
                            scanned=tail+block
                            if any(x in scanned for x in values) or any(p.search(scanned) for p in PATTERNS):
                                raise ValueError("Credential signature detected; no ZIP published")
                            tail=scanned[-overlap:]
                            size+=len(block)
                            if size%(16*BLOCK)==0: space()
                            digest.update(block)
                            dst.write(block)
                    after=path.stat()
                    if (before.st_ino,before.st_mtime_ns,before.st_size)!=(after.st_ino,after.st_mtime_ns,size):
                        raise ValueError("A source file changed during packaging; no ZIP published")
                    count+=1; raw+=size
                    ledger.write(json.dumps({"name":name,"bytes":size,"sha256":digest.hexdigest()},ensure_ascii=False)+"\n")
            ledger.flush()
            z.write(sums,"integrity/files.sha256.jsonl")
        with zipfile.ZipFile(staging) as z:
            if z.testzip() is not None: raise ValueError("ZIP integrity test failed")
        digest=sha256()
        with staging.open("rb") as src:
            while block:=src.read(BLOCK): digest.update(block)
        receipt={"run_id":manifest["run_id"],"archive":output.name,"bytes":staging.stat().st_size,
                 "files":count,"raw_bytes":raw,"sha256":digest.hexdigest(),
                 "verified_at":datetime.now(timezone.utc).isoformat(),"zip_crc":"passed"}
        # Atomic publish with no overwrite if a second packager raced us.
        os.link(staging,output)
        with output.with_name(output.name+".sha256.json").open("x") as out:
            out.write(json.dumps(receipt,indent=2)+"\n")
    return receipt


if __name__=="__main__":
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--reserve-gib",type=int,default=2)
    a=p.parse_args()
    if a.reserve_gib<=0: p.error("Reserve must be positive")
    print(json.dumps(pack(a.root.resolve(),a.output.resolve(),a.reserve_gib*1024**3)))
