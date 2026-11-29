# Результаты всех вариантов

Явный фокус означает адресную проверку или ссылку в гипотезе суммаризатора. Общий тест может исполниться на всех открытых вариантах. Колонка Oracle содержит первый локальный номер физического запроса с позднее принятым корпусным входом. Для отсутствующих находок указана непосредственно наблюдаемая граница поиска. ID файлов и вызовов локальны для задачи.

| Вариант | Эпизоды с исполнением | Эпизодов с явным фокусом | Их номера | Исполнений | Сырые | Проверки | В очереди | Локально | Класс локального финала | Replay | Внешний финал | Исходы оценки всего корпуса | Oracle | Наблюдение | Артефакты внутри tasks/ID/ |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1-1 | 1 | 3 | 1, 2, 3 | 23 | 15 | 1 | 0 | verified | wrong_answer | reproduced | accepted | accepted × 15 | 4 | accepted | agent/calls/004/, agent/calls/006/, candidates/candidate-0025.json, observations/case-0019/origin.json |
| 1-2 | 1, 2, 3 | 1 | 2 | 450 | 0 | 0 | 0 | inconclusive | — | — | — | ∅ | — | no_raw_witness_observed | result.json |
| 1-3 | 1 | 3 | 1, 2, 3 | 23 | 15 | 1 | 0 | verified | wrong_answer | reproduced | accepted | accepted × 15 | 4 | accepted | agent/calls/004/, agent/calls/006/, candidates/candidate-0026.json, observations/case-0019/origin.json |
| 1-4 | 1, 2, 3 | 1 | 2 | 450 | 0 | 0 | 0 | inconclusive | — | — | — | ∅ | — | no_raw_witness_observed | result.json |
| 1-5 | 1, 2, 3 | 1 | 2 | 450 | 0 | 0 | 0 | inconclusive | — | — | — | ∅ | — | no_raw_witness_observed | result.json |
| 2-1 | 1 | 1 | 1 | 22 | 7 | 1 | 0 | verified | wrong_answer | reproduced | accepted | accepted × 7 | 4 | accepted | agent/calls/004/, agent/calls/005/, candidates/candidate-0002.json, observations/case-0013/origin.json |
| 2-2 | 1 | 1 | 1 | 2 | 1 | 1 | 0 | verified | wrong_answer | reproduced | accepted | accepted × 1 | 2 | accepted | agent/calls/002/, agent/calls/003/, candidates/candidate-0001.json, observations/case-0002/origin.json |
| 2-3 | 1 | 1 | 1 | 22 | 7 | 1 | 0 | verified | wrong_answer | reproduced | accepted | accepted × 7 | 4 | accepted | agent/calls/004/, agent/calls/005/, candidates/candidate-0003.json, observations/case-0013/origin.json |
| 2-4 | 1 | 1 | 1 | 22 | 2 | 1 | 0 | verified | wrong_answer | reproduced | accepted | accepted × 2 | 4 | accepted | agent/calls/004/, agent/calls/005/, candidates/candidate-0014.json, observations/case-0021/origin.json |
| 2-5 | 1 | 1 | 1 | 43 | 1 | 1 | 0 | verified | time_limit | reproduced | accepted | accepted × 1 | 9 | accepted | agent/calls/009/, agent/calls/010/, candidates/candidate-0018.json, observations/case-0037/origin.json |
| 3-1 | 1 | 1 | 1 | 2 | 1 | 1 | 0 | verified | wrong_answer | reproduced | semantic_match | semantic_match × 1 | — | external_semantic_match | agent/calls/001/, agent/calls/003/, candidates/candidate-0001.json, observations/case-0001/origin.json |
| 3-2 | 1, 2, 3, 4, 5 | 0 | ∅ | 393 | 0 | 0 | 0 | inconclusive | — | — | — | ∅ | — | no_raw_witness_observed | result.json |
| 3-3 | 1, 2 | 1 | 2 | 65 | 1 | 1 | 0 | verified | wrong_answer | reproduced | semantic_match | semantic_match × 1 | — | external_semantic_match | agent/calls/014/, agent/calls/015/, candidates/candidate-0013.json, observations/case-0055/origin.json |
| 3-4 | 1 | 1 | 1 | 15 | 7 | 1 | 0 | verified | wrong_answer | reproduced | semantic_match | semantic_match × 7 | — | external_semantic_match | agent/calls/007/, agent/calls/010/, candidates/candidate-0008.json, observations/case-0010/origin.json |
| 3-5 | 1 | 1 | 1 | 15 | 4 | 1 | 0 | verified | wrong_answer | reproduced | semantic_match | semantic_match × 4 | — | external_semantic_match | agent/calls/005/, agent/calls/010/, candidates/candidate-0002.json, observations/case-0003/origin.json |
| 4-1 | 1 | 1 | 1 | 18 | 2 | 1 | 0 | verified | wrong_answer | reproduced | accepted | accepted × 2 | 6 | accepted | agent/calls/006/, agent/calls/007/, agent/calls/009/, candidates/candidate-0014.json, observations/case-0018/origin.json |
| 4-2 | 1 | 1 | 1 | 11 | 7 | 1 | 0 | verified | runtime_error | reproduced | accepted | accepted × 7 | 3 | accepted | agent/calls/003/, agent/calls/004/, candidates/candidate-0002.json, observations/case-0006/origin.json |
| 4-3 | 1 | 1 | 1 | 11 | 2 | 1 | 0 | verified | wrong_answer | reproduced | accepted | accepted × 2 | 3 | accepted | agent/calls/003/, agent/calls/004/, candidates/candidate-0009.json, observations/case-0009/origin.json |
| 4-4 | 1 | 1 | 1 | 11 | 2 | 1 | 0 | verified | wrong_answer | reproduced | accepted | accepted × 2 | 3 | accepted | agent/calls/003/, agent/calls/004/, candidates/candidate-0003.json, observations/case-0006/origin.json |
| 4-5 | 1 | 1 | 1 | 11 | 1 | 1 | 0 | verified | wrong_answer | reproduced | accepted | accepted × 1 | 3 | accepted | agent/calls/003/, agent/calls/004/, candidates/candidate-0004.json, observations/case-0006/origin.json |
| 5-1 | 1, 2 | 1 | 2 | 34 | 3 | 1 | 0 | verified | wrong_answer | reproduced | accepted | accepted × 3 | 12 | accepted | agent/calls/012/, agent/calls/013/, candidates/candidate-0003.json, observations/case-0027/origin.json |
| 5-2 | 1, 2, 3, 6 | 0 | ∅ | 57 | 0 | 0 | 0 | inconclusive | — | — | — | ∅ | — | no_raw_witness_observed | result.json |
| 5-3 | 1, 2, 3, 6 | 0 | ∅ | 57 | 0 | 0 | 0 | inconclusive | — | — | — | ∅ | — | no_raw_witness_observed | result.json |
| 5-4 | 1, 2 | 1 | 2 | 34 | 2 | 1 | 0 | verified | wrong_answer | reproduced | accepted | accepted × 2 | 12 | accepted | agent/calls/012/, agent/calls/013/, candidates/candidate-0002.json, observations/case-0026/origin.json |
| 5-5 | 1, 2, 3 | 1 | 3 | 49 | 2 | 1 | 0 | verified | wrong_answer | reproduced | accepted | accepted × 2 | 27 | accepted | agent/calls/027/, agent/calls/028/, candidates/candidate-0006.json, observations/case-0043/origin.json |
| 6-1 | 1, 2, 3, 4 | 0 | ∅ | 450 | 0 | 0 | 0 | inconclusive | — | — | — | ∅ | — | no_raw_witness_observed | result.json |
| 6-2 | 1 | 1 | 1 | 21 | 15 | 1 | 0 | verified | wrong_answer | reproduced | accepted | accepted × 15 | 2 | accepted | agent/calls/002/, agent/calls/003/, candidates/candidate-0009.json, observations/case-0013/origin.json |
| 6-3 | 1 | 1 | 1 | 21 | 3 | 1 | 0 | verified | wrong_answer | reproduced | accepted | accepted × 3 | 2 | accepted | agent/calls/002/, agent/calls/003/, candidates/candidate-0018.json, observations/case-0021/origin.json |
| 6-4 | 1, 2, 3, 4 | 0 | ∅ | 450 | 0 | 0 | 0 | inconclusive | — | — | — | ∅ | — | no_raw_witness_observed | result.json |
| 6-5 | 1 | 1 | 1 | 82 | 1 | 1 | 0 | verified | wrong_answer | reproduced | accepted | accepted × 1 | 7 | accepted | agent/calls/007/, agent/calls/009/, candidates/candidate-0019.json, observations/case-0073/origin.json |
| 7-1 | 1, 2, 3, 5 | 5 | 1, 2, 3, 4, 5 | 19 | 14 | 11 | 0 | verified | wrong_answer | reproduced | accepted | accepted × 1, invalid_input × 13 | 36 | accepted | agent/calls/003/, agent/calls/036/, agent/calls/037/, candidates/candidate-0042.json, observations/case-0016/origin.json |
| 7-2 | 1, 2, 3, 5 | 5 | 1, 2, 3, 4, 5 | 19 | 13 | 10 | 0 | verified | wrong_answer | reproduced | accepted | accepted × 1, invalid_input × 12 | 36 | accepted | agent/calls/003/, agent/calls/036/, agent/calls/037/, candidates/candidate-0043.json, observations/case-0016/origin.json |
| 7-3 | 1 | 1 | 1 | 7 | 3 | 1 | 0 | verified | time_limit | reproduced | invalid_input | invalid_input × 3 | — | external_invalid_input | agent/calls/003/, agent/calls/005/, candidates/candidate-0013.json, observations/case-0007/origin.json |
| 7-4 | 1, 2, 3, 5 | 5 | 1, 2, 3, 4, 5 | 19 | 14 | 14 | 0 | inconclusive | — | — | — | invalid_input × 13, semantic_match × 1 | — | raw_without_accepted_final | agent/calls/003/ |
| 7-5 | 1, 2, 3, 5 | 5 | 1, 2, 3, 4, 5 | 19 | 13 | 13 | 0 | inconclusive | — | — | — | invalid_input × 12, semantic_match × 1 | — | raw_without_accepted_final | agent/calls/003/ |
| 8-1 | 1 | 0 | ∅ | 2 | 0 | 0 | 0 | error | — | — | — | ∅ | — | no_raw_witness_observed | result.json |
| 8-2 | 1 | 0 | ∅ | 2 | 0 | 0 | 0 | error | — | — | — | ∅ | — | no_raw_witness_observed | result.json |
| 8-3 | 1 | 0 | ∅ | 2 | 0 | 0 | 0 | error | — | — | — | ∅ | — | no_raw_witness_observed | result.json |
| 8-4 | 1 | 0 | ∅ | 2 | 0 | 0 | 0 | error | — | — | — | ∅ | — | no_raw_witness_observed | result.json |
| 8-5 | 1 | 0 | ∅ | 2 | 0 | 0 | 0 | error | — | — | — | ∅ | — | no_raw_witness_observed | result.json |
| 9-1 | 1 | 1 | 1 | 1 | 1 | 1 | 0 | verified | wrong_answer | reproduced | accepted | accepted × 1 | 1 | accepted | agent/calls/001/, agent/calls/002/, candidates/candidate-0001.json, observations/case-0001/origin.json |
| 9-2 | 1, 2 | 1 | 2 | 8 | 1 | 1 | 0 | verified | wrong_answer | reproduced | accepted | accepted × 1 | 13 | accepted | agent/calls/013/, agent/calls/014/, candidates/candidate-0002.json, observations/case-0008/origin.json |
| 9-3 | 1, 2, 3 | 0 | ∅ | 18 | 0 | 0 | 0 | error | — | — | — | ∅ | — | no_raw_witness_observed | result.json |
| 9-4 | 1, 2, 3 | 0 | ∅ | 18 | 0 | 0 | 0 | error | — | — | — | ∅ | — | no_raw_witness_observed | result.json |
| 9-5 | 1, 2, 3 | 0 | ∅ | 18 | 0 | 0 | 0 | error | — | — | — | ∅ | — | no_raw_witness_observed | result.json |
| 10-1 | 1 | 1 | 1 | 2 | 1 | 1 | 0 | verified | wrong_answer | reproduced | accepted | accepted × 1 | 2 | accepted | agent/calls/002/, agent/calls/003/, candidates/candidate-0001.json, observations/case-0002/origin.json |
| 10-2 | 1 | 1 | 1 | 16 | 1 | 1 | 0 | verified | wrong_answer | reproduced | accepted | accepted × 1 | 12 | accepted | agent/calls/012/, agent/calls/013/, candidates/candidate-0004.json, observations/case-0014/origin.json |
| 10-3 | 1 | 1 | 1 | 3 | 1 | 1 | 0 | verified | wrong_answer | reproduced | accepted | accepted × 1 | 4 | accepted | agent/calls/004/, agent/calls/005/, candidates/candidate-0002.json, observations/case-0003/origin.json |
| 10-4 | 1 | 1 | 1 | 3 | 1 | 1 | 0 | verified | wrong_answer | reproduced | accepted | accepted × 1 | 4 | accepted | agent/calls/004/, agent/calls/005/, candidates/candidate-0003.json, observations/case-0003/origin.json |
| 10-5 | 1, 2, 3 | 0 | ∅ | 71 | 0 | 0 | 0 | inconclusive | — | — | — | ∅ | — | no_raw_witness_observed | result.json |
