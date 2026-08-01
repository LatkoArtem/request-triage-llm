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
import hashlib
import json
import os
from pathlib import Path

from dotenv import load_dotenv

from integrations import send_telegram_digest, write_to_sheet
from llm_client import (
    MODEL,
    PROMPT_VERSION,
    apply_duplicate_groups,
    classify_request,
    find_duplicate_groups,
    usage,
)
from report import build_csv, build_report
from schema import ClassifiedRequest, ProcessingStatus

load_dotenv()

OUTPUT_DIR = Path("output")
CACHE_FILE = OUTPUT_DIR / "cache.jsonl"
DEDUP_CACHE_FILE = OUTPUT_DIR / "dedup_cache.json"


def load_requests(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    missing = [r for r in rows if not r.get("id")]
    if missing:
        raise ValueError(f"У {path} є рядки без id — файл побитий")
    return rows


def cache_key(row: dict) -> str:
    """
    Ключ рахується від тексту, а не від id: якщо запит переписали, це вже
    інший запит. Модель і версія промпту теж входять — інакше після заміни
    моделі прогін мовчки віддасть старі класифікації.
    """
    raw = f"{PROMPT_VERSION}|{MODEL}|{row['id']}|{row.get('raw_text', '')}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def load_cache() -> dict[str, ClassifiedRequest]:
    if not CACHE_FILE.exists():
        return {}
    cached = {}
    with CACHE_FILE.open(encoding="utf-8") as f:
        for line in f:
            try:
                entry = json.loads(line)
                cached[entry["key"]] = ClassifiedRequest.model_validate(entry["result"])
            except Exception:
                continue  # побитий рядок кешу — не привід падати, просто переробимо запит
    return cached


def append_cache(key: str, result: ClassifiedRequest) -> None:
    # Дописуємо одразу після кожної успішної класифікації, а не в кінці:
    # сенс кешу саме в тому, щоб пережити падіння посеред прогону.
    # Fallback'и не кешуємо — наступний запуск має спробувати їх ще раз.
    with CACHE_FILE.open("a", encoding="utf-8") as f:
        f.write(
            json.dumps({"key": key, "result": result.model_dump(mode="json")}, ensure_ascii=False)
            + "\n"
        )


async def dedup_groups(results: list[ClassifiedRequest]) -> list[list[str]]:
    """
    Дедуплікація з кешем. Вона залежить від усього набору, а не від окремого
    рядка, тому в загальний кеш не вписується — ключ рахується від усіх
    summary разом.

    Кеш тут потрібен не стільки заради економії, скільки заради того, щоб
    повторний запуск при вичерпаній квоті не затер уже знайдені зв'язки:
    без нього невдалий прогін мовчки віддавав порожній related_request_ids
    і псував раніше отриманий output.json.
    """
    listing = "\n".join(f"{r.id}: {r.short_summary}" for r in results)
    key = hashlib.sha1(f"{PROMPT_VERSION}|{MODEL}|{listing}".encode("utf-8")).hexdigest()

    cache = {}
    if DEDUP_CACHE_FILE.exists():
        try:
            cache = json.loads(DEDUP_CACHE_FILE.read_text(encoding="utf-8"))
        except Exception:
            cache = {}
    if key in cache:
        print("  беремо з кешу")
        return cache[key]

    groups = await find_duplicate_groups(results)
    if groups:
        cache[key] = groups
        DEDUP_CACHE_FILE.write_text(
            json.dumps(cache, ensure_ascii=False), encoding="utf-8"
        )
    return groups


async def classify_all(rows: list[dict], concurrency: int) -> list[ClassifiedRequest]:
    cached = load_cache()
    hits = sum(1 for row in rows if cache_key(row) in cached)
    if hits:
        print(f"  {hits} з {len(rows)} беремо з кешу (output/cache.jsonl)")

    # Ліміт RPM тримає llm_client; семафор обмежує кількість одночасних
    # з'єднань, щоб на великому файлі не створити 10 000 корутин з сокетами.
    sem = asyncio.Semaphore(concurrency)
    done = 0

    async def one(row: dict) -> ClassifiedRequest:
        nonlocal done
        key = cache_key(row)
        if key in cached:
            done += 1
            return cached[key]

        async with sem:
            result = await classify_request(row)
        done += 1
        if result.processing_status is ProcessingStatus.OK:
            append_cache(key, result)
        mark = "!" if result.processing_status is ProcessingStatus.FALLBACK else "."
        print(f"  [{done}/{len(rows)}] {result.id} {mark} {result.category.value}")
        return result

    # gather зберігає порядок вхідних задач, тому вивід іде в порядку CSV,
    # а не в порядку, в якому відповіла модель.
    return list(await asyncio.gather(*(one(row) for row in rows)))


async def run(input_csv: Path, limit: int | None, concurrency: int, no_cache: bool, only: str | None) -> None:
    rows = load_requests(input_csv)
    if only:
        wanted = {i.strip() for i in only.split(",")}
        rows = [r for r in rows if r["id"] in wanted]
    if limit:
        rows = rows[:limit]
    OUTPUT_DIR.mkdir(exist_ok=True)
    if no_cache:
        CACHE_FILE.unlink(missing_ok=True)
        DEDUP_CACHE_FILE.unlink(missing_ok=True)
    print(f"Класифікую {len(rows)} запитів (паралельно по {concurrency})...")

    results = await classify_all(rows, concurrency)

    print("Шукаю дублікати...")
    apply_duplicate_groups(results, await dedup_groups(results))

    payload = [r.model_dump(mode="json") for r in results]
    (OUTPUT_DIR / "output.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (OUTPUT_DIR / "report.md").write_text(build_report(results), encoding="utf-8")
    (OUTPUT_DIR / "report.csv").write_text(build_csv(results), encoding="utf-8-sig")

    failed = sum(1 for r in results if r.processing_status is ProcessingStatus.FALLBACK)
    if results and failed == len(results):
        # Коли падають геть усі рядки — це не «модель сьогодні не в гуморі»,
        # а майже завжди конфіг: не той ключ, недоступна модель, вичерпана квота.
        first = next(r.error for r in results)
        print(f"\n!! Жоден запит не класифіковано. Перша помилка:\n   {first}\n"
              f"   Перевір GEMINI_API_KEY і GEMINI_MODEL={MODEL} у .env.")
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
    parser.add_argument(
        "--no-cache", action="store_true", help="почати з нуля, ігноруючи output/cache.jsonl"
    )
    parser.add_argument(
        "--only", help="обробити лише вказані id через кому, напр. REQ-002,REQ-017"
    )
    args = parser.parse_args()
    asyncio.run(run(args.input, args.limit, args.concurrency, args.no_cache, args.only))


if __name__ == "__main__":
    main()
