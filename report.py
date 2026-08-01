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


def _counts(results: list[ClassifiedRequest], key) -> list[tuple[str, int]]:
    counter = Counter(key(r) for r in results)
    return sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))


def build_report(results: list[ClassifiedRequest]) -> str:
    total = len(results)
    lines = [
        "# Звіт по тріажу запитів",
        "",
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
    if dupes:
        lines += ["", f"## Схоже на дублікати ({len(dupes)})", ""]
        for group in sorted(dupes):
            sample = next(r for r in results if r.id == group[0])
            lines.append(f"- {', '.join(group)} — {sample.short_summary}")

    failed = [r for r in results if r.processing_status is ProcessingStatus.FALLBACK]
    if failed:
        lines += ["", f"## Помилки обробки ({len(failed)}) — потрібен ручний розбір", ""]
        for r in failed:
            lines.append(f"- **{r.id}** — {r.error}")

    low_conf = [r for r in results if r.confidence < 0.6 and r.processing_status is ProcessingStatus.OK]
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
