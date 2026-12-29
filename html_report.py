"""
HTML-звіт: ліворуч повідомлення, праворуч тікет, який з нього вийшов. Один файл без
зовнішніх запитів, інтерфейс українською й англійською.

    python html_report.py site    # сторінка демо: збережений прогін Gemini і складніший набір

Після звичайного прогону main.py кладе такий самий report.html поруч з output.json.
Англійський переклад повідомлень і відповідей для демо зроблено окремо, він лежить
у translations_en.csv. Чого там немає, показуємо мовою оригіналу.
"""

import csv
import json
import shutil
import sys
from collections import Counter
from html import escape
from pathlib import Path

import demo
from evaluate import FIELDS, load_gold, score
from schema import Category, ClassifiedRequest, Department, Priority, ProcessingStatus

HERE = Path(__file__).parent
CATEGORY = {
    Category.AUTOMATION: "automation", Category.INTEGRATION: "integration", Category.REPORT_ANALYTICS: "report",
    Category.BUG_SUPPORT: "bug", Category.QUESTION_CONSULTATION: "question", Category.OUT_OF_SCOPE: "out of scope",
}
DEPARTMENT = {
    Department.MARKETING: "marketing", Department.SALES: "sales", Department.ANALYTICS: "analytics", Department.PM: "PM",
    Department.HR: "HR", Department.SMM: "SMM", Department.CONTENT: "content", Department.FINANCE: "finance",
    Department.SUPPORT_IT: "support, IT", Department.UNKNOWN: "department not named",
}
PRIORITY = {Priority.HIGH: ("терміново", "urgent"), Priority.MEDIUM: ("звичайний пріоритет", "normal priority"), Priority.LOW: ("може зачекати", "can wait")}
SECTION = {Priority.HIGH: ("Терміново", "Urgent"), Priority.MEDIUM: ("Узяти в роботу", "Plan the work"), Priority.LOW: ("Може зачекати", "Can wait")}
FIELD = {"category": ("категорія", "category"), "target_department": ("відділ", "department"),
         "priority": ("пріоритет", "priority"), "needs_clarification": ("чи треба уточнити", "needs a question")}


def two(uk: str, en: str) -> str:
    """Текст двома мовами: зайву ховає CSS за атрибутом data-lang."""
    if uk == en:
        return escape(uk)
    return f'<span lang="uk">{escape(uk)}</span><span lang="en">{escape(en)}</span>'


def _translations() -> dict[str, dict]:
    path = HERE / "translations_en.csv"
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8", newline="") as f:
        return {row["id"]: row for row in csv.DictReader(f)}


def _value(field: str, value) -> str:
    """Значення мітки людськими словами."""
    if field == "category":
        return two(value, CATEGORY[Category(value)])
    if field == "target_department":
        dept = Department(value) if value else Department.UNKNOWN
        return two(dept.value, DEPARTMENT[dept])
    if field == "priority":
        return two(*PRIORITY[Priority(value)])
    return two("так", "yes") if value else two("ні", "no")


def ticket(r: ClassifiedRequest, tr: dict, gold: dict | None) -> str:
    data = r.model_dump(mode="json")
    rules, failed = r.processing_status is ProcessingStatus.DEMO, r.processing_status is ProcessingStatus.FALLBACK
    en = lambda field: tr.get(field) or (tr.get("raw_text") if rules and field in ("short_summary", "requested_actions") else "") or data[field]  # noqa: E731
    lines = lambda uk, other: "".join(f"<li>{two(a, b)}</li>" for a, b in zip(uk, other if len(other) == len(uk) else uk))  # noqa: E731

    wrong = [f for f in FIELDS if gold and gold[f] != data[f]]
    facts = [f'<span class="tag">{_value("category", data["category"])}</span>',
             f'<span class="tag">{_value("target_department", data["target_department"])}</span>']
    if r.mentioned_deadline.strip():
        facts.append(f'<span class="tag">{two("строк", "deadline")}: {two(r.mentioned_deadline.strip(), en("mentioned_deadline"))}</span>')

    body = ""
    if r.clarifying_questions:
        questions = lines(r.clarifying_questions, (tr.get("clarifying_questions") or "").split("|") if tr.get("clarifying_questions") else demo.QUESTIONS_EN if rules else [])
        body += f'<div class="ask"><h4>{two("Спершу уточнити", "Ask first")}</h4><ul>{questions}</ul></div>'
    elif r.requested_actions and not rules:
        body += f'<h4>{two("Що зробити", "To do")}</h4><ul>{lines(r.requested_actions, (tr.get("requested_actions") or "").split("|"))}</ul>'
    if r.related_request_ids:
        links = ", ".join(f'<a href="#{escape(i)}">{escape(i)}</a>' for i in r.related_request_ids)
        body += f'<p class="same">{two("Те саме просять у", "Same request as")} {links}</p>'
    if failed:
        body += f'<p class="wrong">{two("Відповіді немає, розібрати вручну", "No answer, a person has to read it")}: {escape(r.error or "")}</p>'
    if wrong:
        items = "".join(f"<li>{two(*FIELD[f])}: {_value(f, data[f])} → <b>{_value(f, gold[f])}</b></li>" for f in wrong)
        body += f'<div class="wrong"><h4>{two("Не збіглося з міткою", "Differs from the label")}</h4><ul>{items}</ul></div>'
    reason = "" if rules else f'<p class="why">{two(r.priority_reason, en("priority_reason"))}</p>'
    title = "" if rules else f"<h3>{two(r.short_summary, en('short_summary'))}</h3>"
    original = f'<details><summary>{two("Оригінал", "Original in Ukrainian")}</summary><p lang="uk">{escape(r.raw_text)}</p></details>' if tr.get("raw_text") not in (None, "", r.raw_text) else ""

    return f'''<article class="item" id="{escape(r.id)}" data-priority="{r.priority.value}" data-ask="{int(r.needs_clarification)}"
 data-same="{int(bool(r.related_request_ids))}" data-wrong="{int(bool(wrong))}" data-department="{escape(data["target_department"] or "")}">
<div class="message"><p class="from">{escape(r.id)} · {escape(r.channel)} · <time>{escape(r.timestamp)}</time></p>
<blockquote>{two(r.raw_text, tr.get("raw_text") or r.raw_text)}</blockquote><div class="for-en">{original}</div></div>
<div class="ticket"><p class="priority {r.priority.value}">{two(*PRIORITY[r.priority])}</p>{title}<p class="tags">{"".join(facts)}</p>{body}{reason}</div>
</article>'''


def one_set(key: str, name: tuple, note: tuple, results: list[ClassifiedRequest], gold: dict | None) -> str:
    """Один прогін: лічильники, які водночас є фільтрами, і повідомлення від термінових до тих, що зачекають."""
    tr = _translations()
    count = lambda test: sum(1 for r in results if test(r))  # noqa: E731
    wrong = count(lambda r: gold and any(gold[r.id][f] != r.model_dump(mode="json")[f] for f in FIELDS))
    filters = [("all", "", len(results), "усі", "all"),
               ("priority", "high", count(lambda r: r.priority is Priority.HIGH), "терміново", "urgent"),
               ("ask", "1", count(lambda r: r.needs_clarification), "спершу уточнити", "ask first"),
               ("same", "1", count(lambda r: r.related_request_ids), "повторюються", "repeated")]
    if wrong:
        filters.append(("wrong", "1", wrong, "не як у мітці", "unlike the label"))
    buttons = "".join(
        f'<button data-by="{by}" data-value="{value}" aria-pressed="{str(by == "all").lower()}"{" disabled" if not n else ""}><b>{n}</b> {two(uk, en)}</button>'
        for by, value, n, uk, en in filters)
    departments = Counter(r.model_dump(mode="json")["target_department"] or "" for r in results)
    options = "".join(
        f'<option value="{escape(d) or "-"}" data-uk="{escape(d or "не визначено")} ({n})" data-en="{escape(DEPARTMENT[Department(d) if d else Department.UNKNOWN])} ({n})">{escape(d)}</option>'
        for d, n in departments.most_common())
    sections = ""
    for priority, title in SECTION.items():
        items = [ticket(r, tr.get(r.id, {}), gold and gold[r.id]) for r in results if r.priority is priority]
        if items:
            sections += f'<section class="{priority.value}"><h2>{two(*title)}</h2>{"".join(items)}</section>'
    return f'''<div class="set" id="{key}" data-name="{escape(name[0])}">
<p class="note">{two(*note)}</p>
<div class="filters" role="group" aria-label="Filter">{buttons}
<label>{two("Відділ", "Department")} <select><option value="" data-uk="усі" data-en="all">all</option>{options}</select></label></div>
<div class="columns" aria-hidden="true"><span>{two("Що написали", "What people wrote")}</span><span>{two("Що з цього вийшло", "What came out")}</span></div>
{sections}<p class="nothing" hidden>{two("За цим фільтром нічого немає.", "Nothing matches this filter.")}</p></div>'''


def page(sets: list[tuple], quality: str = "", site: bool = False) -> str:
    """sets: (ключ, назва, пояснення, результати, мітки)."""
    tabs = ""
    if len(sets) > 1:
        tabs = '<div class="tabs" role="group" aria-label="Set">' + "".join(
            f'<button data-set="{key}" aria-pressed="{str(i == 0).lower()}">{two(*name)}</button>' for i, (key, name, *_) in enumerate(sets)) + "</div>"
    parts = {
        "TABS": tabs,
        "SETS": "".join(one_set(*s) for s in sets),
        "QUALITY": quality,
        "FONT": '@font-face { font-family: "Golos Text"; src: url(golos-text.woff2) format("woff2"); font-weight: 400 900; font-display: swap; }' if site else "",
    }
    html = (HERE / "report_page.html").read_text(encoding="utf-8")
    for key, value in parts.items():
        html = html.replace("{{" + key + "}}", value)
    return html


def quality_table(columns: list[tuple]) -> str:
    """columns: (назва, збіги за полями, скільки всього)."""
    head = "".join(f"<th scope='col'>{two(*name)}</th>" for name, *_ in columns)
    rows = "".join(
        f"<tr><th scope='row'>{two(*FIELD[f])}</th>" + "".join(f"<td>{hits[f]}/{total}</td>" for _, hits, total in columns) + "</tr>"
        for f in FIELDS)
    return f"<div class='table' tabindex='0' role='region' aria-label='Quality'><table><thead><tr><th></th>{head}</tr></thead><tbody>{rows}</tbody></table></div>"


def build_site(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    read = lambda name: [ClassifiedRequest.model_validate(r) for r in json.loads((HERE / name).read_text(encoding="utf-8"))]  # noqa: E731
    model = read("output/output.json")
    from main import load_requests  # тут, бо main.py імпортує цей файл
    known, hard = load_requests(HERE / "input_requests.csv"), load_requests(HERE / "hard_requests.csv")
    rules = {"known": [demo.classify(r) for r in known], "hard": [demo.classify(r) for r in hard]}
    from llm_client import apply_duplicate_groups
    apply_duplicate_groups(rules["hard"], demo.duplicate_groups(rules["hard"]))
    gold, hard_gold = load_gold(HERE / "eval_gold.csv"), load_gold(HERE / "hard_gold.csv")

    dump = lambda results: {r.id: r.model_dump(mode="json") for r in results}  # noqa: E731
    known_n, hard_n = len(known), len(hard)
    quality = (
        f"<h2>{two('Наскільки це правильно', 'How good is it')}</h2>"
        + quality_table([
            (("Gemini, перший набір", "Gemini, first set"), score(gold, dump(model))[0], known_n),
            (("Правила, перший набір", "Keyword rules, first set"), score(gold, dump(rules["known"]))[0], known_n),
            (("Правила, складніший набір", "Keyword rules, harder set"), score(hard_gold, dump(rules["hard"]))[0], hard_n),
        ])
        + f"<p>{two('Скільки відповідей збіглося з мітками, поставленими вручну. Правила написано під повідомлення першого набору, тому там вони майже не поступаються моделі. Складніший набір навмисно без знайомих слів: іронія, кілька прохань в одному, спокійне «горить» і термінове без жодного такого слова. Мітки до нього записано до першого запуску. Модель на ньому ще не запускали: для цього потрібен ключ.', 'How many answers match the labels written by hand. The rules were written for the messages of the first set, so there they are almost as good as the model. The harder set avoids familiar words on purpose: irony, several requests in one, a calm “everything is on fire” and urgent things without a single urgent word. Its labels were written before the first run. The model has not been run on it yet, that needs a key.')}</p>"
    )
    sets = [
        ("first", ("18 повідомлень, Gemini", "18 messages, Gemini"),
         ("Збережений прогін Gemini з 1 серпня 2026 року. Повідомлення з тестового завдання.", "A saved Gemini run from 1 August 2026. The messages come from the test assignment."), model, gold),
        ("harder", ("20 складніших, правила", "20 harder ones, keyword rules"),
         ("Те саме завдання без моделі: прості правила за ключовими словами. Видно, де вони помиляються.", "The same task without a model: simple keyword rules. You can see where they fail."), rules["hard"], hard_gold),
    ]
    (out / "index.html").write_text(page(sets, quality, site=True), encoding="utf-8")
    shutil.copy(HERE / "assets/golos-text.woff2", out)
    print(f"Готово: {out.as_posix()}/index.html")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    build_site(Path(sys.argv[1] if len(sys.argv) > 1 else "site"))
