# Воспроизведение проверки TrickyBugs50

Нужны рабочий Linux-сервер, Docker, модель и два исторических архива с контрольными суммами из эксперимента. Раннер сверяет хеши условий с паспортами и извлекает 161 официальную пару из 50 условий. Каждая роль получает своё условие, проверенные официальные примеры и пустой кэш. Архивные ответы, размеченные нарушения формата и прежние вердикты читает отдельный процесс оценки после окончания построения. [Раннер](../../experiments/validator_eval.py) · [Внешние проверки](../../experiments/validator_score.py) · [Исторические данные в GitHub](https://github.com/noobmaster-ru/hse-hackaton/tree/b98071412a9f35cf7f050af9acabced2b9664320/reports)

Из корня рабочего дерева на сервере задайте новый каталог для трёх прогонов и подготовьте опубликованные исторические панели.

```sh
umask 077
dataset=/root/hackathon_v2/datasets/trickybugs50
series=$(mktemp -d /root/hackathon_experiments/validator-stability-XXXXXXXX)
git cat-file -e b98071412a9f35cf7f050af9acabced2b9664320^{commit} 2>/dev/null || git fetch origin experiments/trickybugs50-compiler-diagnostics
git archive b98071412a9f35cf7f050af9acabced2b9664320 reports | tar -x -C "$series"
history="$series/reports"
clean=/root/hackathon_experiments/validator50-fa361e6-20261125T215800Z/external-clean
fixed=/root/hackathon_experiments/validator50-20261125T201400Z/heldout-final
image="hse-validator-stability:$(date -u +%Y%m%dT%H%M%SZ)"
docker build -t "$image" sandbox
export OPENROUTER_API_KEY
OPENROUTER_API_KEY=$(cat /etc/codehacker/openrouter.key)
. ./deploy/load-tracing-env.sh

build() {
  run_name=$1
  budget=$2
  shift 2
  python3 -m experiments.validator_eval --dataset "$dataset" --image "$image" \
    --output "$series/$run_name" --workers 10 --code-repairs "$budget" "$@"
}
score() {
  python3 -m experiments.validator_score --dataset "$dataset" --run "$series/$1" \
    --history "$history" --clean "$clean" --fixed "$fixed" --workers 8
}

build smoke 3 --failed-from "$history/trickybugs50-validator-evaluation-fa361e6/roles.jsonl"
score smoke
build code3 3 && score code3
build code2 2 && score code2
```

Исторические файлы можно также распаковать из отдельного клона ветки экспериментов на том же коммите. Ключ и частные трассы остаются на рабочем сервере. Параметры `--task` и `--kind` ограничивают выборку. В `completion.json` поле `selected` показывает фактическое число запрошенных ролей, а `dataset_roles` — размер всего датасета. Каждому новому запуску нужен свой каталог. При прерывании сохраняются записанные трассы и результаты завершённых ролей.

Для контролируемого сравнения повторов используются одинаковые синтетические ответы ревьюера. Этот тест запускает рабочий код ролей с локальным транспортом.

```sh
python3 -m experiments.validator_response_replay
```

Для каждого реального запуска `metadata.json` содержит эффективную конфигурацию, хеши исходников, образа и датасета. В `results/<task>/<input|output>/` находятся `events.jsonl`, `result.json` и, при успешном построении, `accepted-validator.json`. `external.json` содержит фактические вердикты и хеши независимых наблюдений. В `summary.json` объединены метрики по ролям, ошибкам, попыткам, токенам и внешним контролям.

Новая дополнительная входная панель содержит десять примеров для трёх задач. Ограничения размечены по текстам до запроса к модели. В их числе порядок L и R, диапазоны и соответствие длины массива объявленному N. [Примеры и источник каждого ограничения](../../experiments/validator_input_panel.json)
