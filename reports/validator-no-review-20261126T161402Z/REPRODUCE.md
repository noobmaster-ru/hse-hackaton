# Как воспроизвести эксперимент

Для сравнения использован прогон `code3` на 50 задачах TrickyBugs50. Его профиль задаёт ту же модель, температуру, лимиты и три доработки кода. В новом запуске флаг `--no-review` разрешает завершить построение после успешной компиляции и детерминированных проверок. Ошибки на них по-прежнему возвращают модуль строителю. Для формата одного целого доступен тот же встроенный валидатор. [Предыдущий эксперимент](../validator-stability-20261126T151233Z/REPORT.md) · [Параметры фактического запуска](metadata.json)

## Построение и независимая оценка

Выполните из корня этой версии репозитория на рабочем сервере, где доступны Docker, ключ модели и архивы. Приватные трассы фактического запуска находятся в `/root/hackathon_experiments/validator-no-review-20261126T161402Z/run/results/<задача>/<input|output>/events.jsonl`.

```sh
umask 077
work=$(mktemp -d /root/hackathon_experiments/validator-no-review-XXXXXXXX)
prior=/root/hackathon_experiments/validator-stability-20261126T151233Z-qUO6fS
dataset=/root/hackathon_v2/datasets/trickybugs50
fixed=/root/hackathon_experiments/validator50-20261125T201400Z/heldout-final
clean=/root/hackathon_experiments/validator50-fa361e6-20261125T215800Z/external-clean
image=sha256:30340af464e543f75375107ff3f4813b779880f2fac8e73ac8d098cd72dca7fa
export OPENROUTER_API_KEY
OPENROUTER_API_KEY=$(cat /etc/codehacker/openrouter.key)
. ./deploy/load-tracing-env.sh

python3 -m experiments.validator_eval --dataset "$dataset" --image "$image" \
    --output "$work/run" --no-review --code-repairs 3 --response-retries 2 --workers 10
python3 -m experiments.validator_score --dataset "$dataset" --run "$work/run" \
    --history "$prior/history" --clean "$clean" --fixed "$fixed" --workers 8
```

Сверьте `review_enabled` в манифесте и `by_operation` у всех 100 ролей в `completion.json`. Время роли — длительность построения одного валидатора. Время всего запуска включает очередь и доставку трасс при десяти параллельных заданиях. Внешние контрольные примеры оцениваются отдельно. [Результаты по ролям](completion.json)

## Сравнение на одинаковых ответах строителя

Из приватной трассы каждой роли старого `code3` извлекается первая версия кода, дошедшая до ревью. К этому моменту она прошла компиляцию и доступные детерминированные проверки. Скрипт сверяет хеши опубликованных трасс, скомпилированного кода, датасета и образа. Затем он запускает на этих байтах ту же независимую панель в Docker. Это измерение показывает, что получилось бы на ответах прежнего строителя при остановке перед первым ревью.

```sh
PYTHONPATH=. python3 reports/validator-no-review-20261126T161402Z/replay_first_build.py \
    --dataset "$dataset" --prior "$prior/code3" \
    --published reports/validator-stability-20261126T151233Z/code3 \
    --output "$work/paired-replay" --history "$prior/history" \
    --clean "$clean" --fixed "$fixed" --workers 8
```
