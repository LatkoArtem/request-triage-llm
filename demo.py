"""
Демо без ключа: замість Gemini поля заповнюють прості правила за ключовими словами.

    python main.py --demo

Це не модель і не оцінка моделі. Правила написано під input_requests.csv,
щоб без ключа було видно весь шлях від CSV до звіту. Кожен запис має
processing_status "demo", а звіт починається з позначки про демо.

confidence тут теж умовна: 0.9, якщо спрацювало правило категорії, 0.3, якщо жодне.
"""

import re

from schema import (
    Category,
    ClassifiedRequest,
    Department,
    Language,
    Priority,
    ProcessingStatus,
)

# Перше правило, що спрацювало, перемагає, тому порядок має значення.
# \b на початку слова обов'язковий: інакше "бот" знаходиться в "робота", а без \b у кінці "баг" — у "багато".
CATEGORY_RULES = [
    (Category.BUG_SUPPORT, r"\b(злама\w*|не працює|полагод\w*|баг|баги|бага|помилк\w*|broken|bug)\b"),
    (Category.OUT_OF_SCOPE, r"\b(дякую|дякуємо|thanks|закупити|закупівл\w*|купити)\b"),
    (Category.INTEGRATION, r"\b(інтеграці\w*|інтегрува\w*|integration)\b"),
    (Category.QUESTION_CONSULTATION, r"\b(чи можна взагалі|теоретичн\w*|ваша думка|порадьте)\b"),
    (Category.AUTOMATION, r"\b(автоматиз\w*|автоматичн\w*|бот|бота|інструмент\w*|service)\b"),
    (Category.REPORT_ANALYTICS, r"\b(звіт\w*|дашборд\w*|вивантаж\w*|таблиц\w*|табличк\w*|report|dashboard)\b"),
]

DEPARTMENT_RULES = [
    (Department.MARKETING, r"\b(google ads|маркетинг\w*|реклам\w*|згад\w+ про)\b"),
    (Department.SALES, r"\b(продаж\w*|угод\w*|sales)\b"),
    (Department.HR, r"\b(hr|резюме|вакансі\w*)\b"),
    (Department.SMM, r"\bsmm\b"),
    (Department.CONTENT, r"\b(контент\w*|блоз\w*|статей|статт\w*)\b"),
    (Department.FINANCE, r"\b(бухгалтері\w*|інвойс\w*|рахунк\w*|контрагент\w*)\b"),
    (Department.ANALYTICS, r"\b(аналітик\w*|analytics|bigquery)\b"),
    (Department.SUPPORT_IT, r"\b(support|підтримк\w*|баз\w* знань)\b"),
    (Department.PM, r"\b(pm|проджект\w*)\b"),
]

HIGH = r"\b(горить|терміново|asap|сьогодні|завтра|злама\w*)\b"
LOW = r"\b(не горить|дякую|теоретичн\w*|просто цікаво|просто хочу зрозуміти|закупити)\b"
DEADLINE = r"\b(сьогодні до вечора|до кінця (?:дня|тижня|місяця)|до (?:понеділка|вівторка|середи|четверга|п'ятниці)|сьогодні|завтра)\b"
SAME_TASK = r"\b(той самий|та сама|те саме|the same)\b"

QUESTIONS = [
    "Яку задачу або процес це має закрити?",
    "Звідки брати дані і куди має потрапити результат?",
]
QUESTIONS_EN = ["Which task or process should it cover?", "Where does the data come from and where should the result go?"]  # для html_report.py


def reason_en(reason: str) -> str:
    """Те саме пояснення пріоритету англійською, для html_report.py. Слово лишається таким, як у тексті."""
    word = re.search("«(.*)»", reason)
    return f"Demo rule: the text has “{word.group(1)}”." if word else (
        "Demo rule: the message is too short." if "короткий" in reason else "Demo rule: no words about urgency.")


def _find(pattern: str, text: str) -> str:
    match = re.search(pattern, text, re.IGNORECASE)
    return match.group(0) if match else ""


def _first(rules: list, text: str, default):
    return next((value for value, pattern in rules if _find(pattern, text)), default)


def _language(text: str) -> Language:
    cyrillic, latin = len(re.findall(r"[а-яіїєґ]", text, re.I)), len(re.findall(r"[a-z]", text, re.I))
    if min(cyrillic, latin) > 0.1 * (cyrillic + latin) and re.search(r"\b(the|we|need|and)\b", text, re.I):
        return Language.MIXED
    return Language.UK if cyrillic >= latin else Language.EN


def _priority(text: str) -> tuple[Priority, str]:
    if word := _find(LOW, text):
        return Priority.LOW, word
    if word := _find(HIGH, text):
        return Priority.HIGH, word
    return Priority.MEDIUM, ""


def classify(row: dict) -> ClassifiedRequest:
    raw = row.get("raw_text") or ""
    text = " ".join(raw.split())
    category = _first(CATEGORY_RULES, text, None)
    out_of_scope = category is Category.OUT_OF_SCOPE
    # Чотири слова на кшталт "нам би табличку якусь" не сказали, що саме робити.
    vague = not out_of_scope and len(text.split()) < 5
    priority, word = _priority(text)
    if vague and not word:
        priority = Priority.LOW
    asks = category not in (None, Category.OUT_OF_SCOPE, Category.QUESTION_CONSULTATION)
    summary = text if len(text) <= 120 else text[:119].rstrip() + "…"

    return ClassifiedRequest(
        id=row["id"],
        channel=row.get("channel", ""),
        timestamp=row.get("timestamp", ""),
        raw_text=raw,
        language=_language(text),
        short_summary=summary or "[порожнє повідомлення]",
        category=category or Category.QUESTION_CONSULTATION,
        target_department=_first(DEPARTMENT_RULES, text, Department.UNKNOWN),
        requested_actions=[summary] if asks else [],
        mentioned_deadline=_find(DEADLINE, text),
        priority=priority,
        priority_reason=f"Правило демо: у тексті є «{word}»." if word
        else "Правило демо: запит надто короткий." if vague
        else "Правило демо: слів про терміновість немає.",
        needs_clarification=vague,
        clarifying_questions=QUESTIONS if vague else [],
        confidence=0.9 if category else 0.3,
        processing_status=ProcessingStatus.DEMO,
    )


def duplicate_groups(results: list[ClassifiedRequest]) -> list[list[str]]:
    """Запит зі словами "той самий" іде в пару з найближчим попереднім, де є ті самі назви латиницею."""
    names = [set(re.findall(r"[a-z]{3,}", r.raw_text.lower())) for r in results]
    groups = []
    for i, r in enumerate(results):
        if not _find(SAME_TASK, r.raw_text):
            continue
        pair = next((j for j in reversed(range(i)) if len(names[i] & names[j]) >= 2), None)
        if pair is not None:
            groups.append([results[pair].id, r.id])
    return groups
