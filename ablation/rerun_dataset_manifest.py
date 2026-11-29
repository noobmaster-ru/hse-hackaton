"""Rebuild the frozen corpus after source-only eligibility review."""
import hashlib
import json
from pathlib import Path
import random
import sys

SEED = 20261129
# Reasons are recorded in shuffled population order, up to the tenth inclusion.
REVIEW = {
    "abc160_d": "Неинициализированные счётчики в варианте.",
    "abc154_e": "Граничные размеры входной строки и таблицы варианта расходятся с условием.",
    "arc069_d": "В алгоритме компонент связности используется локальная переменная с неопределённым начальным значением.",
    "arc082_a": "Вариант читает соседний элемент массива без полной проверки нижней границы.",
    "abc123_b": "Форматы чтения и печати не соответствуют типам аргументов.",
    "agc021_e": None,
    "agc033_a": "Проверяемая и индексируемая координаты сетки в варианте расходятся.",
    "abc172_c": "Граничные обращения к префиксам в варианте и эталоне не ограничены доменом массивов.",
    "abc129_d": "Вариант записывает и читает символы неинициализированной дополнительной строки.",
    "arc100_d": "Длины массивов для входной последовательности и степеней короче диапазона индексов варианта.",
    "agc034_a": None,
    "arc061_b": "Статическое выделение памяти превышает объявленный лимит; арифметика ключей координат в int.",
    "abc156_c": None,
    "abc127_e": None,
    "abc138_f": "При декодировании старшего бита эталон опирается на преобразование результата знакового сдвига, зависящее от реализации C++17.",
    "agc027_b": None,
    "agc014_a": "В варианте итерация может перестать изменять состояние до выполнения условия выхода.",
    "agc038_d": "Тип вводимого числа рёбер не покрывает допустимый диапазон.",
    "abc153_e": None,
    "abc164_b": None,
    "abc129_c": "Верхняя граница таблицы динамики варианта не покрывает служебный индекс.",
    "agc046_f": "Верхняя граница таблицы сочетаний варианта не покрывает полный цикл инициализации.",
    "agc025_b": "Промежуточное произведение int не покрывает диапазон из условия.",
    "arc088_d": "Глубина рекурсии по дереву зависит от длины пути и не ограничена стеком исполнителя.",
    "agc004_b": "Произведение int возникает до присваивания более широкому типу.",
    "abc100_a": None,
    "arc075_c": "Диапазон двоичного поиска после unique включает элементы за отсортированным префиксом.",
    "abc147_d": "Полная сумма до взятия остатка не имеет доказанного ограничения диапазоном signed long long.",
    "abc159_d": "Размер счётчиков варианта не покрывает все допустимые метки.",
    "agc012_d": None,
    "arc090_b": "Знаковый int для накопленного смещения не покрывает суммы на путях из условия.",
    "agc045_b": None,
}

TASKS = tuple(k for k, reason in REVIEW.items() if reason is None)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def freeze(root):
    meta = json.loads((root / "provenance.json").read_bytes())
    entries = {Path(x["statement"]).parent.name: x
               for x in json.loads((root / "manifest.json").read_bytes())}
    rows = sorted(meta["pairs"], key=lambda x: x["task"])
    random.Random(SEED).shuffle(rows)
    if len(rows) != 50 or [r["task"] for r in rows[:len(REVIEW)]] != list(REVIEW):
        raise ValueError("Corpus changed")
    selected = []
    review = []
    for i, r in enumerate(rows[:len(REVIEW)], 1):
        task = r["task"]
        reason = REVIEW[task]
        files = entries[task]
        hashes = {key: digest(root / path) for key, path in files.items()}
        if hashes != r["sha256"]:
            raise ValueError(f"{task}: file hashes changed")
        review.append({"position": i, "task": task, "initial_15": i <= 15,
                       "decision": "included" if reason is None else "excluded",
                       "reason": reason, "sha256": hashes})
        if reason is None:
            selected.append({"task": task, "position": i, "title": r["title"],
                             "trickybugs_id": r["trickybugs_id"], "source_row": r["row"],
                             "source_url": r["task_url"], "paths": files, "sha256": hashes,
                             "statement_language": "en", "program_language": "C++",
                             "official_sample_count": r["sample_pairs"], "cpu_seconds": r["time_seconds"],
                             "memory_mib": r["memory_mib"]})
    return {"seed": SEED, "dataset": meta["dataset"], "release": meta["release"],
            "manifest_sha256": digest(root / "manifest.json"), "provenance_sha256": digest(root / "provenance.json"),
            "population": len(rows), "sample_size": len(selected),
            "selection": "First ten qualifying pairs in random.Random(20261129).shuffle(sorted task IDs). Source-only review of full-domain indices, initialization, arithmetic, termination and storage. Unresolved boundary and resource dependence excluded. No ranks or witnesses used.",
            "review": review, "pairs": selected}


if __name__ == "__main__":
    print(json.dumps(freeze(Path(sys.argv[1])), indent=2, ensure_ascii=False))
