# HSE Agent v3

Агент ищет контртест по условию задачи, эталону и проверяемому решению. Для одной пары используйте `hse-agent-v3/run.sh`, для группы решений одной задачи — `hse-agent-v3/run-harness.sh`. [Запуск, сборка песочницы и примеры](hse-agent-v3/README.md)

Из корня репозитория можно посмотреть параметры обеих команд и запустить модульные тесты.

```sh
cd hse-agent-v3
./run.sh --help
./run-harness.sh --help
python3 -m unittest discover -s tests -v
```

Для воспроизведения экспериментов v2 используйте ветку `legacy_main_v2`. В ней сохранены исходники, профили, базы знаний и команды, на которые ссылаются исторические отчёты. [Версия v2](https://github.com/noobmaster-ru/hse-hackaton/tree/legacy_main_v2) · [Отчёты экспериментов](reports/)
