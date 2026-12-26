"""
Агрегати по класифікованих запитах: markdown-звіт для людей і csv для тих,
хто хоче кинути це в Excel/Sheets.

Приймає list[ClassifiedRequest], а не dict — щоб не тягати рядки-магію
і не отримати KeyError на першому ж перейменованому полі.
"""

import csv
import io
from collections import Counter

from schema import Category, ClassifiedRequest, Priority, ProcessingStatus


def find_contradictions(results: list[ClassifiedRequest]) -> list[tuple[str, str]]:
    """
    Перевірки, які не потребують еталонної розмітки.

    Ручна розмітка (eval_gold.csv) відповідає на питання "чи правильно", але
    вона не масштабується — ніхто не розмічатиме тисячі запитів руками.
    Ці ж правила ловлять помилки з внутрішньої суперечності самого запису,
    тому працюють на будь-якому обсязі й на кожному прогоні.

    Вони не замінюють оцінку якості: суперечності немає ще не означає, що
    класифікація правильна. Але кожне спрацювання — це майже напевно дефект.
    """
    problems = []
    for r in results:
        if r.needs_clarification and not r.clarifying_questions:
            problems.append((r.id, "позначено як розмите, але жодного питання не сформульовано"))

        actionable = r.category not in (Category.OUT_OF_SCOPE, Category.QUESTION_CONSULTATION)
        if actionable and not r.needs_clarification and not r.requested_actions:
            problems.append((r.id, "взято в роботу як зрозумілий запит, але список дій порожній"))

        if r.category is Category.OUT_OF_SCOPE and r.priority is Priority.HIGH:
            problems.append((r.id, "поза скоупом, але високий пріоритет"))

        deadline = r.model_dump(mode="json")["mentioned_deadline"]
        if deadline and r.priority is Priority.LOW:
            problems.append((r.id, f"вказано дедлайн «{deadline}», але пріоритет low"))

        if r.processing_status is ProcessingStatus.OK and not r.short_summary.strip():
            problems.append((r.id, "порожній short_summary"))

    # Дублікати мають бути в одній категорії: якщо два запити просять одне й те
    # саме, а класифіковані по-різному, помиляється або дедуплікація, або
    # класифікація. У будь-якому разі це варто побачити.
    by_id = {r.id: r for r in results}
    seen = set()
    for r in results:
        group = tuple(sorted([r.id, *r.related_request_ids]))
        if len(group) < 2 or group in seen:
            continue
        seen.add(group)
        categories = {by_id[i].category.value for i in group if i in by_id}
        if len(categories) > 1:
            problems.append((", ".join(group), f"визнані дублікатами, але категорії різні: {', '.join(sorted(categories))}"))

    return problems


def _counts(results: list[ClassifiedRequest], key) -> list[tuple[str, int]]:
    counter = Counter(key(r) for r in results)
    return sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))


def build_report(results: list[ClassifiedRequest], source: str = "", dedup_complete: bool = True) -> str:
    """source — рядок про те, хто заповнив поля: яка модель і промпт чи демо-правила."""
    total = len(results)
    lines = [
        "# Звіт по тріажу запитів",
        "",
    ]
    if source:
        lines += [f"> {source}", ""]
    lines += [
        f"Усього запитів: **{total}**",
        "",
        "## За категоріями",
        "",
    ]

    by_category = Counter(r.category.value for r in results)
    # Показуємо всі категорії, включно з нульовими — видно, що нічого не загубилось.
    for cat in Category:
        lines.append(f"- {cat.value}: {by_category.get(cat.value, 0)}")

    lines += ["", "## За пріоритетом", ""]
    by_priority = Counter(r.priority.value for r in results)
    for prio in (Priority.HIGH, Priority.MEDIUM, Priority.LOW):
        lines.append(f"- {prio.value}: {by_priority.get(prio.value, 0)}")

    lines += ["", "## За відділами", ""]
    for dept, count in _counts(results, lambda r: r.model_dump(mode="json")["target_department"] or "не визначено"):
        lines.append(f"- {dept}: {count}")

    unclear = [r for r in results if r.needs_clarification]
    lines += ["", f"## Потребують уточнення ({len(unclear)})", ""]
    if not unclear:
        lines.append("_Немає._")
    for r in unclear:
        lines.append(f"- **{r.id}** — {r.short_summary}")
        for q in r.clarifying_questions:
            lines.append(f"  - {q}")

    urgent = [r for r in results if r.priority is Priority.HIGH]
    lines += ["", f"## Високий пріоритет ({len(urgent)})", ""]
    if not urgent:
        lines.append("_Немає._")
    for r in urgent:
        deadline = r.model_dump(mode="json")["mentioned_deadline"]
        suffix = f" (дедлайн: {deadline})" if deadline else ""
        lines.append(f"- **{r.id}** — {r.short_summary}{suffix}")
        lines.append(f"  - {r.priority_reason}")

    dupes = {
        tuple(sorted([r.id, *r.related_request_ids]))
        for r in results
        if r.related_request_ids
    }
    if dupes or not dedup_complete:
        lines += ["", f"## Схоже на дублікати ({len(dupes)})", ""]
        if not dedup_complete:
            lines += [
                "**Пошук дублікатів не завершено: виклик моделі не вдався.** Частини пар або всіх тут немає. "
                "Запусти ще раз, готові відповіді візьмуться з кешу.",
                "",
            ]
        for group in sorted(dupes):
            sample = next(r for r in results if r.id == group[0])
            lines.append(f"- {', '.join(group)} — {sample.short_summary}")

    failed = [r for r in results if r.processing_status is ProcessingStatus.FALLBACK]
    if failed:
        lines += ["", f"## Помилки обробки ({len(failed)}) — потрібен ручний розбір", ""]
        for r in failed:
            lines.append(f"- **{r.id}** — {r.error}")

    contradictions = find_contradictions(results)
    lines += ["", f"## Автоматичні перевірки ({len(contradictions)})", ""]
    if not contradictions:
        lines.append("_Внутрішніх суперечностей не знайдено._")
    for rid, problem in contradictions:
        lines.append(f"- **{rid}** — {problem}")

    low_conf = [r for r in results if r.confidence < 0.6 and r.processing_status is not ProcessingStatus.FALLBACK]
    if low_conf:
        lines += ["", f"## Низька впевненість моделі ({len(low_conf)})", ""]
        for r in sorted(low_conf, key=lambda r: r.confidence):
            lines.append(f"- **{r.id}** ({r.confidence:.2f}) — {r.short_summary}")

    return "\n".join(lines) + "\n"


CSV_COLUMNS = [
    "id", "channel", "timestamp", "category", "target_department", "priority",
    "mentioned_deadline", "short_summary", "requested_actions",
    "needs_clarification", "confidence", "related_request_ids", "processing_status",
]


def build_csv(results: list[ClassifiedRequest]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_COLUMNS, lineterminator="\n")
    writer.writeheader()
    for r in results:
        data = r.model_dump(mode="json")
        writer.writerow(
            {
                col: "; ".join(data[col]) if isinstance(data[col], list) else data[col]
                for col in CSV_COLUMNS
            }
        )
    return buf.getvalue()
