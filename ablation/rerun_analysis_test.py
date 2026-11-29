from pathlib import Path
import json
import tempfile
import unittest

from rerun_analysis import aggregate, analyze, paired_stats, wilson


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


class RerunAnalysisTest(unittest.TestCase):
    def test_exact_task_intervals_remain_nonzero_even_for_all_ties(self):
        result=paired_stats([0]*10)
        self.assertEqual((result["wins"],result["losses"],result["ties"]),(0,0,10))
        self.assertLess(result["ci95_pp"][0],0)
        self.assertGreater(result["ci95_pp"][1],0)
        self.assertIsNone(result["sign_test_p"])
        self.assertIsNone(wilson(0,0))
        self.assertLess(wilson(2,3)[0],2/3)

    def test_no_future_success_or_duplicate_billing(self):
        with tempfile.TemporaryDirectory() as d:
            base=Path(d)
            rows=[dict(task=t,arm=a) for t in ("one","two") for a in ("direct_one","direct_multi")]
            plan=dict(rows=rows,schedule=[[["one","direct_multi",4]]])
            folder=base/"one/direct_multi"
            for i,outcome in enumerate(("semantic_match","accepted"),1):
                wire=folder/"wire"/f"{i:03}"
                put(wire/"request.json",{})
                put(wire/"meta.json",dict(start=i,end=i+0.25,http=200,usage={"total_tokens":5}))
                put(wire/"response.json",dict(choices=[dict(finish_reason="stop",message={})]))
            put(folder/"run.json",dict(chosen="1",status="finished",started_at=0.5,finished_at=2.75,
                                       stop="direct_tranche"))
            put(folder/"audit.json",dict(status="complete",outcomes={"1":"semantic_match","2":"accepted"},
                                         expanded={"1":{"sha256":"a"},"2":{"sha256":"b"}}))
            r=analyze(base,plan,base/"report",15)
            self.assertEqual((r[0]["status"],r[0]["oracle"]),("finished",0))
            self.assertEqual((r[1]["status"],r[1]["oracle"],r[1]["first_oracle_call"]),("partial",1,2))
            self.assertIsNone(r[1]["final"])
            self.assertEqual(r[2]["status"],"not_run")
            totals=aggregate(r,15)
            self.assertEqual(totals["physical_resource_totals"]["physical"],2)
            self.assertEqual(totals["arms"]["direct_multi"]["oracle"]["planned_yield"],0.5)
            self.assertEqual(totals["arms"]["direct_multi"]["oracle"]["unknown"],1)

    def test_successful_multi_is_charged_at_local_comparison(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            folder=root/"one/direct_multi"
            wire=folder/"wire/001"
            put(wire/"request.json",{})
            put(wire/"meta.json",dict(start=10,end=11,http=200,usage={"total_tokens":10}))
            put(wire/"response.json",dict(choices=[dict(finish_reason="stop",message={})]))
            put(folder/"proposals/001.json",dict(stdin="a",local_executions=2,local_completed_at=15))
            put(folder/"run.json",dict(status="finished",stop="local_disagreement",started_at=9,finished_at=16,
                physical=1,local_pick="1",chosen="1",tranches=[dict(start=9,end=16)]))
            put(folder/"audit.json",dict(status="complete",outcomes={"1":"accepted"},expanded={"1":{"sha256":"abc"}}))
            from rerun_analysis import read_row
            r,t=read_row(root,"one","direct_multi",50)
            self.assertEqual((r["oracle"],r["final"],r["local"],r["search_program_runs"]),(1,1,1,2))
            early=[p for p in t if p["seconds"]<=2]
            self.assertEqual(early[-1]["final"],0)
            self.assertEqual(next(p["seconds"] for p in t if p["final"]),6)
            one,_=read_row(root,"one","direct_one",50)
            self.assertEqual((one["final"],one["search_program_runs"]),(1,0))
