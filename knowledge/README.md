# База знаний о контрпримерах

Версия 1 хранит исторические ошибки в олимпиадных решениях, обобщённые механизмы и способы конструирования математических тестов. Снимок предназначен для офлайн-исследований. Возможность использовать внешнюю базу в конкурсном решении требует подтверждения организаторов. [Отчёт сборки](reports/BUILD_REPORT.md)

| Файл | Что в нём искать |
| --- | --- |
| [patterns.jsonl](patterns.jsonl) | Механизмы ошибок, признаки в коде, условия применимости, исключения, связанные случаи и рецепты |
| [cases.jsonl](cases.jsonl) | Каноническая задача, проблемная программа, доступный фикс или референс, свидетельства и статус причины |
| [recipes.jsonl](recipes.jsonl) | Способ построить семейство допустимых входов, параметры, варианты и способ проверки результата |
| [manifest.json](manifest.json) | Версия, число записей, размер и SHA-256 файлов данных |
| [sources.json](sources.json) | Авторы, редакции, лицензии, каталоги источников и синтаксис указателей |
| [schemas](schemas/) и [taxonomy.json](taxonomy.json) | JSON Schema 2020-12, словарь тегов и алиасы |
| [excluded_problems.json](excluded_problems.json) | Запрещённые идентификаторы, отпечатки и карантин известных совпадений |
| [reports](reports/) | Покрытие, независимая сверка с источниками, решения куратора и ограничения |

Каждая строка JSONL содержит один объект UTF-8. Отсутствующие скалярные значения представлены `null`, отсутствующие связи — пустыми массивами. Поля `case_ids`, `pattern_ids` и `recipe_ids` задают связи многие-ко-многим. Подтверждённый исторический случай может иметь неизвестную причину и пустой список механизмов. Все указатели на исходные материалы начинаются относительно каталога соответствующего релиза из `sources.json`. Тексты посылок и условий остаются в ранее скачанных корпусах. Короткие числовые входы Codehacks сохраняют представление из опубликованного протокола.

## Чтение без сети

Команды в этой инструкции выполняются из корня проекта. Для чтения, слияния и проверки готовых данных достаточно стандартной библиотеки Python 3.11+. Пример выбирает механизм, подкреплённый локальным воспроизведением, и проходит обе связи.

```python
import json
from pathlib import Path

base = Path("knowledge")
def read_layer(filename):
    with (base / filename).open(encoding="utf-8") as stream:
        return {row["id"]: row for row in map(json.loads, stream)}

patterns = read_layer("patterns.jsonl")
cases = read_layer("cases.jsonl")
recipes = read_layer("recipes.jsonl")
pattern = next(p for p in patterns.values() if p["support"]["verified_case_count"])
case = next(cases[i] for i in pattern["case_ids"] if cases[i]["evidence_status"] == "locally_reproduced")
recipe = next(recipes[i] for i in case["recipe_ids"] if pattern["id"] in recipes[i]["pattern_ids"])
print(pattern["name"], case["id"], recipe["construction_steps"])
```

## Как читать доказательства

- `source_confirmed` означает, что авторы TrickyBugs связали программу с дополнительным тестом или что в опубликованном протоколе Codehacks есть решение судьи и связь с целевой посылкой. У большинства таких записей допустимость входа отдельно не проверялась. Когда TrickyBugs не указывает вид сбоя, поле `failure_mode` равно `unspecified`.
- `locally_reproduced` означает фактический запуск в песочнице. Строгий счётчик `verified_case_count` требует допустимого входа, независимого расчёта однозначного ожидаемого ответа, отличающегося наблюдаемого токена и сохранённой конфигурации исполнения.
- `verdict_only` означает исторический WA без связанного теста. Референс Open-R1 с `same_problem_accepted` имеет вердикт OK на той же задаче. Его связь с оригинальным автором или исправлением неизвестна.
- `bug.root_cause_status` оценивает отдельно объяснение причины. В этом выпуске используются `supported`, `hypothesis` и `unknown`. Политика поддержки и словарь полей зафиксированы в [источниках](sources.json) и [схемах](schemas/).

## Проверка и повторное слияние

```sh
python3 -B knowledge/tools/validate.py
python3 -B -m unittest discover -s knowledge/tools -p 'test_*.py'
python3 -B -m unittest discover -s knowledge/tools -p '*_tests.py'
python3 -B knowledge/tools/qa_sample.py --output knowledge/reports/independent-sample.json
```

Параметр `--additional-denylist PATH` у `validate.py` и `qa_sample.py` принимает JSON-массив канонических ID, например `["codeforces:123/A"]`. Проверка завершается ошибкой при совпадении. Для нового оценочного набора список нужно применить также **до новой семантической разметки**, а затронутые обобщения снять с публикации до повторного рассмотрения.

Проверенные результаты шардов хранятся в [experiments/knowledge/checkpoints](../experiments/knowledge/checkpoints/). Каждый архив содержит исходные предложения кураторов, журнал исключений, статистику и контрольные суммы. Для повторного слияния распакуйте их в новый каталог. Команда сборки обновляет файлы данных в `knowledge/`.

```sh
work=$(mktemp -d)
python3 -B knowledge/tools/checkpoints.py restore "$work"
python3 -B knowledge/tools/build.py --work "$work"
python3 -B knowledge/tools/validate.py
```

## Повторный импорт из оригиналов

На рабочем сервере оригиналы находятся под `/srv/hackathon_v2-datasets/`. Импорт TrickyBugs и Codehacks использует стандартную библиотеку. Чтение Parquet использует PyArrow 23.0.1 в отдельном каталоге сборки. Для четырёх повторных запусков TrickyBugs нужен Docker и образ проекта, описанный в журнале исполнения контрольной точки. Сверка и разметка не расходуют токены платного API.

```sh
src=/srv/hackathon_v2-datasets
work=$(mktemp -d)
export PYTHONPATH=/srv/kb-build-v1/lib
python3 -B knowledge/tools/split.py --output "$work/split.json"
python3 -B knowledge/tools/codehacks.py "$src/Codehacks" "$work/split.json" "$work/codehacks"
python3 -B knowledge/tools/tricky_import.py "$src/TrickyBugs" "$work/split.json" "$work/tricky"
python3 -B knowledge/tools/tricky_replay.py "$src/TrickyBugs" "$work/tricky" "$PWD"
python3 -B knowledge/tools/tricky_import.py "$src/TrickyBugs" "$work/split.json" "$work/tricky"
r1="$src/Open-R1-Codeforces-Submissions"
python3 -B knowledge/tools/openr1.py census --data "$r1" --work "$work/openr1"
for shard in 0 1; do
  python3 -B knowledge/tools/openr1.py compare --data "$r1" --work "$work/openr1" --deny "$work/split.json" --extra "$work/codehacks/blocked_cf.json" --shard "$shard"
done
python3 -B knowledge/tools/openr1_counts.py --data "$r1" --work "$work/openr1" --deny "$work/split.json" --extra "$work/codehacks/blocked_cf.json"
python3 -B knowledge/tools/openr1_export.py "$work/openr1" "$work/split.json"
python3 -B knowledge/tools/build.py --work "$work"
python3 -B knowledge/tools/validate.py
python3 -B knowledge/tools/qa_sources.py knowledge "$src" --all "$work/full-source-check.json"
```

Сохранённую инвентаризацию Open-R1 можно продолжить по завершённым файлам Parquet. Два семантических шарда распределяют задачи через `CRC32(problem_id) % 2`. При прерывании перезапускается только нужный шард. Импорт компактных корпусов повторяется из оригинала. Новые исполнения Docker могут получить другие идентификаторы контейнеров и длительности. Контрольные точки фиксируют наблюдения именно этого выпуска.
