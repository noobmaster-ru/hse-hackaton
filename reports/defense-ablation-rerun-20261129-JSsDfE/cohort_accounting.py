"""Publish denominators for the original 15 and ten eligible rerun pairs separately."""
import argparse
import csv
import hashlib
import json
from pathlib import Path


METRICS = ("final", "oracle", "generated_oracle")


def load(path):
    return json.loads(path.read_bytes())


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def group_stats(task_ids, by_task):
    scheduled = [by_task[t] for t in task_ids if t in by_task]
    n = len(task_ids)
    stats = dict(tasks=n, scheduled=len(scheduled), unscheduled=n-len(scheduled),
                 started=sum(r["status"] != "not_run" for r in scheduled),
                 finished=sum(r["status"] == "finished" for r in scheduled),
                 finished_audited=sum(int(r["finished_audited"]) for r in scheduled))
    for metric in METRICS:
        values = [int(r[metric]) for r in scheduled if r.get(metric) not in ("", None)]
        if any(v not in (0,1) for v in values):
            raise ValueError(f"Unexpected {metric} outcome")
        hits = sum(values)
        unknown = n-len(values)
        stats[metric] = dict(confirmed_hits=hits, known_negatives=len(values)-hits, unknown=unknown,
            observed_yield_pct=round(100*hits/n, 2) if n else None,
            possible_final_range_pct=[round(100*hits/n,2),round(100*(hits+unknown)/n,2)] if n else None,
            success_rate_among_known_pct=round(100*hits/len(values),2) if values else None)
    return stats


def manifest_index(obj):
    rows = {r["task"]:r for r in obj["pairs"]}
    if len(rows) != len(obj["pairs"]):
        raise ValueError("Duplicate task ID in manifest")
    return rows


def reconcile(results, raw_summary, original, eligible):
    old, new = manifest_index(original), manifest_index(eligible)
    overlap = [t for t in old if t in new]
    replacements = [t for t in new if t not in old]
    omitted = [t for t in old if t not in new]
    if (len(old),len(new),len(overlap),len(replacements),len(omitted)) != (15,10,4,6,11):
        raise ValueError("This protocol expects 15 original tasks and ten eligible tasks with four in common")
    for t in overlap:
        if old[t]["sha256"] != new[t]["sha256"]:
            raise ValueError(f"Overlapping pair {t} has different source bytes")
    arms = {}
    for r in results:
        if r["task"] not in new:
            raise ValueError("Rerun result outside eligible cohort")
        group = arms.setdefault(r["arm"],{})
        if r["task"] in group:
            raise ValueError("Duplicate task/arm result")
        group[r["task"]] = r
    if set(arms) != set(raw_summary["arms"]):
        raise ValueError("Summary and source table arms do not match")
    cohorts={"original_15":list(old), "overlap_4":overlap, "reserve_6":replacements,
             "omitted_original_11":omitted, "eligible_10":list(new)}
    accounting={}
    for arm, items in arms.items():
        counts={name:group_stats(tasks, items) for name,tasks in cohorts.items()}
        for metric in METRICS:
            hits=lambda g:counts[g][metric]["confirmed_hits"]
            if not (hits("eligible_10")==hits("overlap_4")+hits("reserve_6") and
                    hits("original_15")==hits("overlap_4") and hits("omitted_original_11")==0):
                raise ValueError(f"Inconsistent membership for {arm}, {metric}")
        accounting[arm] = counts
        summary = raw_summary["arms"][arm]
        for metric in METRICS:
            if summary[metric]["known_hits"] != counts["eligible_10"][metric]["confirmed_hits"]:
                raise ValueError(f"{arm} {metric}: frozen counts disagree with raw outcomes")
            summary[metric].pop("manifest_yield",None)
            summary[metric]["original_15"] = counts["original_15"][metric]
        summary.pop("original_manifest",None)
        summary["denominators"]={g:counts[g]["tasks"] for g in cohorts}
    raw_summary["cohort_accounting"] = ("planned_yield uses the scheduled eligible pairs for each arm. "
        "original_15 draws positive outcomes only from the four matching original pairs. "
        "Eleven original tasks were outside this rerun. Unknowns include unscheduled or unassessed pairs. "
        "See cohort_accounting.json for all five cohorts.")
    return dict(cohorts=cohorts, arms=accounting)


def historical_section(report, rows, old_manifest):
    previous_path=old_manifest.parent/"results.csv"
    if not previous_path.is_file():
        raise ValueError("Expected previous results.csv alongside its 15-task sample manifest")
    old=[r for r in csv.DictReader(previous_path.open()) if r["arm"]=="full" and r["status"]=="finished"]
    new={r["task"]:r for r in rows if r["arm"]=="full"}
    if len(old)!=3 or not all(r["task"] in new for r in old):
        raise ValueError("Three previously measured Full pairs are required")
    lines=["# Знаменатели и сопоставление двух серий","","В повторной серии 10 допустимых задач. "
           "Четыре входили в исходные 15, шесть выбраны из резерва по правилам до запуска. "
           "Остальные 11 исходных задач в этой серии не запускались. В показателе по исходным 15 "
           "учтены только новые находки на четырёх совпадающих парах. Для неизвестных исходов "
           "указан диапазон от уже подтверждённых находок до случая успеха на всех неизвестных парах. "
           "Это диапазон неполноты наблюдений. Статистические интервалы рассчитаны отдельно по завершённым "
           "и независимо оценённым задачам. [Машиночитаемая разбивка](cohort_accounting.json)",
           "","## Full на трёх задачах, измеренных ранее","",
           "| Задача | Прежде, финал / Oracle | Сейчас, финал / Oracle | Запросы прежде / сейчас | Текущая остановка |",
           "|---|---|---|---:|---|"]
    for r in old:
        t=r["task"]
        q=new[t]
        finals=[v if v not in ("",None) else "?" for v in (q["final"],q["oracle"])]
        lines.append(f"| {t} | {r['accepted']} / {r['oracle']} | {finals[0]} / {finals[1]} | "
                     f"{r['physical_calls']} / {q['physical']} | {q['stop'] or q['status']} |")
    lines+=["","У прежней серии были пределы 4 физических запроса, 12 входов и 1 800 выходных токенов за "
            "ответ. В новой серии изменены пределы и область входов, в том числе для ABC127 E, где прежде "
            "допускались только сетки площадью до 16. В каждом исследовании модель запущена один раз на задачу "
            "и режим. Эта таблица описывает два протокола и не изолирует эффект изменения бюджета.",
            "","Для воспроизведения выполните \u0060python3 cohort_accounting.py REPORT_DIR RERUN_SAMPLE_JSON "
            "PREVIOUS_SAMPLE_MANIFEST_JSON\u0060 после штатного анализа. Каталог прежнего манифеста должен "
            "содержать прежний results.csv. Встроенный тест запускается аргументом \u0060--self-test\u0060."]
    (report/"cohorts.md").write_text("\n".join(lines)+"\n")


def self_test():
    old={"pairs":[dict(task=f"o{i}",sha256={"statement":str(i)}) for i in range(15)]}
    new={"pairs":old["pairs"][:4]+[dict(task=f"r{i}",sha256={}) for i in range(6)]}
    rows=[dict(arm="full",task=r["task"],status="finished",finished_audited=1,
               **{m:int(r["task"] in {"o0","r0"}) for m in METRICS}) for r in new["pairs"]]
    summary={"arms":{"full":{m:{"known_hits":2,"manifest_yield":2/15} for m in METRICS}}}
    a=reconcile(rows,summary,old,new)["arms"]["full"]
    assert a["eligible_10"]["final"]["confirmed_hits"]==2
    assert a["original_15"]["final"]==dict(confirmed_hits=1,known_negatives=3,unknown=11,
        observed_yield_pct=6.67,possible_final_range_pct=[6.67,80.0],success_rate_among_known_pct=25.0)
    assert "manifest_yield" not in summary["arms"]["full"]["final"]


def main(report,new_path,old_path):
    results_path=report/"results.csv"
    with results_path.open() as f:
        rows=list(csv.DictReader(f))
    path=report/"summary.json"
    summary=load(path)
    out=reconcile(rows,summary,load(old_path),load(new_path))
    out["sources_sha256"]={"results_csv":digest(results_path),"original_manifest":digest(old_path),
                           "eligible_manifest":digest(new_path),"previous_results":digest(old_path.parent/"results.csv")}
    (report/"cohort_accounting.json").write_text(json.dumps(out,ensure_ascii=False,indent=2)+"\n")
    historical_section(report,rows,old_path)
    path.write_text(json.dumps(summary,ensure_ascii=False,indent=2)+"\n")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--self-test",action="store_true")
    p.add_argument("paths",nargs="*",type=Path)
    args=p.parse_args()
    if args.self_test:
        self_test()
        print("Cohort accounting invariant passed.")
    elif len(args.paths)==3:
        main(*args.paths)
    else:
        p.error("Provide REPORT_DIR RERUN_SAMPLE_JSON PREVIOUS_SAMPLE_MANIFEST_JSON or --self-test.")
