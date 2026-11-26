# Воспроизведение парного сравнения TrickyBugs50

Обе серии используют `fix/validator-builder-stability` на коммите `3fe5c240c3d2f76124158194ad5a948a093c5f4f`. Полный агент использует генерацию и проверку валидаторов без LLM-ревью, четыре стратегии генерации и выбор судьи. Baseline использует один вызов Logic Generator на пару. Проверка кандидата обеими программами выполняется после его фиксации. [Исходный коммит и изменения контракта](https://github.com/noobmaster-ru/hse-hackaton/commit/3fe5c240c3d2f76124158194ad5a948a093c5f4f)

## Новая серия

Команды выполняются на сервере из указанного дерева исходников. Новый запуск расходует квоту модели. Полный режим и baseline используют общий образ для этой ревизии и разные свежие каталоги состояния. Четыре воркера в каждом режиме обрабатывают независимые задачи.

```sh
set -eu
umask 077
old=/root/hackathon_experiments/trickybugs50-paired-20261126T182347Z-3fe5c24
cd "$old/source"
dataset=/root/hackathon_v2/datasets/trickybugs50
next=/root/hackathon_experiments/trickybugs50-paired-$(date -u +%Y%m%dT%H%M%SZ)
image=sha256:de9ad3a7052b5b2e9a04363cfe004dc2f9e10e2a95235918649746d23ecd2d7b
export OPENROUTER_API_KEY
OPENROUTER_API_KEY=$(cat /etc/codehacker/openrouter.key)
. ./deploy/load-tracing-env.sh
python3 -m experiments.full_eval --dataset "$dataset" --output "$next/full/run" \
  --image "$image" --workers 4
sh run_baseline.sh --collect "$dataset/manifest.json" "$next/baseline/run/observations.jsonl" \
  --config profile.json --state "$next/baseline/run/state" --image "$image" --workers 4
```

Пин образа выше относится к сборке на рабочем сервере. Для повторной сборки в другой среде выполните `docker build -t trickybugs50:3fe5c24 sandbox` из исходного коммита и подставьте `docker image inspect -f '{{.Id}}' trickybugs50:3fe5c24` как значение `image` для обеих команд.

## Сверка завершённой серии

Артефакты полного агента находятся в `$old/full/run`, baseline — в `$old/baseline/run`. Итоговый JSONL в каждом режиме сохраняет порядок манифеста. Начиная с этой ревизии поля — `statement`, `candidate_input`, `hypothesis`, `reference_output`, `submission_output`. Исходные запросы и ответы модели находятся в приватных файлах `state/runs/<id>/events.jsonl`. Метрики и решения по задачам можно пересчитать по файлам без новых запросов модели.

```sh
report=/path/to/checkout/reports/trickybugs50-paired-20261126T182347Z-3fe5c24
python3 "$report/compare.py" --full "$old/full/run" --baseline "$old/baseline/run" \
  --full-reviews "$report/full/adjudications.json" \
  --baseline-reviews "$report/baseline/adjudications.json" --output /tmp/trickybugs50-paired.json
cmp /tmp/trickybugs50-paired.json "$report/paired.json"
```

Скрипт сравнения проверяет SHA-256 итоговых JSONL, все 150 исходников по совпадению хешей в отчётах, порядок и идентификаторы пар, параметры модели и первые отправленные промпты. Каждое решение о подтверждённом контрпримере связано с идентификатором запуска и хешем входа. Для нового платного прогона нужна новая проверка именно полученных входов.
