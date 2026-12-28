"""
Опційні виходи: Google Sheets і Telegram-дайджест.

Обидві вмикаються самим фактом наявності env-змінних. Якщо їх немає —
функції тихо нічого не роблять, і основний пайплайн працює як раніше.
Жодна помилка інтеграції не має валити прогін: файли в output/ на цей
момент уже записані, а недоставлений дайджест — не привід втратити роботу.
"""

import os
from collections import Counter
from html import escape

from schema import ClassifiedRequest, Priority, ProcessingStatus
from report import CSV_COLUMNS


def write_to_sheet(results: list[ClassifiedRequest]) -> None:
    sheet_id = os.getenv("GOOGLE_SHEET_ID")
    creds_path = os.getenv("GOOGLE_CREDENTIALS_FILE") or "credentials.json"
    if not sheet_id:
        return

    try:
        import gspread

        gc = gspread.service_account(filename=creds_path)
        worksheet = gc.open_by_key(sheet_id).sheet1
        rows = [CSV_COLUMNS]
        for r in results:
            data = r.model_dump(mode="json")
            rows.append(
                [
                    "; ".join(data[c]) if isinstance(data[c], list) else str(data[c] if data[c] is not None else "")
                    for c in CSV_COLUMNS
                ]
            )
        worksheet.clear()
        worksheet.update(values=rows, range_name="A1")
        print(f"Google Sheet оновлено: https://docs.google.com/spreadsheets/d/{sheet_id}")
    except Exception as e:
        print(f"  ! Google Sheets пропущено: {type(e).__name__}: {e}")


def build_digest(results: list[ClassifiedRequest]) -> str:
    by_category = Counter(r.category.value for r in results)
    urgent = [r for r in results if r.priority is Priority.HIGH]
    unclear = [r for r in results if r.needs_clarification]
    failed = [r for r in results if r.processing_status is ProcessingStatus.FALLBACK]

    lines = [f"<b>Тріаж інбоксу: {len(results)} запитів</b>", ""]
    lines += [f"{cat}: {n}" for cat, n in by_category.most_common()]

    # Текст пише модель за чужим повідомленням. Без екранування один символ "<"
    # у summary — і Telegram відхиляє весь дайджест.
    def items(requests: list[ClassifiedRequest]) -> list[str]:
        return [f"• {escape(r.id)} — {escape(r.short_summary)}" for r in requests]

    if urgent:
        lines += ["", f"<b>🔥 Терміново ({len(urgent)})</b>"]
        lines += items(urgent)
    if unclear:
        lines += ["", f"<b>❓ Потребують уточнення ({len(unclear)})</b>"]
        lines += items(unclear)
    if failed:
        lines += ["", f"<b>⚠️ Не оброблено автоматично: {len(failed)}</b>"]

    # 4096 — ліміт Telegram на довжину повідомлення. Ріжемо по рядках: тег,
    # обрізаний посередині, Telegram теж не приймає.
    text = ""
    for i, line in enumerate(lines):
        if len(text) + len(line) > 4000:
            return f"{text}… і ще рядків: {len(lines) - i}"
        text += line + "\n"
    return text.rstrip()


def send_telegram_digest(results: list[ClassifiedRequest]) -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not (token and chat_id):
        return

    try:
        import requests

        resp = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": build_digest(results),
                "parse_mode": "HTML",
            },
            timeout=15,
        )
        resp.raise_for_status()
        print("Telegram-дайджест відправлено.")
    except Exception as e:
        # Токен — частина адреси, а requests кладе адресу в текст помилки.
        print(f"  ! Telegram пропущено: {type(e).__name__}: {str(e).replace(token, '***')}")
