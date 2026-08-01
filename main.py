"""
Точка входу: читає input_requests.csv, класифікує всі рядки через LLM
(паралельно), шукає дублікати, пише output/ і, якщо налаштовано,
відправляє результат у Google Sheets і дайджест у Telegram.

    python main.py
    python main.py --limit 3 --concurrency 2
"""

import argparse
import asyncio
import csv
import json
import os
from pathlib import Path

from dotenv import load_dotenv

from integrations import send_telegram_digest, write_to_sheet
from llm_client import classify_request, link_duplicates, usage
from report import build_csv, build_report
from schema import ClassifiedRequest, ProcessingStatus

load_dotenv()

OUTPUT_DIR = Path("output")


def load_requests(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    missing = [r for r in rows if not r.get("id")]
    if missing:
        raise ValueError(f"У {path} є рядки без id — файл побитий")
    return rows


async def classify_all(rows: list[dict], concurrency: int) -> list[ClassifiedRequest]:
    # Free tier Gemini має ліміт запитів на хвилину, тому не пускаємо всі
    # запити одночасно — семафор дешевший за розгрібання 429.
    sem = asyncio.Semaphore(concurrency)
    done = 0

    async def one(row: dict) -> ClassifiedRequest:
        nonlocal done
        async with sem:
            result = await classify_request(row)
        done += 1
        mark = "!" if result.processing_status is ProcessingStatus.FALLBACK else "."
        print(f"  [{done}/{len(rows)}] {result.id} {mark} {result.category.value}")
        return result

    # gather зберігає порядок вхідних задач, тому вивід іде в порядку CSV,
    # а не в порядку, в якому відповіла модель.
    return list(await asyncio.gather(*(one(row) for row in rows)))


async def run(input_csv: Path, limit: int | None, concurrency: int) -> None:
    rows = load_requests(input_csv)
    if limit:
        rows = rows[:limit]
    print(f"Класифікую {len(rows)} запитів (паралельно по {concurrency})...")

    results = await classify_all(rows, concurrency)

    print("Шукаю дублікати...")
    await link_duplicates(results)

    OUTPUT_DIR.mkdir(exist_ok=True)
    payload = [r.model_dump(mode="json") for r in results]
    (OUTPUT_DIR / "output.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (OUTPUT_DIR / "report.md").write_text(build_report(results), encoding="utf-8")
    (OUTPUT_DIR / "report.csv").write_text(build_csv(results), encoding="utf-8-sig")

    failed = sum(1 for r in results if r.processing_status is ProcessingStatus.FALLBACK)
    print(
        f"\nГотово: {len(results)} запитів, помилок обробки — {failed}.\n"
        f"Токени: {usage['prompt']} вхідних + {usage['output']} вихідних "
        f"за {usage['calls']} викликів.\n"
        f"Файли: {OUTPUT_DIR}/output.json, report.md, report.csv"
    )

    write_to_sheet(results)
    send_telegram_digest(results)


def main() -> None:
    parser = argparse.ArgumentParser(description="Тріаж вхідних запитів до AI-юніту")
    parser.add_argument("--input", type=Path, default=Path("input_requests.csv"))
    parser.add_argument("--limit", type=int, default=None, help="обробити лише перші N рядків")
    parser.add_argument(
        "--concurrency",
        type=int,
        default=int(os.getenv("CONCURRENCY", "5")),
        help="скільки запитів до LLM одночасно",
    )
    args = parser.parse_args()
    asyncio.run(run(args.input, args.limit, args.concurrency))


if __name__ == "__main__":
    main()
