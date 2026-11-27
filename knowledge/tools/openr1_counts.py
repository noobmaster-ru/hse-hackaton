"""Inventory submission IDs and measure exclusions across all three overlapping views."""
import argparse
from collections import Counter
from pathlib import Path
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from openr1 import dump, excluded, files


def measure(args):
    _, denied=excluded(args)
    summary={}
    for config in ("data","selected_accepted","selected_incorrect"):
        group=Counter()
        bitmap=bytearray()
        problems=set()
        used=set()
        for path in (p for p in files(args.data) if p.parent.name==config):
            for batch in pq.ParquetFile(path).iter_batches(columns=["problem_id","submission_id"],batch_size=32768):
                counts=pc.value_counts(batch["problem_id"]).to_pylist()
                for item in counts:
                    pid=item["values"]
                    problems.add(pid)
                    if pid in denied:
                        group["excluded_rows"]+=item["counts"]
                        used.add(pid)
                group["rows"]+=batch.num_rows
                for sid in batch["submission_id"].to_pylist():
                    if sid is None or not sid.isdecimal():
                        group["missing_or_nonnumeric_ids"]+=1
                        continue
                    byte,bit=divmod(int(sid),8)
                    if byte>=len(bitmap):
                        bitmap.extend(bytes(byte-len(bitmap)+1))
                    bitmap[byte]|=1<<bit
        group["unique_numeric_submission_ids"]=sum(x.bit_count() for x in bitmap)
        group["unique_problem_ids"]=len(problems)
        group["excluded_problem_ids"]=sorted(used)
        summary[config]=group
    dump(args.work/"profile.json",summary)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("data","work","deny","extra"):
        parser.add_argument("--"+name,type=Path,required=True)
    measure(parser.parse_args())

