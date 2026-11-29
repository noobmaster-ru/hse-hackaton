# Все зарегистрированные решения о рестарте

Окно содержит номера физических запросов внутри задачи. Несколько решений могут ссылаться на один и тот же сигнал детектора.

| Задача | Эпизод | Решение | Вызов | Причина решения | Тип сигнала | Окно | Цели | Summary call | Следующий эпизод |
|---|---|---|---|---|---|---|---|---|---|
| 1 | 1 | prepared | — | — | soft_stagnation | 1, 2, 3, 4, 7, 8, 10 | variant-4, variant-5, variant-2 | 11 | 2 |
| 1 | 2 | prepared | — | — | soft_stagnation | 14, 15, 16, 17, 18, 19, 20 | variant-4, variant-2, variant-5 | 21 | 3 |
| 3 | 1 | prepared | — | — | soft_stagnation | 1, 2, 5, 6, 7, 8, 11 | variant-2, variant-3 | 12 | 2 |
| 3 | 2 | prepared | — | — | hard_stagnation | 17, 18, 19 | variant-2 | 20 | 3 |
| 3 | 3 | prepared | — | — | soft_stagnation | 21, 22, 23, 24, 25, 26, 27 | variant-2 | 28 | 4 |
| 3 | 4 | prepared | — | — | soft_stagnation | 29, 30, 31, 32, 33, 34, 35 | variant-2 | 36 | 5 |
| 3 | 5 | skipped | 43 | call_reserve | soft_stagnation | 37, 38, 39, 40, 41, 42, 43 | variant-2 | — | — |
| 3 | 5 | skipped | 44 | call_reserve | soft_stagnation | 37, 38, 39, 40, 41, 42, 43, 44 | variant-2 | — | — |
| 5 | 1 | prepared | — | — | soft_stagnation | 1, 2, 3, 4, 5, 6, 7 | variant-4, variant-5, variant-3, variant-2, variant-1 | 8 | 2 |
| 5 | 2 | prepared | — | — | hard_stagnation | 17, 18, 19 | variant-2, variant-3, variant-5 | 20 | 3 |
| 5 | 3 | prepared | — | — | hard_stagnation | 33, 34, 35 | variant-2, variant-3 | 36 | 4 |
| 5 | 4 | prepared | — | — | hard_stagnation | 37, 38, 39, 40 | variant-2, variant-3 | 41 | 5 |
| 5 | 5 | prepared | — | — | hard_stagnation | 42, 43, 44, 45 | variant-2, variant-3 | 46 | 6 |
| 5 | 6 | skipped | 50 | summary_overhead | hard_stagnation | 47, 48, 49, 50 | variant-2, variant-3 | — | — |
| 5 | 6 | skipped | 51 | call_reserve | hard_stagnation | 47, 48, 49, 50, 51 | variant-2, variant-3 | — | — |
| 5 | 6 | skipped | 52 | call_reserve | hard_stagnation | 47, 48, 49, 50, 51, 52 | variant-2, variant-3 | — | — |
| 6 | 1 | prepared | — | — | soft_stagnation | 1, 2, 4, 5, 6, 7, 10 | variant-4, variant-1 | 11 | 2 |
| 6 | 2 | prepared | — | — | soft_stagnation | 12, 13, 14, 15, 16, 17, 18 | variant-4, variant-1 | 19 | 3 |
| 6 | 3 | prepared | — | — | soft_stagnation | 20, 21, 22, 23, 24, 25, 26 | variant-4, variant-1 | 27 | 4 |
| 7 | 1 | prepared | — | — | hard_stagnation | 6, 8, 9 | variant-1, variant-2, variant-4, variant-5 | 10 | 2 |
| 7 | 2 | prepared | — | — | verification_stall | 15, 16, 17 | variant-1, variant-2, variant-4, variant-5 | 18 | 3 |
| 7 | 3 | prepared | — | — | hard_stagnation | 22, 23, 24 | variant-1, variant-2, variant-4, variant-5 | 25 | 4 |
| 7 | 4 | prepared | — | — | hard_stagnation | 27, 28, 29 | variant-1, variant-2, variant-4, variant-5 | 30 | 5 |
| 7 | 5 | verify_first | 42 | — | hard_stagnation | 38, 40, 42 | variant-4, variant-5 | — | — |
| 7 | 5 | prepared | — | — | hard_stagnation | 38, 40, 42 | variant-4, variant-5 | 44 | 6 |
| 7 | 6 | prepared | — | — | hard_stagnation | 45, 46, 47, 48 | variant-4, variant-5 | 49 | 7 |
| 7 | 7 | skipped | 56 | summary_overhead | hard_stagnation | 51, 52, 53, 56 | variant-4, variant-5 | — | — |
| 7 | 7 | skipped | 57 | summary_overhead | hard_stagnation | 51, 52, 53, 56, 57 | variant-4, variant-5 | — | — |
| 7 | 7 | skipped | 58 | call_reserve | hard_stagnation | 51, 52, 53, 56, 57, 58 | variant-4, variant-5 | — | — |
| 7 | 7 | skipped | 59 | call_reserve | hard_stagnation | 51, 52, 53, 56, 57, 58, 59 | variant-4, variant-5 | — | — |
| 9 | 1 | prepared | — | — | soft_stagnation | 1, 4, 5, 6, 7, 8, 9 | variant-4, variant-2, variant-3, variant-5 | 10 | 2 |
| 9 | 2 | prepared | — | — | soft_stagnation | 13, 15, 16, 17, 18, 19, 20 | variant-4, variant-3, variant-5 | 21 | 3 |
| 10 | 1 | prepared | — | — | soft_stagnation | 1, 2, 4, 7, 9, 10, 12, 14 | variant-5 | 15 | 2 |
| 10 | 2 | prepared | — | — | soft_stagnation | 17, 18, 19, 20, 21, 24, 27 | variant-5 | 28 | 3 |
| 10 | 3 | prepared | — | — | hard_stagnation | 35, 36, 37 | variant-5 | 38 | 4 |
