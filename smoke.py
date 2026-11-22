"""Offline end-to-end readiness checks, using only authored examples."""
import json
import tempfile
from pathlib import Path

from data_pilot.loader import load_custom
from generation import Engine, Ledger, Probe, Scripted
from judge import CompileError, Judge, compile_cpp, output, run

def solution(expr):
    return '#include <iostream>\nint main(){int n;std::cin>>n;std::cout<<('+expr+')<<"\\n";}'

VALIDATOR = '''#include "testlib.h"
int main(int argc,char**argv){registerValidation(argc,argv);inf.readInt(-9,9);inf.readEoln();inf.readEof();}'''
SPECIAL = '''#include "testlib.h"
int main(int argc,char**argv){registerTestlibCmd(argc,argv);int n=inf.readInt();
int v=ouf.readInt(-9,9);if(!ouf.seekEof() || v*v!=n*n)quitf(_wa,"wrong magnitude");quitf(_ok,"ok");}'''

def smoke(directory):
    root=Path(directory)
    records=[]
    for name,statement,ref,bug,chk,ordinary in (
        ("increment","Return n+1, -9 <= n <= 9.","n+1","n<0?n:n+1",None,True),
        ("either-sign","Return any integer with the same square as n, -9 <= n <= 9.","n","n<0?0:-n",SPECIAL,False),
        ("square","Return n squared, -9 <= n <= 9.","n*n","n<0?-n*n:n*n",None,True),
    ):
        source=solution(bug)
        task={"id":name,"description":statement,"reference":solution(ref),"incorrect":[{"code":source}],
              "tests":[{"input":"2\n","output":str({"increment":3,"either-sign":2,"square":4}[name])+"\n"}],
              "validator":VALIDATOR,"checker":chk}
        path=root/(name+".json"); path.write_text(json.dumps(task))
        task=load_custom(path)
        judge=Judge(task)
        repairs=[{"source":VALIDATOR},{"source":SPECIAL}] if not ordinary else []
        engine=Engine(Ledger(root/(name+".sqlite")),Scripted([*repairs,
            {"analysis":"Check nonnegative baseline","boundary":["2\n"],"targeted":[]},
            {"analysis":"Check the negative branch","boundary":["-1\n"],"targeted":[],
             "generator_cpp":'#include <cstdio>\nint main(){puts("-2");}'}]))
        probes=lambda arg,ok,tag:Probe((arg,),ok,tag,"independent bound -9..9")
        eng_args={"problem_id":name,"context_id":"offline-v1","statement":statement}
        def build_validator(src):
            judge.validator=judge.compile(src)
            return judge.valid
        calibrated=engine.calibrate(kind="validator",source=VALIDATOR if ordinary else VALIDATOR.replace("-9,9","-9,11"),build=build_validator,
            training=[probes("3\n",True,"train-ok"),probes("11\n",False,"train-bad")],
            holdout=[probes("-9\n",True,"hold-ok"),probes("-10\n",False,"hold-bad")],**eng_args)
        if not ordinary:
            def build_checker(src):
                judge.checker=judge.compile(src)
                return lambda i,o:judge.accepts(i,o.encode(),i.encode())
            def ck(i,o,b,label):return Probe((i,o),b,label,"direct integer square")
            repaired=engine.calibrate(kind="checker",source=chk.replace("v*v!=n*n","v!=n"),build=build_checker,
                training=[ck("3\n","-3\n",True,"train-alt"),ck("1\n","2\n",False,"train-wa")],
                holdout=[ck("-7\n","7\n",True,"hold-alt"),ck("4\n","-3\n",False,"hold-wa")],**eng_args)
            assert repaired.refinements==calibrated.refinements==1
        program=judge.compile(source)
        baseline=task["tests"][0]
        assert judge.check(program,baseline["input"],baseline["output"])["verdict"]=="AC"
        attempts=engine.run(solution_id=task["incorrect"][0]["id"],source=source,
            evaluate=lambda text:judge.check(program,text),
            run_generator=lambda src:output(run(judge.compile(src),"")),**eng_args)
        hit=next(a for a in attempts if a["confirmed"])
        assert hit["verdict"]=="WA" and len(hit["runs"])==2 and engine.transport.calls==2+len(repairs)
        records.append({"problem":name,"checker":"tokens" if ordinary else "special","baseline":"AC",
                        "input":hit["input"],"checks":hit["runs"],"mock_calls":engine.transport.calls,
                        "independently_checked_repairs":len(repairs)})
        print(name,"OK",flush=True)
    slow=compile_cpp("#include <unistd.h>\nint main(){sleep(20);}")
    flood=compile_cpp('#include <cstdio>\nint main(){while(puts("01234567890123456789")>=0){}}')
    tle=run(slow,"",timeout_ms=500)["status"]
    ole=run(flood,"",output_limit=8192)["status"]
    try:
        compile_cpp("int main( {")
        raise AssertionError("invalid C++ compiled")
    except CompileError:
        pass
    assert (tle,ole)==("TLE","OLE"), (tle,ole)
    # Exercise the pilot controller on a single private fixture and resume its checkpoints.
    from pilot import benchmark
    task=load_custom(root/"increment.json")
    task["tests"].append({"input":"3\n","output":"4\n"})
    task["correct"]=[{"id":"alternate","code":solution("1+n")}]
    scripted=Scripted([{"analysis":"Check the negative branch","boundary":["-1\n","-1\n"],"targeted":[]}])
    flow=Engine(Ledger(root/"controller.sqlite"),scripted)
    for _ in range(2):
        benchmark([task],flow,root,{"fixture":True})
    report=json.loads((root/"report.json").read_text())
    assert scripted.calls==1 and report["metrics"]["HSR"]["rate"]==1 and report["metrics"]["valid_inputs"]["numerator"]==2
    assert report["metrics"]["before"]["TNR"]["rate"]==0 and report["metrics"]["after"]["TNR"]["rate"]==1
    return {"tasks":records,"timeout":tle,"output_limit":ole,"invalid_compile":"CE",
            "controller_fixture":{"resumed":True,"mock_calls":scripted.calls,"metrics":report["metrics"]}}

if __name__=="__main__":
    with tempfile.TemporaryDirectory(prefix="offline-",dir="/var/lib/codehacker") as d:
        result=smoke(d)
    dest=Path("/var/lib/codehacker/smoke.json")
    dest.write_text(json.dumps(result,indent=2)+"\n")
    print(dest)
