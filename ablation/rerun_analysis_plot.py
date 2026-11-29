"""Render completed/partial study yields under real per-task physical-request prefixes."""
import argparse
import csv
import json
from pathlib import Path

ARMS = {"full":"Full","direct_one":"Direct One","direct_multi":"Direct Multi",
        "basic_agent":"Basic","no_fewshot":"Без примеров","no_restart":"Без Restart","no_target":"Без Target"}


def plot(report):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    summary=json.loads((report/"summary.json").read_text())["arms"]
    rows=list(csv.DictReader((report/"figures/anytime.csv").open()))
    fig,axes=plt.subplots(1,2,figsize=(12,5),sharey=True)
    for arm,label in ARMS.items():
        if arm not in summary or not summary[arm]["started"]:
            continue
        points=[r for r in rows if r["arm"]==arm and r["axis"]=="physical"]
        stats=summary[arm]
        for ax,key in zip(axes,("final","oracle")):
            ax.plot([float(v["cutoff"]) for v in points],
                    [100*int(v[key])/stats["planned"] for v in points],
                    marker="o",markersize=3,linewidth=1.7,
                    label=f"{label} ({stats['finished_audited']}/{stats['planned']})")
    for ax,title in zip(axes,("Принятый финал","Пригодный вход в поиске")):
        ax.set_title(title)
        ax.set_xlabel("Физические запросы на задачу")
        ax.set_ylim(-2,102)
        ax.grid(axis="y",alpha=.2)
    axes[0].set_ylabel("Подтверждённые пары / запланированные, %")
    handles,labels=axes[1].get_legend_handles_labels()
    if handles:
        fig.legend(handles,labels,loc="lower center",ncol=min(4,len(handles)),frameon=False,
                   title="Полностью оценено / запланировано")
    fig.suptitle("TrickyBugs · подтверждённые находки по бюджету запроса")
    fig.tight_layout(rect=(0,0.19,1,1))
    fig.savefig(report/"figures/anytime.png",dpi=180)
    plt.close(fig)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report",type=Path)
    plot(parser.parse_args().report)
