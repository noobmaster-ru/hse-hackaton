# Воспроизведение сравнения на TrickyBugs250

Исходный код обеих систем — `508a143786883257d3cb5d4df7dc98e806b3e5a6`, на базе `origin/main@ddfd0f1aa88a4923250e74b3e169c979733178f9`. Идентификаторы архива, образа, манифестов и число рабочих потоков сохранены в [snapshot.json](snapshot.json). [Проверка Docker](docker-tests-frozen.log) · [Происхождение источников](SPLIT.md)

На рабочем Linux-сервере используются существующие переменные провайдера и трассировки. Обе команды выполняются последовательно из одного checkout. У каждого режима свой каталог состояния. Переменная `SERIES` должна указывать на новый каталог.

```sh
DATASET=/root/hackathon_v2/datasets/trickybugs250
KB=/root/hackathon_v2/knowledge
IMAGE=sha256:d4c4f9f7d838cd45f35ffe8fa7e038bd3ee334c0ebe48ad8a6b5b57f1d50823a
SERIES=/root/hackathon_experiments/trickybugs250-new/output
python3 -m v2.baseline.collector "$DATASET/manifest.json" "$SERIES/baseline/observations.jsonl" \
  --image "$IMAGE" --workers 4
python3 -m experiments.full_eval --dataset "$DATASET" --expected-pairs 250 \
  --arm full-knowledge --knowledge-path "$KB" --split-mode exploratory \
  --image "$IMAGE" --workers 4 --output "$SERIES/full"
```

Baseline делает один запрос к той же модели на пару. Полный агент генерирует и проверяет валидаторы на публичных примерах, использует пять стратегий, раундовую обратную связь и финального судью. LLM-ревьюер валидаторов выключен. Модель Qwen3.6-27B, температура 0. Каждый процесс использует свой холодный кэш. Снимок знаний зафиксирован в исследовательском режиме. Если нужен прогон только на заранее исключённых 50 задачах, укажите их датасет, `--expected-pairs 50` и `--split-mode strict`. Строгий режим проверяет каждую цель отдельно.

Оригинальный каталог эксперимента — `/root/hackathon_experiments/trickybugs250-knowledge-20261127T064230Z`. В `output/{baseline,full}` лежат наблюдения, отчёты и трейсы. Служебные счётчики, журналы расходов и ресурсные пробы находятся в соседних каталогах `baseline` и `full`. Первичный скоринг использует только выбранный вход. Ревью требует привязки к ID запуска и SHA-256 байтов входа. Candidate HSR и Oracle@K этим протоколом не измеряются.

## Итоговая сверка

Из корня рабочего дерева, где сохранён каталог отчёта, задайте `REPORT` и `SERIES`. Для архивов используйте пути распакованных каталогов `run` обеих систем в аргументах `--full` и `--baseline`.

```sh
REPORT=reports/trickybugs250-knowledge-20261127T064230Z
python3 "$REPORT/compare.py" --full "$SERIES/full" --baseline "$SERIES/baseline" \
  --audit "$REPORT/split-audit.json" --full-review "$REPORT/full/adjudications.json" \
  --baseline-review "$REPORT/baseline/adjudications.json" --output /tmp/trickybugs250-paired.json
cmp /tmp/trickybugs250-paired.json "$REPORT/paired.json"
```
