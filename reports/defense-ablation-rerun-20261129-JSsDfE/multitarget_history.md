# Адресная фаза на архивном наборе с несколькими вариантами

Одинаковый seed дал условия **1, 6, 4** в этом порядке. Каждое имеет пять вариантов, всего запланировано 15 пар. Серия HSE запустила условия 1 и 4, а условие 6 осталось без наблюдений после исчерпания квоты. Серия Cooldown через OpenRouter запустила все три. Среди выбранных условий адресная фаза наблюдалась только у условия 1. [События, идентификаторы пар и SHA-256 источников](multitarget_history.json)

| Серия | Условие | Физические вызовы за весь поиск | К 1 | К 5 | К 10 | К 20 | К 40 |
|---|---:|---:|---:|---:|---:|---:|---:|
| HSE Target | 1 | 54 | 0/0 | 0/2 | 2/2 | 3/3 | 4/4 |
| HSE Target | 6 | 0 | — | — | — | — | — |
| HSE Target | 4 | 8 | 0/0 | 0/5 | 5/5¹ | 5/5¹ | 5/5¹ |
| OpenRouter Cooldown | 1 | 18 | 0/0 | 0/0 | 3/3 | 5/5¹ | 5/5¹ |
| OpenRouter Cooldown | 6 | 74 | 0/0 | 0/1 | 1/1 | 1/1 | 2/2 |
| OpenRouter Cooldown | 4 | 11 | 0/0 | 2/2 | 3/5 | 5/5¹ | 5/5¹ |

В ячейке два числа из пяти — подтверждённые финалы и Oracle. Финал учитывается после успешной локальной верификации с последующим совпадением с независимым аудитом. Oracle учитывает все уже исполненные входы, для которых архивный независимый оценщик принял кандидата. Для каждой физической попытки в префикс включены завершённые действия до начала следующей, включая вызовы резюме и повторы транспорта в бюджете.

¹ Все пять финалов уже были локально подтверждены к завершению данного условия и затем приняты при независимой оценке. Здесь показан фактически достигнутый результат раннего завершения. Прочерк означает незапущенное условие и неизвестный результат. Если взять только условия, где **обе серии действительно сделали указанное число обращений**, получаем следующие знаменатели.

| Физических вызовов на условие | Условия, пары | HSE Target, финал / Oracle | Cooldown, финал / Oracle |
|---:|---|---:|---:|
| 1 | 1 и 4, 10 пар | 0 / 0 | 0 / 0 |
| 5 | 1 и 4, 10 пар | 0 / 7 | 2 / 2 |
| 10 | 1, 5 пар | 2 / 2 | 3 / 3 |
| 20 | 0 пар | — | — |
| 40 | 0 пар | — | — |

На условии 1 после двух общих рестартов HSE перешёл в адресную фазу с вызова 38, первым поисковым обращением стал вызов 39. Из 54 физических вызовов 37 были общими и 17 адресными. Три адресных эпизода последовательно выбрали `variant-4`. Правило выбора отдаёт предпочтение открытой цели с наименьшим числом посещений и разрешает равенства исходным порядком. Реального переключения между разными вариантами в этом срезе не было. К 40-му обращению фаза израсходовала три вызова и не прибавила пятую пару. Первый впоследствии принятый вход для 1-4 зарегистрирован при вызове 44 (`case-0311`), а финальная верификация — при вызове 54 (`candidate-0125`). Cooldown завершил то же условие с пятью принятыми финалами за 18 вызовов. Сравниваются отдельные исторические запуски с разными маршрутами, бюджетами и версиями поисковых инструкций. Каузальный эффект Target и свежий контраст Full/no_target по этим архивам определить нельзя. [Архивное описание адресных эпизодов](../develop-clean-sol-target-computational-20261129-cf8e66bbfbb64d6e8584a88150b49399/focus.md)

### Воспроизведение

Первый аргумент — архив HSE Target, второй — архив Cooldown, полный либо сокращённый до тех же исходных журналов `full/<run_id>/tasks/*/events.jsonl`, метаданных запуска и двух независимых аудитов. В JSON фиксируется SHA-256 конкретного переданного архива. Для опубликованного JSON использован компактный `history-cooldown.zip`.

```sh
python3 - "$TARGET_ZIP" "$COOLDOWN_ZIP" <<'PYTHON'
import hashlib, json, random, re, sys, zipfile
from collections import defaultdict
from pathlib import Path

ids = random.Random(20261129).sample(sorted(map(str, range(1,11))), 3)
cuts = [1,5,10,20,40]
result = {"seed":20261129, "task_ids":ids, "variants_per_task":5, "cutoffs":cuts, "series":{}}
for label, path in zip(("target","cooldown"), map(Path, sys.argv[1:]), strict=True):
    with zipfile.ZipFile(path) as z:
        member, = (n for n in z.namelist() if re.fullmatch(r"full/[^/]+/result\.json",n))
        run = json.loads(z.read(member))
        eid = run["run_id"]
        corp, final = [json.loads(z.read(f"independent-{m}/result.json")) for m in ("corpus","final")]
        assert corp["run_id"] == final["run_id"] == eid
        info = dict(run_id=eid, route=run["route"], model=run["model"], image=final["image_id"],
                    evaluator=final["evaluator_commit"], archive=path.name,
                    sha256=hashlib.sha256(path.read_bytes()).hexdigest(),tasks={})
        for task in ids:
            pairs = sorted(run["inventory"][task]["submissions"])
            assert len(pairs)==5
            item = run["tasks"][task]
            fname = f"full/{eid}/tasks/{task}/events.jsonl"
            events = list(map(json.loads,z.open(fname))) if fname in z.NameToInfo else []
            cases = defaultdict(set)
            finals = {}
            for x in corp["tasks"].get(task,{}).values():
                if x["outcome"]=="accepted":
                    cases[x["case_id"], x["input_sha256"]].add(x["target"])
            for candidate,x in final["tasks"].get(task,{}).items():
                if x["outcome"]=="accepted":
                    finals[candidate, x["input_sha256"]] = x["target"]
            calls = focused = 0
            found, confirmed = set(), set()
            timeline = {}
            modes = {}
            for e in events:
                n, inp = e["name"], e.get("input",{})
                if n=="llm_request_started":
                    calls += 1
                    if inp.get("search_mode")=="target":
                        focused += 1
                        modes[calls] = [inp["request_kind"],inp["focused_target"],inp["episode_id"]]
                elif n=="case_completed":
                    found.update(cases[inp["id"],inp["sha256"]])
                elif n=="verification_completed" and e["output"].get("verified"):
                    k = (inp["candidate_id"],e["output"]["input_sha256"])
                    if k in finals: confirmed.add(finals[k])
                timeline[calls] = dict(accepted=sorted(confirmed),oracle=sorted(found),target_calls=focused)
            assert calls==item.get("agent",{}).get("llm_calls",0)
            assert confirmed==set(finals.values()) and found==set().union(*cases.values())
            rows = {}
            for cut in cuts:
                used = min(cut,calls)
                status = "exact" if used==cut else "ended_earlier" if used else "unstarted"
                rows[cut] = {"status":status,"observed_calls":used, **(timeline[used] if used else
                             {"accepted":None,"oracle":None,"target_calls":None})}
            diag = item.get("agent",{}).get("target_search",{})
            info["tasks"][task] = dict(pairs=pairs, calls=calls, stop=item.get("stop_reason",item["status"]),
                general_restarts=diag.get("general_restarts"), focus_history=diag.get("focus_history"),
                target_wire=modes, cuts=rows)
        result["series"][label] = info
result["shared_exact"] = {}
for cut in cuts:
    shared = [t for t in ids if all(s["tasks"][t]["cuts"][cut]["status"]=="exact" for s in result["series"].values())]
    scores = {}
    for label, s in result["series"].items():
        scores[label] = {k:(sum(len(s["tasks"][t]["cuts"][cut][k]) for t in shared) if shared else None)
                         for k in ("accepted","oracle")}
    result["shared_exact"][cut] = {"tasks":shared,"pairs":5*len(shared),**scores}
print(json.dumps(result,indent=2))
PYTHON
```
