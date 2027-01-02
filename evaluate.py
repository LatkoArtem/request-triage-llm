"""
Порівняння виводу моделі з ручною розміткою.

    python evaluate.py                            # збережений прогін, output/output.json
    python evaluate.py output/demo/output.json    # демо-прогін: правила, а не модель
    python evaluate.py output/demo/output.json hard_gold.csv    # складніший набір

Еталон лежить у eval_gold.csv — це моя власна розмітка тих самих 18 запитів.
Я читав raw_text, але вже після того, як побачив відповіді моделі, тому
еталон не незалежний. Порівнюються тільки ті поля, де взагалі існує
однозначна правильна відповідь: category, target_department, priority і
needs_clarification. Формулювання short_summary так не оцінити — там немає
єдиного правильного варіанта, і будь-яка автоматична метрика на ньому
міряла б збіг слів, а не збіг змісту.

Точність сама по собі мало що каже, тому скрипт друкує ще й повний список
розбіжностей: саме він показує, чи модель помиляється на дрібницях, чи
не розуміє суть запиту. Поруч стоїть базовий рівень: скільки збіглося б,
якби на кожен запит відповідати найчастішою міткою еталона.
"""

import csv
import json
import sys
from collections import Counter
from pathlib import Path

GOLD = Path("eval_gold.csv")
PREDICTIONS = Path("output/output.json")
FIELDS = ["category", "target_department", "priority", "needs_clarification"]


def load_gold(path: Path = GOLD) -> dict[str, dict]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    gold = {}
    for row in rows:
        gold[row["id"]] = {
            "category": row["category"],
            # Порожня клітинка означає "відділ не визначити" — те саме,
            # що null у виводі моделі.
            "target_department": row["target_department"] or None,
            "priority": row["priority"],
            "needs_clarification": row["needs_clarification"].strip().lower() == "true",
        }
    return gold


def score(gold: dict, predictions: dict) -> tuple[dict, list]:
    """Скільки збіглося за кожним полем і список розбіжностей, для запитів, які є в обох."""
    hits, disagreements = dict.fromkeys(FIELDS, 0), []
    for rid in gold:
        for field in FIELDS:
            if rid in predictions:
                expected, actual = gold[rid][field], predictions[rid][field]
                hits[field] += expected == actual
                if expected != actual:
                    disagreements.append((rid, field, expected, actual))
    return hits, disagreements


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else PREDICTIONS
    if not path.is_file():
        sys.exit(f"Немає {path} — спершу потрібен прогін main.py")

    gold_path = Path(sys.argv[2]) if len(sys.argv) > 2 else GOLD
    gold = load_gold(gold_path)
    predictions = {r["id"]: r for r in json.loads(path.read_text(encoding="utf-8"))}
    is_demo = any(r["processing_status"] == "demo" for r in predictions.values())
    if is_demo:
        print("ДЕМО: це збіг правил за словами з demo.py, а не точність моделі.\n")

    missing = sorted(set(gold) - set(predictions))
    if missing:
        print(f"Немає у виводі, пропускаю: {', '.join(missing)}\n")

    shared = [rid for rid in gold if rid in predictions]
    hits, disagreements = score(gold, predictions)

    total = len(shared)
    if not total:
        sys.exit(f"У {path} немає жодного запиту з {gold_path}")
    print(f"Еталон: {gold_path}, вивід: {path.as_posix()}, звірено запитів: {total}\n")
    print(f"  {'поле':22} {'збіг':>5}          завжди найчастіша мітка")
    for field in FIELDS:
        base = Counter(gold[rid][field] for rid in shared).most_common(1)[0][1]
        print(f"  {field:22} {hits[field]:>2}/{total}  {hits[field] / total:5.0%}   {base:>2}/{total}  {base / total:5.0%}")

    exact = sum(1 for rid in shared if all(gold[rid][f] == predictions[rid][f] for f in FIELDS))
    print(f"\n  усі чотири поля разом  {exact:>2}/{total}  {exact / total:5.0%}")

    if disagreements:
        print(f"\nРозбіжності ({len(disagreements)}):")
        for rid, field, expected, actual in disagreements:
            print(f"  {rid} · {field}: еталон «{expected}» -> {'правила' if is_demo else 'модель'} «{actual}»")
    else:
        print("\nРозбіжностей немає.")


if __name__ == "__main__":
    main()
