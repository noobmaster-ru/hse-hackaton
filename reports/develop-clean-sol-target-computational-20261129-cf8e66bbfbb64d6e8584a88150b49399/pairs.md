# Все 50 вариантов

Replay повторяет локальный финал в свежей песочнице. Независимый финал и Oracle рассчитаны отдельным архивным оценщиком. Oracle означает наличие хотя бы одного принятого входа среди сырых кандидатов варианта. Номера запросов отсчитываются внутри задачи.

| Вариант | Исполнения | Сырые | Попытки проверки | Локальный результат | Выбранный кандидат | Replay | Независимый финал | Oracle | Происхождение принятого финала | Исходы всего корпуса | Где потеряна пара |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1-1 | 123 | 50 | 1 | wrong_answer | candidate-0099 | reproduced | accepted | да | общий, вызов 6 | accepted × 50 | Финал принят |
| 1-2 | 202 | 21 | 1 | wrong_answer | candidate-0124 | reproduced | accepted | да | общий, вызов 26 | accepted × 21 | Финал принят |
| 1-3 | 146 | 3 | 1 | wrong_answer | candidate-0101 | reproduced | accepted | да | общий, вызов 15 | accepted × 3 | Финал принят |
| 1-4 | 321 | 1 | 1 | wrong_answer | candidate-0125 | reproduced | accepted | да | адресный, выбранная цель, вызов 44 | accepted × 1 | Финал принят |
| 1-5 | 123 | 50 | 1 | wrong_answer | candidate-0100 | reproduced | accepted | да | общий, вызов 6 | accepted × 50 | Финал принят |
| 10-1 | 59 | 1 | 1 | wrong_answer | candidate-0005 | reproduced | accepted | да | общий, вызов 26 | accepted × 1 | Финал принят |
| 10-2 | 10 | 2 | 1 | wrong_answer | candidate-0003 | reproduced | invalid_input | нет | — | invalid_input × 2 | Вход не прошёл независимую валидацию |
| 10-3 | 38 | 1 | 1 | wrong_answer | candidate-0004 | reproduced | accepted | да | общий, вызов 12 | accepted × 1 | Финал принят |
| 10-4 | 10 | 1 | 1 | wrong_answer | candidate-0001 | reproduced | accepted | да | общий, вызов 1 | accepted × 1 | Финал принят |
| 10-5 | 136 | 0 | 0 | inconclusive | — | — | — | нет | — | — | Сырых кандидатов не зафиксировано |
| 2-1 | 28 | 8 | 1 | wrong_answer | candidate-0017 | reproduced | accepted | да | общий, вызов 16 | accepted × 8 | Финал принят |
| 2-2 | 15 | 14 | 1 | wrong_answer | candidate-0001 | reproduced | accepted | да | общий, вызов 1 | accepted × 14 | Финал принят |
| 2-3 | 28 | 9 | 1 | wrong_answer | candidate-0016 | reproduced | accepted | да | общий, вызов 16 | accepted × 9 | Финал принят |
| 2-4 | 42 | 7 | 1 | wrong_answer | candidate-0033 | reproduced | accepted | да | общий, вызов 26 | accepted × 7 | Финал принят |
| 2-5 | 18 | 1 | 1 | time_limit | candidate-0015 | reproduced | accepted | да | общий, вызов 14 | accepted × 1 | Финал принят |
| 3-1 | 22 | 7 | 6 | wrong_answer | candidate-0010 | reproduced | semantic_match | нет | — | semantic_match × 6, invalid_input × 1 | Ответы эквивалентны по условию |
| 3-2 | 79 | 0 | 0 | inconclusive | — | — | — | нет | — | — | Сырых кандидатов не зафиксировано |
| 3-3 | 79 | 0 | 0 | inconclusive | — | — | — | нет | — | — | Сырых кандидатов не зафиксировано |
| 3-4 | 22 | 3 | 3 | wrong_answer | candidate-0009 | reproduced | semantic_match | нет | — | semantic_match × 3 | Ответы эквивалентны по условию |
| 3-5 | 22 | 4 | 4 | wrong_answer | candidate-0005 | reproduced | semantic_match | нет | — | semantic_match × 4 | Ответы эквивалентны по условию |
| 4-1 | 28 | 3 | 1 | wrong_answer | candidate-0007 | reproduced | accepted | да | общий, вызов 3 | accepted × 3 | Финал принят |
| 4-2 | 28 | 23 | 1 | runtime_error | candidate-0044 | reproduced | accepted | да | общий, вызов 5 | accepted × 17, invalid_input × 6 | Финал принят |
| 4-3 | 28 | 8 | 1 | wrong_answer | candidate-0002 | reproduced | accepted | да | общий, вызов 3 | accepted × 7, invalid_input × 1 | Финал принят |
| 4-4 | 28 | 11 | 1 | wrong_answer | candidate-0045 | reproduced | accepted | да | общий, вызов 5 | accepted × 3, invalid_input × 8 | Финал принят |
| 4-5 | 28 | 6 | 1 | wrong_answer | candidate-0046 | reproduced | accepted | да | общий, вызов 5 | accepted × 3, invalid_input × 3 | Финал принят |
| 5-1 | 23 | 11 | 1 | wrong_answer | candidate-0001 | reproduced | accepted | да | общий, вызов 4 | accepted × 11 | Финал принят |
| 5-2 | 33 | 1 | 1 | wrong_answer | candidate-0016 | reproduced | accepted | да | общий, вызов 17 | accepted × 1 | Финал принят |
| 5-3 | 46 | 0 | 0 | inconclusive | — | — | — | нет | — | — | Сырых кандидатов не зафиксировано |
| 5-4 | 23 | 1 | 1 | wrong_answer | candidate-0012 | reproduced | accepted | да | общий, вызов 4 | accepted × 1 | Финал принят |
| 5-5 | 23 | 3 | 1 | wrong_answer | candidate-0011 | reproduced | accepted | да | общий, вызов 4 | accepted × 3 | Финал принят |
| 6-1 | 0 | 0 | 0 | unprocessed | — | — | — | нет | — | — | Задача не начата до исчерпания квоты HSE |
| 6-2 | 0 | 0 | 0 | unprocessed | — | — | — | нет | — | — | Задача не начата до исчерпания квоты HSE |
| 6-3 | 0 | 0 | 0 | unprocessed | — | — | — | нет | — | — | Задача не начата до исчерпания квоты HSE |
| 6-4 | 0 | 0 | 0 | unprocessed | — | — | — | нет | — | — | Задача не начата до исчерпания квоты HSE |
| 6-5 | 0 | 0 | 0 | unprocessed | — | — | — | нет | — | — | Задача не начата до исчерпания квоты HSE |
| 7-1 | 0 | 0 | 0 | unprocessed | — | — | — | нет | — | — | Задача не начата до исчерпания квоты HSE |
| 7-2 | 0 | 0 | 0 | unprocessed | — | — | — | нет | — | — | Задача не начата до исчерпания квоты HSE |
| 7-3 | 0 | 0 | 0 | unprocessed | — | — | — | нет | — | — | Задача не начата до исчерпания квоты HSE |
| 7-4 | 0 | 0 | 0 | unprocessed | — | — | — | нет | — | — | Задача не начата до исчерпания квоты HSE |
| 7-5 | 0 | 0 | 0 | unprocessed | — | — | — | нет | — | — | Задача не начата до исчерпания квоты HSE |
| 8-1 | 0 | 0 | 0 | unprocessed | — | — | — | нет | — | — | Задача не начата до исчерпания квоты HSE |
| 8-2 | 0 | 0 | 0 | unprocessed | — | — | — | нет | — | — | Задача не начата до исчерпания квоты HSE |
| 8-3 | 0 | 0 | 0 | unprocessed | — | — | — | нет | — | — | Задача не начата до исчерпания квоты HSE |
| 8-4 | 0 | 0 | 0 | unprocessed | — | — | — | нет | — | — | Задача не начата до исчерпания квоты HSE |
| 8-5 | 0 | 0 | 0 | unprocessed | — | — | — | нет | — | — | Задача не начата до исчерпания квоты HSE |
| 9-1 | 0 | 0 | 0 | unprocessed | — | — | — | нет | — | — | Задача не начата до исчерпания квоты HSE |
| 9-2 | 0 | 0 | 0 | unprocessed | — | — | — | нет | — | — | Задача не начата до исчерпания квоты HSE |
| 9-3 | 0 | 0 | 0 | unprocessed | — | — | — | нет | — | — | Задача не начата до исчерпания квоты HSE |
| 9-4 | 0 | 0 | 0 | unprocessed | — | — | — | нет | — | — | Задача не начата до исчерпания квоты HSE |
| 9-5 | 0 | 0 | 0 | unprocessed | — | — | — | нет | — | — | Задача не начата до исчерпания квоты HSE |
