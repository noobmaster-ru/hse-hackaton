# Универсальный HSE Hack Contest Harness

Ветка `agent-v3/universal-harness` выросла из `c0d2cf92827e82babc3f106ee83153a9f3b5197d`. Исходную ревизию фиксирует локальный тег `baseline/specialized-c0d2cf9`. Ревизия кода синтетического прогона — `678618219abc0678f462170cf48789feeed196e4`. Каждый конкурсный запуск использует одну явно выбранную модель. Реестры, история, наблюдения и бюджет адресных экспериментов ограничены текущей задачей.

## Что заменено

| Источник подгонки или утечки | Что убрано | Как работает сейчас |
|---|---|---|
| Отпечатки известных условий, особая обработка редакций | Таблица хешей, contract_id, выбор готового валидатора и fallback движка | Для любого условия создаётся пустой GeneratedContract. Хеши связывают свидетельство с точной редакцией. |
| Семейства и ручные проверки семантики | Шесть предметных модулей, их общая библиотека, встроенные оракулы, готовые серии и их acceptance-команды | Модель выводит контракт из условия и создаёт генераторы в этой сессии. Движок принимает также явные входы. |
| Старые запуски как вход поиска | prior.py, флаги продолжения и выборочного каталога, перенесённая coverage и исключения по задачам | Новый UUID для каждого поиска. Только аудитор открывает явно выбранный завершённый запуск. |
| Принудительный первый скрининг и специальные ходы | Приоритет известного каталога, короткий лимит ответа, распознавание имени семейства внутри source, статические enum и подсказки | Модель получает инструменты по состоянию PREPARE / SHARED / TARGET. Источник генератора и его ID передаются разными параметрами. |
| Предметная coverage и ручной масштаб | Подготовленные структурные признаки, cohorts, серии параметров и индивидуальные лимиты вариантов | Фактические входы, размеры, вердикты и наблюдения CPU/памяти направляют следующий ход. Одно правило распределения бюджета. |
| Исторические свидетельства и пересчёт на другой редакции | Подмешивание другого каталога результатов, режим перепроверки с готовым контрактом | Replay сверяет зафиксированные байты, сборку, вызовы модели и квалификацию. Выводит отдельный результат. |
| Дополнительный канал через обход дерева файлов | Рекурсивное хеширование произвольных файлов под исходным каталогом и автоматическая загрузка всех найденных Skills | Fingerprint и профиль читают перечисленные компоненты. Загрузчик отклоняет симлинки задач, исходников и условий. |
| Недостоверный зачёт или неверный знаменатель | Зависимость размера плана от обработанных задач, досрочная доступность исходника, принятие некоторых проблем эталона за дефект кандидата | Инвентарь зафиксирован до первой модели. Эталон проходит семантическую самопроверку, а стадию открывает фактически исполненный вход. |

Сохранились два транспортных адаптера, native function calling, локальные трассы и доставка Langfuse, учёт физических запросов, таймеры, Linux-worker, cgroup v2, поддержка Python/C++, перекрёстная проверка, дедупликация, уменьшение и свежее исполнение. Для модельных helper добавлен запрет создания и замены процессов внутри уже запущенного интерпретатора. Идентификаторы задач и вариантов могут быть текстовыми. Даже идентификатор со служебным именем поля редактора секретов сохраняется как идентификатор. Содержимое записи проходит обычное редактирование секретов.

## Путь выполнения, команды и артефакты

```text
run-harness.sh → harness_cli.py → batch.main → TaskSet.load → batch.search → run_agent
  → Profile → native tool call → ExperimentTools → GeneratedContract / sandboxed Helper
  → ExperimentEngine → reference + open submissions → classification → fresh verification
  → exact input + result.json

recheck_harness.py → finished run + dataset → integrity checks → sandboxed qualification
  → exact witness in recorded Docker image → separate audit/result.json
```

Реальные имена инструментов — `register_contract`, `check_contract`, `generate_family`, `run_family`, `screen_families`, `read_submission`, `inspect_observation`, `shrink_case`, `load_skill`. Точные аргументы, required/optional, допустимые значения и правила стадий приведены в [архитектуре](hse-agent-v3/docs/ARCHITECTURE.md). Параметры каждого физического обращения можно сверить с `agent/calls/NNN/request.json`.

Из `hse-agent-v3/` команды чистого поиска и аудита выглядят так.

```sh
./run-harness.sh --dataset /data/problems --llm hse-coder-next --runs-dir /data/runs \
  --max-calls 100 --shared-cases 200 --target-cases 50 --task-seconds 600
python3 -I acceptance/recheck_harness.py --run /data/runs/RUN_ID \
  --dataset /data/problems --out /data/audits/RUN_ID
```

Здесь RUN_ID заменяется значением из первой строки CLI. Эффективная конфигурация примера использует HSE Qwen/Qwen3-Coder-Next, temperature 0.3, max_tokens 4096, сетевой таймаут 120 с, максимум два повтора, интервал 2 с. Лимиты CPU и памяти берутся из каждого условия. Поиск записывает `config.json`, инвентарь и бюджеты в `result.json`. В `tasks/<id>/` сохраняются `input/`, `contract/versions/`, `contract/frozen.json`, `generators/`, `families/`, `observations/`, `verification/` и `solutions/`. [Формат артефактов и метрик](hse-agent-v3/docs/EXPERIMENTS.md)

## Проверки

| Проверка | Фактический результат |
|---|---|
| `python3 -m unittest discover -s tests -v` на macOS | Из 73 тестов 68 прошли. Пять Linux/Docker-тестов пропущены условием среды. |
| Полное обнаружение тестов с `V3_DOCKER_TESTS=1` в отдельной копии на выделенном Linux-сервере | 73 из 73 прошли за 21,566 с. Docker 29.1.3, cgroup v2, готовый образ `hse-agent-v3:1`. |
| Детерминированный mock E2E | Шесть вызовов провайдера, квалификация, общий генератор, чтение открытого исходника, адресная проверка, свежая верификация и уменьшение входа. На синтетической задаче о числе различных букв сохранены исходное `book\n` и уменьшенное `aa\n`. Корректный вариант остался без находки. |
| Сквозной CLI с настоящими Python/C++ в Docker и scripted provider | Две отдельные чистые сессии. Каждая использовала пять модельных ответов. На задаче о числе букв x проверены эталон, исправный вариант и вариант с логической ошибкой. Отдельный процесс аудитора воспроизвёл WA на трёх байтах `xx\n`, с нулём запросов к модели. |
| Защита и учёт | Прошли проверки отсутствия доступа helper к хостовому маркеру, сети, созданию и замене процессов, ограничений ресурсов, свежих контейнеров, отмены и очистки. Проверены две модели транспорта с mock HTTP, повторные запросы и фиксированный planned_pairs при квоте и дедлайне. |
| Smoke и внешняя оценка | Синтетический двухходовый smoke прошёл с mock-транспортом. Внешний live smoke пропущен, поскольку доступная внешняя квота для него не была подтверждена. Полный конкурсный поиск в задание не входил. Внешнего вердикта и измеренного конкурсного HSR у этой ревизии нет. |

Полный вывод Linux-прогона на момент проверки сохранён в `/tmp/hse-universal-a6ty50J5/linux-tests.log` на рабочем сервере. Для воспроизведения результатов достаточно файлов репозитория и указанного в руководстве Docker-образа.

### Что проверено на изоляцию

Одинаковая стартовая схема проверена для разных задач, перевода, переформулировки, других ID и нового run с тем же условием. При переименовании задачи и решений сравниваются входы, доступные инструменты, расходы, статусы и остановка. Генератор задачи A недоступен в B. Тест доступа к файловой системе ставит маркеры в соседние run и отчёт, перехватывает открытия и проверяет отсутствие имени и содержимого маркера в model requests. Другой тест проверяет отсутствие чтения хостового файла самим helper в Docker.

Статический аудит охватил активный Python, точки входа, конфигурацию, Markdown профиля и скрипты. Проверены удалённые имена реализаций и API, импорты, таблицы известных ответов, литеральные сравнения и выбор по ID/хешу. При просмотре оставшихся ветвей обнаружены следующие штатные применения.

- SHA-256 в Dockerfile закрепляет базовый образ. Вычисленные хеши в runtime используются для целостности, идентичности кода и входов, дедупликации и связи с зарегистрированным в памяти генератором.
- Имя reference отличает роль эталона. Отсутствующий target выбирает общий бюджет. Идентификаторы из списка текущей сессии адресуют открытые решения, наблюдения и файлы.
- Шаблоны путей и регулярные выражения проверяют формат архива, относительные пути артефактов и единицы предоставленных лимитов. Числовые пределы ограничивают ресурсы и размеры обращений. Три повтора зависят от класса TLE.
- Два числа и проверка суммы принадлежат отдельному явно выбранному CLI smoke. HSE/OpenRouter определяют протокол транспорта, доступ к учётным данным и форму запроса.

Квалификация конечным набором примеров может пропустить ошибку в валидаторе, обработке альтернативных решений или проверке оптимума. Хеши внутри локального архива не удостоверяют автора архива. Реплей подтверждает локальную воспроизводимость при этой редакции, контракте и окружении. Исторические показатели специализированного поиска к новому запуску не переносятся.

## Изменённые файлы

Пути указаны относительно корня репозитория. Список сформирован сравнением с исходной ревизией.

| Каталог | Изменены | Добавлены | Удалены |
|---|---|---|---|
| `.` | `AGENTS.md`, `README.md`, `REFACTOR_REPORT.md` | — | — |
| `hse-agent-v3` | `AGENTS.md`, `README.md`, `config.json` | — | — |
| `hse-agent-v3/acceptance` | `recheck_harness.py` | — | `cover_catalog.py`, `revalidate_revision.py`, `scale_controls.py`, `semantic_sweeps.py` |
| `hse-agent-v3/docs` | `ARCHITECTURE.md`, `EXPERIMENTS.md` | — | — |
| `hse-agent-v3/harness` | `AGENTS.md`, `agent.py`, `batch.py`, `contracts.py`, `coverage.py`, `dataset.py`, `engine.py`, `execution.py`, `generated.py`, `history.py`, `profile.py`, `smoke.py` | `arguments.py` | `prior.py` |
| `hse-agent-v3/harness/agents` | `search.agent.md` | — | — |
| `hse-agent-v3/harness/families` | — | — | `__init__.py`, `arithmetic.py`, `common.py`, `constructive.py`, `fibonacci.py`, `geometry.py`, `graphs.py`, `optimization.py` |
| `hse-agent-v3/harness/instructions` | `check_contract.instructions.md`, `generate_family.instructions.md`, `register_contract.instructions.md`, `run_family.instructions.md`, `screen_families.instructions.md` | — | — |
| `hse-agent-v3/harness/prompts` | `search-task.prompt.md` | — | — |
| `hse-agent-v3/harness/runtime` | `config.py`, `limits.py`, `trace.py` | — | — |
| `hse-agent-v3/harness/skills/constructive-outputs` | `SKILL.md` | — | — |
| `hse-agent-v3/harness/skills/enumeration` | `SKILL.md` | — | — |
| `hse-agent-v3/harness/skills/reduction` | `SKILL.md` | — | — |
| `hse-agent-v3/harness/skills/scaling` | `SKILL.md` | — | — |
| `hse-agent-v3/harness/skills/source-analysis` | `SKILL.md` | — | — |
| `hse-agent-v3/harness/tools` | `experiments.py` | — | — |
| `hse-agent-v3/tests` | `test_docker.py`, `test_harness_batch.py`, `test_harness_engine.py`, `test_harness_quota.py`, `test_hse_diagnostic_facts.py`, `test_limits.py`, `test_statement_revisions.py` | `test_dynamic_tools.py`, `test_replay.py`, `test_session_isolation.py`, `test_session_protocol.py`, `test_static_audit.py` | `test_competing_routes.py`, `test_cover_catalog.py`, `test_family_coverage.py`, `test_first_catalog_screen.py`, `test_harness_contracts.py`, `test_measured_coverage.py`, `test_navigation_search.py`, `test_prefix_cost_crossover.py`, `test_remaining_semantics.py`, `test_residual_scheduling.py`, `test_revalidate_revision.py`, `test_size_controls.py` |
| `hse-agent-v3/tests/fixtures` | `semantic_cli.py` | `session.py` | — |
