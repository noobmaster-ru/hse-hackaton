"""Pack verified source-shard products and restore them to a fresh work directory."""
import argparse
import hashlib
import shutil
import zipfile
from pathlib import Path, PurePosixPath

from build import ROOT, SOURCES, digest, load, save


def write_bundle(work, target):
    target.mkdir(parents=True,exist_ok=True)
    manifest={}
    for source in SOURCES:
        source_dir=work/source
        done=load(source_dir/"DONE.json")["sha256"]
        for name,expected in done.items():
            if digest(source_dir/name)!=expected:
                raise ValueError(f"Corrupt shard {source}/{name}")
        members=[p for p in sorted(source_dir.rglob("*")) if p.is_file() and p.suffix in (".json",".jsonl")]
        path=target/(source+".zip")
        with zipfile.ZipFile(path,"w",compression=zipfile.ZIP_DEFLATED,compresslevel=8) as archive:
            for member in members:
                name=member.relative_to(work).as_posix()
                info=zipfile.ZipInfo(name,(1980,1,1,0,0,0))
                info.compress_type=zipfile.ZIP_DEFLATED
                info.create_system=3
                info.external_attr=0o100644<<16
                archive.writestr(info,member.read_bytes(),compress_type=zipfile.ZIP_DEFLATED,compresslevel=8)
        manifest[source]={"sha256":digest(path),"files":len(members),"uncompressed_bytes":sum(p.stat().st_size for p in members)}
    save(target/"index.json",manifest)


def restore(bundle, work):
    if work.exists() and any(work.iterdir()):
        raise FileExistsError("Restore to an empty directory")
    work.mkdir(parents=True,exist_ok=True)
    manifest=load(bundle/"index.json")
    for source in SOURCES:
        path=bundle/(source+".zip")
        if digest(path)!=manifest[source]["sha256"]:
            raise ValueError("Checkpoint checksum mismatch: "+source)
        with zipfile.ZipFile(path) as archive:
            items=archive.infolist()
            if len(items)!=manifest[source]["files"] or sum(i.file_size for i in items)!=manifest[source]["uncompressed_bytes"]:
                raise ValueError("Checkpoint inventory mismatch")
            if sum(i.file_size for i in items)>256*1024**2:
                raise ValueError("Unexpected checkpoint size")
            for item in items:
                rel=PurePosixPath(item.filename)
                if not rel.parts or rel.parts[0]!=source or ".." in rel.parts or "\\" in item.filename or rel.suffix not in (".json",".jsonl"):
                    raise ValueError("Unexpected checkpoint member")
                output=work.joinpath(*rel.parts)
                output.parent.mkdir(parents=True,exist_ok=True)
                if not output.resolve().is_relative_to(work.resolve()):
                    raise ValueError("Checkpoint path escapes work directory")
                with archive.open(item) as src,output.open("xb") as dst:
                    shutil.copyfileobj(src,dst)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=("pack","restore"))
    parser.add_argument("work",type=Path)
    parser.add_argument("--bundle",type=Path,default=ROOT.parent/"experiments/knowledge/checkpoints")
    args=parser.parse_args()
    if args.action=="pack":
        write_bundle(args.work,args.bundle)
    else:
        restore(args.bundle,args.work)

