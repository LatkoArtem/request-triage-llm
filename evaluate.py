"""
Порівняння виводу моделі з ручною розміткою.

    python evaluate.py

Еталон лежить у eval_gold.csv — це моя власна розмітка тих самих 18 запитів,
зроблена читанням raw_text. Порівнюються тільки ті поля, де взагалі існує
однозначна правильна відповідь: category, target_department, priority і
needs_clarification. Формулювання short_summary так не оцінити — там немає
єдиного правильного варіанта, і будь-яка автоматична метрика на ньому
міряла б збіг слів, а не збіг змісту.

Точність сама по собі мало що каже, тому скрипт друкує ще й повний список
розбіжностей: саме він показує, чи модель помиляється на дрібницях, чи
не розуміє суть запиту.
"""

import csv
import json
import sys
from pathlib import Path

GOLD = Path("eval_gold.csv")
PREDICTIONS = Path("output/output.json")
FIELDS = ["category", "target_department", "priority", "needs_clarification"]


def load_gold() -> dict[str, dict]:
    with GOLD.open(encoding="utf-8-sig", newline="") as f:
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


def main() -> None:
    if not PREDICTIONS.exists():
        sys.exit(f"Немає {PREDICTIONS} — спершу потрібен прогін main.py")

    gold = load_gold()
    predictions = {r["id"]: r for r in json.loads(PREDICTIONS.read_text(encoding="utf-8"))}

    missing = sorted(set(gold) - set(predictions))
    if missing:
        print(f"Немає у виводі, пропускаю: {', '.join(missing)}\n")

    shared = [rid for rid in gold if rid in predictions]
    hits = {field: 0 for field in FIELDS}
    disagreements = []

    for rid in shared:
        for field in FIELDS:
            expected, actual = gold[rid][field], predictions[rid][field]
            if expected == actual:
                hits[field] += 1
            else:
                disagreements.append((rid, field, expected, actual))

    total = len(shared)
    print(f"Еталон: {GOLD}, звірено запитів: {total}\n")
    for field in FIELDS:
        share = hits[field] / total if total else 0
        print(f"  {field:22} {hits[field]:>2}/{total}  {share:6.0%}")

    exact = sum(1 for rid in shared if all(gold[rid][f] == predictions[rid][f] for f in FIELDS))
    print(f"\n  усі чотири поля разом  {exact:>2}/{total}  {exact / total if total else 0:6.0%}")

    if disagreements:
        print(f"\nРозбіжності ({len(disagreements)}):")
        for rid, field, expected, actual in disagreements:
            print(f"  {rid} · {field}: еталон «{expected}» -> модель «{actual}»")
    else:
        print("\nРозбіжностей немає.")


if __name__ == "__main__":
    main()
