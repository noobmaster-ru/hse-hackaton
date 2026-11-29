"""Examine frozen mathematical oracles on constructed boundaries, without participants' programs."""
import argparse
import hashlib
import json
from math import comb
from pathlib import Path
import platform
import resource
import subprocess
import sys
import time


TASKS = ("agc021_e","agc034_a","abc156_c","abc127_e","agc027_b",
         "abc153_e","abc164_b","abc100_a","agc012_d","agc045_b")
MOD = 1_000_000_007
LABELS = {
    "agc021_e":("single_ball","balls_equal_chameleons_max","one_chameleon_many_balls"),
    "agc034_a":("small_track","long_passing","long_blocked"),
    "abc156_c":("one_person","max_constant","balanced_extremes"),
    "abc127_e":("two_squares","line_max","filled_rectangle_max"),
    "agc027_b":("one_nearby","max_price_coordinate","largest_even_pair_trips"),
    "abc153_e":("one_spell","expensive_unit_damage","many_spells_max_health"),
    "abc164_b":("first_strike","all_max","different_attack_speeds"),
    "abc100_a":("two_slices","full_alternating","large_single_owner"),
    "agc012_d":("one_ball","two_heavy_colors","all_labels_swappable_max"),
    "agc045_b":("one_hole","max_fixed","max_wildcards","mixed_wildcards"),
}
INVALID = {
    "agc021_e": b"500001 2\n", "agc034_a": b"4 1 2 3 4\n..#.",
    "abc156_c": b"2\n1 101", "abc127_e": b"1 200001 2", "agc027_b": b"2 1\n2 2",
    "abc153_e": b"10001 1\n1 1", "abc164_b": b"100 100 100 101", "abc100_a":b"9 8",
    "agc012_d": b"1 1 1\n2 1", "agc045_b": b"1?X",
}


def cases(task, i):
    """Expected values use only statements and the stated properties of each fixture."""
    if task == "agc021_e":
        # With one chameleon, swapping all reds and blues pairs opposite final colours.
        return [(b"1 1",1),(b"500000 500000",1),(b"1 500000",pow(2,499999,998244353))][i]
    if task == "agc034_a":
        if i==0: return b"4 1 2 3 4\n....","Yes"
        n=200000
        lane=bytearray(b"."*n)
        if i==2: lane[n//2:n//2+2]=b"##"
        return f"{n} 1 2 {n} {n-1}\n".encode()+lane, "Yes" if i==1 else "No"
    if task == "abc156_c":
        if i==0: return b"1\n100",0
        values=([100]*100) if i==1 else ([1,100]*50)
        return ("100\n"+" ".join(map(str,values))).encode(), 0 if i==1 else 50*(49**2+50**2)
    if task == "abc127_e":
        if i==0: return b"1 2 2",1
        h,w,k=(1,200000,2) if i==1 else (400,500,200000)
        # Each horizontal/vertical cut contributes one per separated pair, counted on both sides.
        dist=sum((r*w)*((h-r)*w) for r in range(1,h))+sum((c*h)*((w-c)*h) for c in range(1,w))
        return f"{h} {w} {k}".encode(), dist % MOD
    if task == "agc027_b":
        if i==0: return b"1 1\n1",7
        if i==1: return b"1 1000000000\n1000000000",2*10**9+5*10**9
        n=200000
        points=range(10**9-n+1,10**9+1)
        # With X=1, using pairs saves one unloading charge per pair without extra travel.
        return (f"{n} 1\n"+" ".join(map(str,points))).encode(),n+n//2+5*sum(points)
    if task == "abc153_e":
        if i==0: return b"1 1\n1 1",1
        if i==1: return b"10000 1\n1 10000",100000000
        # Price equals damage, 1 is present, no overshoot needed.
        return ("10000 1000\n"+"\n".join(f"{k} {k}" for k in range(1,1001))).encode(),10000
    if task == "abc164_b":
        return [(b"1 1 1 1","Yes"),(b"100 100 100 100","Yes"),(b"100 1 100 2","No")][i]
    if task == "abc100_a":
        return [(b"1 1","Yay!"),(b"8 8","Yay!"),(b"15 1",":(")][i]
    if task == "agc012_d":
        if i==0: return b"1 1 1\n1 1",1
        if i==1: return b"2 1000000000 1000000000\n1 1000000000\n2 1000000000",1
        # All swaps allowed; exactly half the positions carry each of two colors.
        n=200000
        return b"200000 1000000000 1000000000\n"+b"1 1\n2 1\n"*(n//2), comb(n,n//2)%MOD
    if task == "agc045_b":
        return [(b"?",1),(b"0"*1000000,1000000),(b"?"*1000000,1),(b"?1"*2048,1)][i]
    raise ValueError(task)


def run_one(task, index):
    from rerun_dataset import admissible, verdict
    label = "invalid" if index < 0 else LABELS[task][index]
    if index < 0:
        raw, expected = INVALID[task], None
    else:
        raw, expected = cases(task,index)
    wall, cpu = time.perf_counter(),time.process_time()
    allowed = admissible(task, raw)
    if expected is None:
        observed = (verdict(task,raw,b"0",b"1"),)
        desired = ("invalid_input",)
    else:
        good = str(expected).encode()
        wrong = ({"No":b"Yes","Yes":b"No","Yay!":b":(",":(":b"Yay!"}.get(str(expected))
                 or str(int(expected)+1).encode())
        observed = (verdict(task,raw,good,good), verdict(task,raw,good,wrong), verdict(task,raw,wrong,good))
        desired = ("semantic_match","accepted","reference_failure")
    rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return dict(task=task, fixture=label, stdin_bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest(),
        formula_expected=expected, admissible=allowed, observed=list(observed),
        passed=(allowed==(expected is not None) and observed==desired),
        judge_wall_s=round(time.perf_counter()-wall,6),judge_cpu_s=round(time.process_time()-cpu,6),
        peak_process_rss_bytes=int(rss if sys.platform=="darwin" else rss*1024))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ablation", required=True,type=Path)
    parser.add_argument("--output",type=Path)
    parser.add_argument("--one",nargs=2)
    args=parser.parse_args()
    code=args.ablation.resolve()
    sys.path.insert(0,str(code))
    if args.one:
        print(json.dumps(run_one(args.one[0],int(args.one[1]))))
        return
    if args.output is None:
        parser.error("--output is required")
    unit=subprocess.run([sys.executable,"-B","-m","unittest","-v","rerun_dataset_test","rerun_info_test"],
        cwd=code,capture_output=True,text=True,check=False)
    rows=[]
    for task in TASKS:
        for idx in [-1,*range(len(LABELS[task]))]:
            result=subprocess.run([sys.executable,"-B",str(Path(__file__).resolve()),"--ablation",str(code),
                                   "--one",task,str(idx)],capture_output=True,text=True,check=True)
            rows.append(json.loads(result.stdout))
    from rerun_dataset import verdict
    unsupported_control = verdict("outside_cohort",b"1",b"0",b"1")
    report=dict(outside_cohort_verdict=unsupported_control,python=platform.python_version(),system=platform.system(),machine=platform.machine(),release=platform.release(),
        dataset_code_sha256={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in
                             [code/"rerun_dataset.py",code/"rerun_dataset_extra.py",code/"dataset_eval.py"]},
        constructed_valid=sum(row["fixture"]!="invalid" for row in rows),constructed_invalid=len(TASKS),
        passed_fixtures=sum(r["passed"] for r in rows),
        stock_unittest_passed=unit.returncode==0,stock_unittest_tail=unit.stderr.strip().splitlines()[-3:],
        fixtures=rows)
    args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
    if unit.returncode or unsupported_control != "unsupported" or any(not row["passed"] for row in rows):
        raise SystemExit(1)


if __name__=="__main__":
    main()
