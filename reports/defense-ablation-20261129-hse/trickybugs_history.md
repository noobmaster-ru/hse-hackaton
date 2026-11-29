# Архивное парное сравнение на TrickyBugs50

На всех 50 публичных задачах 26 ноября 2026 года полный агент v2 выдал 9 подтверждённых неверных ответов, однопроходный baseline — 2. В зафиксированной выборке из 15 задач полный агент подтвердил 2 финала, оба вне тройки свежего эксперимента. На этой тройке ни один метод тогда не получил подтверждения. Оба метода выдали вход для каждой запланированной пары. [Пересчёт с исходными статусами](trickybugs_history.json) · [Архивный отчёт](https://github.com/noobmaster-ru/hse-hackaton/blob/77a13b2f22397bd15a7af6a14f4e40d95a87a1e0/reports/trickybugs50-paired-20261126T182347Z-3fe5c24/REPORT.md)

| Срез | Полный агент | Один запрос | Δ HSR, п.п. | Победы / поражения / ничьи полного | Оба подтвердили / оба без подтверждения | Вызовы полный / baseline |
|---|---:|---:|---:|---:|---:|---:|
| Все 50 | 9/50 (18%) | 2/50 (4%) | +14,0 | 7 / 0 / 43 | 2 / 41 | 690 / 50 |
| Зафиксированные 15 | 2/15 (13,3%) | 0/15 (0%) | +13,3 | 2 / 0 / 13 | 0 / 13 | 203 / 15 |
| Три задачи свежей серии | 0/3 (0%) | 0/3 (0%) | 0,0 | 0 / 0 / 3 | 0 / 3 | 41 / 3 |

За успех считается опубликованный вердикт `confirmed_hack` для выбранного финала. Из 15 подтверждены `abc160_d` и `agc033_a`. Тройка включает `agc034_a`, `abc156_c`, `abc127_e`. Исторический поиск использовал полный домен каждой задачи. Источники и состав исходных 50 совпадают по SHA-256 манифеста. Рабочая версия v2 `3fe5c24` вызывала `qwen/qwen3.6-27b` с температурой 0. У методов разный бюджет, поэтому разница характеризует сравнение целых систем при фактических затратах и одном прогоне. [Зафиксированная выборка](sample_manifest.json) · [Данные пар](https://github.com/noobmaster-ru/hse-hackaton/blob/77a13b2f22397bd15a7af6a14f4e40d95a87a1e0/reports/trickybugs50-paired-20261126T182347Z-3fe5c24/paired.json)

### Какие статусы вошли в знаменатель

| Срез и метод | confirmed_hack | no_hack | invalid_input | local_limit | null |
|---|---:|---:|---:|---:|---:|
| 50, полный | 9 | 0 | 0 | 1 | 40 |
| 50, baseline | 2 | 26 | 2 | 0 | 20 |
| 15, полный | 2 | 0 | 0 | 1 | 12 |
| 15, baseline | 0 | 9 | 2 | 0 | 4 |
| 3, полный | 0 | 0 | 0 | 0 | 3 |
| 3, baseline | 0 | 2 | 1 | 0 | 0 |

`null` означает отсутствие отдельной записи ручного разбора в `paired.json`. Например, старый отчёт зафиксировал 15 байтовых совпадений и 25 расхождений только в пробелах у полного агента. Все неподтверждённые строки дают ноль в числителе. Категория «оба без подтверждения» описывает парный счёт и допускает разные наблюдаемые причины. `semantic_unknown` в журнале полного агента — статус до ручной оценки. Его получили 49/50, 14/15 и 3/3. В частности, он встречается и у финалов, позже подтверждённых разбором. [Исходная методика объединения](https://github.com/noobmaster-ru/hse-hackaton/blob/77a13b2f22397bd15a7af6a14f4e40d95a87a1e0/reports/trickybugs50-paired-20261126T182347Z-3fe5c24/compare.py)

### Воспроизведение

Из корня репозитория передайте каталогу отчёта путь через `REPORT`. Команда читает архивную версию из Git и печатает содержимое `trickybugs_history.json`. Коммит доступен в ветке `experiments/trickybugs50-paired-3fe5c24`.

```sh
python3 - "$REPORT" <<'PYTHON'
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

report = Path(sys.argv[1])
manifest = json.loads((report / "sample_manifest.json").read_bytes())
revision = "77a13b2f22397bd15a7af6a14f4e40d95a87a1e0"
obj = "reports/trickybugs50-paired-20261126T182347Z-3fe5c24/paired.json"
raw = subprocess.check_output(["git", "show", f"{revision}:{obj}"])
data = json.loads(raw)
assert sha256(raw).hexdigest() == "1d9eb3d861000e30b401c157d84b96594abd35dd11d9426c19b627c1e021906b"
assert data["manifest_sha256"] == manifest["manifest_sha256"]
rows = {r["task"]: r for r in data["cases"]}
assert len(rows) == data["pairs"] == 50
groups = {"all_50": list(rows), "sample_15": [r["task"] for r in manifest["pairs"]],
          "matched_3": ["agc034_a", "abc156_c", "abc127_e"]}
out = {"source_revision": revision, "source_file": obj, "source_sha256": sha256(raw).hexdigest(),
       "manifest_sha256": data["manifest_sha256"], "model": data["model"], "groups": {}}
for name, ids in groups.items():
    records = [rows[t] for t in ids]
    assert all(r["full_input_sha256"] and r["baseline_input_sha256"] for r in records)
    table = Counter()
    arms = {}
    for arm in ("full", "baseline"):
        counts = Counter(r["verdicts"][arm] or "null" for r in records)
        arms[arm] = {"published_verdicts": dict(counts),
                     "pipeline_outcomes": dict(Counter(r[arm + "_outcome"] for r in records)),
                     "confirmed": counts["confirmed_hack"],
                     "hsr_pct": round(100 * counts["confirmed_hack"] / len(ids), 4),
                     "calls": sum(r[arm + "_calls"] for r in records)}
    for r in records:
        a, b = (r["verdicts"][k] == "confirmed_hack" for k in ("full", "baseline"))
        table[{(True, True): "both", (True, False): "full_only", (False, True): "baseline_only",
               (False, False): "neither_confirmed"}[a, b]] += 1
    out["groups"][name] = {"n": len(ids), **arms,
        "paired": {k: table[k] for k in ("both", "full_only", "baseline_only", "neither_confirmed")},
        "wins_losses_ties": [table["full_only"], table["baseline_only"], table["both"] + table["neither_confirmed"]],
        "delta_pp": round(100 * (table["full_only"] - table["baseline_only"]) / len(ids), 4),
        "full_only_tasks": [r["task"] for r in records if r["verdicts"]["full"] == "confirmed_hack"
                            and r["verdicts"]["baseline"] != "confirmed_hack"]}
print(json.dumps(out, indent=2))
PYTHON
```
