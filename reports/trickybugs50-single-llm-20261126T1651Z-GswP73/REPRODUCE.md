# Как повторить эксперимент

## Исходные данные и среда

Оба запуска используют серверный манифест `/root/hackathon_v2/datasets/trickybugs50/manifest.json`. Порядок строк задаёт манифест. Сравнивайте хеши условия, присланного решения и эталона по каждой строке. Снимок исходников, команды запуска, JSONL и приватные трейсы хранятся на рабочем сервере.

```sh
root=/root/hackathon_experiments
base=$root/trickybugs50-single-llm-20261126T1651Z-GswP73
full=$root/trickybugs50-full-no-review-20261126T164510Z
cd "$base/source"
image=sha256:30340af464e543f75375107ff3f4813b779880f2fac8e73ac8d098cd72dca7fa
```

## Повторить генерацию и оценку

Следующая команда создаёт новую серию из 50 оплачиваемых запросов. Температура равна нулю. Провайдер может вернуть другие ответы при повторе.

```sh
next=$root/single-llm-$(date -u +%Y%m%dT%H%M%SZ)
sh run_baseline.sh --collect /root/hackathon_v2/datasets/trickybugs50/manifest.json \
  "$next/run/observations.jsonl" --config profile.json --image "$image" \
  --state "$next/run/state" --workers 4
```

Для одной пары выполните `sh run_baseline.sh statement.txt submission.cpp --config profile.json --state NEW_STATE`. Эта команда сохраняет кандидат и трейс. Офлайн-запуск двух программ выполняет batch-коллектор. Лаунчер читает защищённые credentials тем же способом, что и основной агент.

## Пересчитать метрики по записанным данным

Путь `report` ниже должен указывать на каталог этого отчёта в рабочей копии. Для базовой сводки достаточно исходного JSONL, `batch.json` и `cases/`. Сверка фактических промптов также читает приватные трейсы двух запусков.

```sh
report=/path/to/checkout/reports/trickybugs50-single-llm-20261126T1651Z-GswP73
review=$(mktemp -d)
cp -a "$base/run/." "$review/"
python3 -m v2.baseline.metrics "$review" --adjudications "$report/adjudications.json"
cmp "$review/summary.json" "$report/summary.json"
PYTHONPATH=. python3 "$report/audit.py" --base "$base/run" --full "$full/run" \
  --output /tmp/trickybugs50-paired-audit.json
```

Оценки привязаны к идентификатору запуска пары и SHA-256 точных байтов входа. Для новой генерации требуется своя проверка. Все относительные пути артефактов в отчётах Sandbox отсчитываются от каталога соответствующей программы.
