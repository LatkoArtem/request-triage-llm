"""
Точка входу: читає input_requests.csv, класифікує всі рядки через LLM
(паралельно), шукає дублікати, пише output/ і, якщо налаштовано,
відправляє результат у Google Sheets і дайджест у Telegram.

    python main.py
    python main.py --limit 3 --concurrency 2
    python main.py --demo      # без ключа: правила за словами замість моделі
"""

import argparse
import asyncio
import csv
import hashlib
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

import demo
from html_report import page
from integrations import send_telegram_digest, write_to_sheet
from llm_client import (
    MODEL,
    PROMPT_VERSION,
    apply_duplicate_groups,
    classify_request,
    find_duplicate_groups,
    get_client,
    usage,
)
from report import build_csv, build_report
from schema import ClassifiedRequest, ProcessingStatus

load_dotenv()

OUTPUT_DIR = Path("output")
CACHE_FILE = OUTPUT_DIR / "cache.jsonl"
DEDUP_CACHE_FILE = OUTPUT_DIR / "dedup_cache.json"


def load_requests(path: Path) -> list[dict]:
    try:
        with path.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f, restval="")
            columns, rows = reader.fieldnames, list(reader)
    except UnicodeDecodeError:
        raise ValueError(f"{path} не в кодуванні UTF-8. Збережи файл у UTF-8, в Excel це «CSV UTF-8».") from None
    if not columns:
        raise ValueError(f"{path} порожній. Потрібні колонки id і raw_text.")
    absent = {"id", "raw_text"} - set(columns)
    if absent:
        raise ValueError(f"У {path} немає колонок: {', '.join(sorted(absent))}. Роздільник має бути комою.")
    if not rows:
        raise ValueError(f"У {path} немає жодного запиту")
    seen = set()
    for r in rows:
        if not r["id"]:
            raise ValueError(f"У {path} є рядки без id — файл побитий")
        if r["id"] in seen:
            raise ValueError(f"У {path} id {r['id']} повторюється")
        if None in r:
            # Зайві клітинки: кома в тексті без лапок. Мовчки ми б втратили кінець повідомлення.
            raise ValueError(f"У {path} рядок {r['id']} має зайві колонки — візьми raw_text у лапки")
        seen.add(r["id"])
    return rows


def cache_key(row: dict) -> str:
    """
    У ключі все, від чого залежить запис: кожне поле рядка, яке йде в промпт
    і у вивід. Змінили текст, канал чи час — це вже інший запит. Модель і версія
    промпту теж входять — інакше після заміни моделі прогін мовчки віддасть
    старі класифікації.
    """
    fields = [row.get(name, "") for name in ("id", "channel", "timestamp", "raw_text")]
    raw = json.dumps([PROMPT_VERSION, MODEL, *fields], ensure_ascii=False)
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


async def dedup_groups(results: list[ClassifiedRequest], no_cache: bool = False) -> tuple[list[list[str]], bool]:
    """
    Дедуплікація з кешем. Вона залежить від усього набору, а не від окремого
    рядка, тому в загальний кеш не вписується — ключ рахується від усіх
    summary разом.

    Кеш тут потрібен не стільки заради економії, скільки заради того, щоб
    повторний запуск при вичерпаній квоті не затер уже знайдені зв'язки:
    без нього невдалий прогін віддавав порожній related_request_ids
    і псував раніше отриманий output.json. Зберігаємо лише повний результат,
    зокрема порожній: частковий назавжди сховав би пари з чанка, що впав.
    """
    # Fallback'и не порівнюємо: замість summary в них однакова заглушка,
    # і два збої виглядали б для моделі як два однакові запити.
    results = [r for r in results if r.processing_status is ProcessingStatus.OK]
    listing = "\n".join(f"{r.id}: {r.short_summary}" for r in results)
    key = hashlib.sha1(f"{PROMPT_VERSION}|{MODEL}|{listing}".encode("utf-8")).hexdigest()

    cache = {}
    if DEDUP_CACHE_FILE.exists():
        try:
            cache = json.loads(DEDUP_CACHE_FILE.read_text(encoding="utf-8"))
        except Exception:
            cache = {}
    if key in cache and not no_cache:
        print("  беремо з кешу")
        return cache[key], True

    groups, complete = await find_duplicate_groups(results)
    if complete:
        cache[key] = groups
        DEDUP_CACHE_FILE.write_text(
            json.dumps(cache, ensure_ascii=False), encoding="utf-8"
        )
    return groups, complete


async def classify_all(rows: list[dict], concurrency: int, no_cache: bool = False) -> list[ClassifiedRequest]:
    # З --no-cache файл лишається: нові рядки в кінці перекриють старі,
    # а оплачені відповіді про решту запитів не зникнуть.
    cached = {} if no_cache else load_cache()
    hits = sum(1 for row in rows if cache_key(row) in cached)
    if hits:
        print(f"  {hits} з {len(rows)} беремо з кешу (output/cache.jsonl)")

    # Ліміт RPM тримає llm_client; семафор обмежує кількість одночасних
    # з'єднань, щоб на великому файлі не створити 10 000 корутин з сокетами.
    sem = asyncio.Semaphore(max(1, concurrency))
    done = 0

    async def one(row: dict) -> ClassifiedRequest:
        nonlocal done
        key = cache_key(row)
        if key in cached:
            done += 1
            return cached[key]

        await sem.acquire()
        result = await classify_request(row)
        # Після SetupError сюди не доходимо навмисно: місце лишається зайнятим, і жоден
        # новий запит не стартує. Інакше наступні встигають почати з'єднання, прогін
        # обриває їх на півдорозі, і під поясненням помилки з'являється RuntimeWarning.
        sem.release()
        done += 1
        if result.processing_status is ProcessingStatus.OK:
            append_cache(key, result)
        outcome = f". {result.category.value}" if result.processing_status is ProcessingStatus.OK else f"! {result.error}"
        print(f"  [{done}/{len(rows)}] {result.id} {outcome}")
        return result

    # gather зберігає порядок вхідних задач, тому вивід іде в порядку CSV,
    # а не в порядку, в якому відповіла модель.
    return list(await asyncio.gather(*(one(row) for row in rows)))


async def run(
    input_csv: Path, limit: int | None, concurrency: int, no_cache: bool, only: str | None, demo_mode: bool = False
) -> None:
    rows = load_requests(input_csv)
    if only:
        wanted = {i.strip() for i in only.split(",") if i.strip()}
        rows = [r for r in rows if r["id"] in wanted]
        unknown = wanted - {r["id"] for r in rows}
        if unknown or not rows:
            raise ValueError(f"У {input_csv} немає id: {', '.join(sorted(unknown)) or only}")
    if limit:
        rows = rows[:limit]

    # Демо пише в окрему папку, щоб не затерти результат справжньої моделі.
    out = OUTPUT_DIR / "demo" if demo_mode else OUTPUT_DIR
    out.mkdir(parents=True, exist_ok=True)
    if demo_mode:
        print(f"ДЕМО: {len(rows)} запитів розбирають правила за словами з demo.py, а не модель.")
        results = [demo.classify(row) for row in rows]
        groups, complete = demo.duplicate_groups(results), True
        source = "Демо: поля заповнили правила за словами з `demo.py`, а не мовна модель."
        source_en = "Demo: keyword rules from demo.py filled in the fields, not a language model."
    else:
        get_client()  # без ключа зупиняємось тут, до запису файлів
        print(f"Класифікую {len(rows)} запитів (паралельно по {concurrency})...")
        results = await classify_all(rows, concurrency, no_cache)
        if all(r.processing_status is ProcessingStatus.FALLBACK for r in results):
            # Хибний ключ чи модель сюди не доходять, їх зупиняє SetupError. Коли все одно
            # падають геть усі рядки, це майже завжди вичерпана квота або мережа.
            # Файли не чіпаємо, щоб не затерти результат попереднього прогону.
            raise RuntimeError(
                f"Жоден запит не класифіковано, файли в {out} не змінено. Перша помилка:\n"
                f"   {results[0].error}\n   Перевір мережу, квоту ключа і RPM у .env."
            )
        print("Шукаю дублікати...")
        groups, complete = await dedup_groups(results, no_cache)
        source = f"Модель: `{MODEL}`, промпт {PROMPT_VERSION}."
        source_en = f"Model: {MODEL}, prompt {PROMPT_VERSION}."

    apply_duplicate_groups(results, groups)
    payload = [r.model_dump(mode="json") for r in results]
    (out / "output.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out / "report.md").write_text(build_report(results, source, complete), encoding="utf-8")
    (out / "report.csv").write_text(build_csv(results), encoding="utf-8-sig")
    note = (source.replace("`", ""), source_en)
    (out / "report.html").write_text(page([("run", ("", ""), note, results, None)]), encoding="utf-8")

    failed = sum(1 for r in results if r.processing_status is ProcessingStatus.FALLBACK)
    print(f"\nГотово: {len(results)} запитів, помилок обробки — {failed}.")
    if not demo_mode:
        print(f"Токени: {usage['prompt']} вхідних + {usage['output']} вихідних за {usage['calls']} викликів.")
    print(f"Файли: {out.as_posix()}/output.json, report.html, report.md, report.csv")

    if demo_mode:
        return  # правила не мають права переписати справжню таблицю чи писати в чат
    write_to_sheet(results)
    send_telegram_digest(results)


def positive(text: str) -> int:
    if not text.isdecimal() or int(text) < 1:
        raise argparse.ArgumentTypeError(f"потрібне ціле число від 1, а не «{text}»")
    return int(text)


def main() -> None:
    # Windows без цього пише в канал чи файл своїм кодуванням, і кирилиця псується.
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Тріаж вхідних запитів до AI-юніту")
    parser.add_argument("--input", type=Path, default=Path("input_requests.csv"))
    parser.add_argument("--limit", type=positive, default=None, help="обробити лише перші N рядків")
    parser.add_argument(
        "--concurrency",
        type=int,
        default=os.getenv("CONCURRENCY") or "5",  # рядок: нечислове значення argparse пояснить сам
        help="скільки запитів до LLM одночасно",
    )
    parser.add_argument(
        "--no-cache", action="store_true", help="спитати модель ще раз, а не брати відповіді з output/cache.jsonl"
    )
    parser.add_argument(
        "--only", help="обробити лише вказані id через кому, напр. REQ-002,REQ-017"
    )
    parser.add_argument(
        "--demo", action="store_true", help="без ключа: правила за словами замість моделі, результат в output/demo"
    )
    args = parser.parse_args()
    try:
        asyncio.run(run(args.input, args.limit, args.concurrency, args.no_cache, args.only, args.demo))
    except (OSError, ValueError, RuntimeError) as e:
        sys.exit(f"Помилка: {e}")


if __name__ == "__main__":
    main()
