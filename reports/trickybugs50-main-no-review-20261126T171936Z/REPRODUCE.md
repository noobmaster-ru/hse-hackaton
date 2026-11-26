# Воспроизведение полного прогона на ветке от main

26 ноября 2026 года в отдельной рабочей копии выполнили `git pull --ff-only origin main`. Git обновил эту копию с `45aa2ab` до `7ac138bbe977f386ec42781a0855556bdb24ff8b`. От полученного коммита создали ветку `experiments/main-no-review-20261126T171936Z`. При запуске в серверном снимке сверили содержимое и executable bit всех 69 файлов базового дерева. Единственный дополнительный исполняемый модуль эксперимента — `experiments/full_eval.py`, SHA-256 `75e68fbfce26f05abc6291d8e9bdd55a0618c849e06f4201f11d90d739b48467`. [Базовая версия main](https://github.com/noobmaster-ru/hse-hackaton/tree/7ac138bbe977f386ec42781a0855556bdb24ff8b)

Раннер и тесты добавлены коммитом `0f4b4db` этой ветки. Проверка `git diff --exit-code 7ac138b 0f4b4db -- v2/ sandbox/ profile.json run.sh` подтверждает совпадение штатного кода и профиля. Строгая проверка OpenSpec для изменённой спецификации `collect-dataset` проходит. При проверке всех спецификаций OpenSpec также сообщает о формате сценариев в `first-pipeline`, унаследованных из базового коммита.

## Повторный запуск на сервере

Новая серия потребляет квоту модели. Команда использует отдельный идентификатор для каждой серии. Доступ к OpenRouter и Langfuse загружается тем же способом, что и для штатного агента.

```sh
series=/root/hackathon_experiments/trickybugs50-main-no-review-20261126T171936Z
cd "$series/source"
export OPENROUTER_API_KEY
OPENROUTER_API_KEY=$(cat /etc/codehacker/openrouter.key)
. ./deploy/load-tracing-env.sh
next=/root/hackathon_experiments/trickybugs50-main-no-review-$(date -u +%Y%m%dT%H%M%SZ)
image=sha256:30340af464e543f75375107ff3f4813b779880f2fac8e73ac8d098cd72dca7fa
python3 -m experiments.full_eval --dataset /root/hackathon_v2/datasets/trickybugs50 \
  --output "$next/run" --image "$image" --workers 4
```

Перед первым вызовом модели раннер проверяет 50 записей манифеста, SHA-256 всех 150 исходных файлов и наличие 161 пары опубликованных примеров непосредственно в условиях. В рабочем процессе доступ к эталону получает только коллектор после выбора финального входа. Настройки модели, промпты, синтаксическая проверка валидаторов, бюджет двух исправлений, стратегии генерации, судья и интерфейс Sandbox взяты из указанного коммита `main`. Вместо LLM-ревью примеры из условия передаются штатному механизму проверки валидаторов. Кэш каждой серии находится в её новом каталоге.

## Артефакты

У исходной серии полный журнал запуска лежит в `$series/run.log`, происхождение данных и конфигурация — в `$series/run/metadata.json`, результат — в `$series/run/observations.jsonl`. По полю `run_id` из `$series/run/pairs/<task>/result.json` можно открыть `$series/run/state/runs/<run_id>/events.jsonl`, отчёт агента и исходные потоки программ. Строки итогового JSONL повторяют порядок манифеста. В отчёте задачи без отправленного эталону финального входа остаются в знаменателе 50.

Предыдущий полный прогон использовал рабочую версию экспериментальной ветки с улучшенным построителем, проверками и своим профилем исправлений. Однопроходный baseline в том же предыдущем эксперименте получал только условие и присланный C++. [Предыдущий полный прогон](https://github.com/noobmaster-ru/hse-hackaton/blob/8e3d3b84ffa9042442a5f4718f0e3a485216fd12/reports/trickybugs50-full-no-review-20261126T164510Z/REPORT.md) · [Single-LLM baseline](https://github.com/noobmaster-ru/hse-hackaton/blob/8e3d3b84ffa9042442a5f4718f0e3a485216fd12/reports/trickybugs50-single-llm-20261126T1651Z-GswP73/REPORT.md)
