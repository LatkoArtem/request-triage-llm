"""
HTML-звіт як робоче місце служби підтримки: черга звернень, а поруч відкрите звернення:
що людина написала і що з цього зрозуміла програма. Один файл без зовнішніх запитів,
інтерфейс українською й англійською. Без JavaScript це звичайний список із посиланнями.

На сторінці демо є ще місце для власного повідомлення. Його розбирають ті самі правила
з demo.py просто в браузері: вирази йдуть у сторінку звідси, див. browser_rules().

    python html_report.py site    # сторінка демо: збережений прогін Gemini і складніший набір

Після звичайного прогону main.py кладе такий самий report.html поруч з output.json.
Англійський переклад повідомлень і відповідей для демо зроблено окремо, він лежить
у translations_en.csv. Чого там немає, показуємо мовою оригіналу.
"""

import csv
import json
import re
import sys
from base64 import b64encode
from collections import Counter
from datetime import datetime
from html import escape
from pathlib import Path
from urllib.parse import quote

import demo
from evaluate import FIELDS, load_gold, score
from schema import Category, ClassifiedRequest, Department, Language, Priority, ProcessingStatus

HERE = Path(__file__).parent
CATEGORY = {
    Category.AUTOMATION: "Automation", Category.INTEGRATION: "Integration", Category.REPORT_ANALYTICS: "Report",
    Category.BUG_SUPPORT: "Bug", Category.QUESTION_CONSULTATION: "Question", Category.OUT_OF_SCOPE: "Out of scope",
}
DEPARTMENT = {
    Department.MARKETING: "Marketing", Department.SALES: "Sales", Department.ANALYTICS: "Analytics", Department.PM: "PM",
    Department.HR: "HR", Department.SMM: "SMM", Department.CONTENT: "Content", Department.FINANCE: "Finance",
    Department.SUPPORT_IT: "Support", Department.UNKNOWN: "Unknown",
}
PRIORITY = {Priority.HIGH: ("Терміново", "Urgent"), Priority.MEDIUM: ("Звичайний", "Normal"), Priority.LOW: ("Низький", "Low")}
FIELD = {"category": ("Категорія", "Category"), "target_department": ("Відділ", "Department"),
         "priority": ("Пріоритет", "Priority"), "needs_clarification": ("Спершу уточнити", "Ask first")}
NOT_NAMED = ("Не названо", "Not named")
CHANNEL_ICON = {"slack": "hash", "telegram": "plane", "email": "mail"}
MONTHS_UK = "січ лют бер кві тра чер лип сер вер жов лис гру".split()
FONT = [("latin", "U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+0304,U+0308,U+0329,U+2000-206F,U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,U+FEFF,U+FFFD"),
        ("cyrillic", "U+0301,U+0400-045F,U+0490-0491,U+04B0-04B1,U+2116")]


def two(uk: str, en: str) -> str:
    """Текст двома мовами: зайву ховає CSS за атрибутом data-lang."""
    if uk == en:
        return escape(uk)
    return f'<span lang="uk">{escape(uk)}</span><span lang="en">{escape(en)}</span>'


def label(uk: str, en: str) -> str:
    """Те саме для підпису, у який не вкласти розмітки: мову міняє скрипт сторінки."""
    return f'aria-label="{escape(en)}" data-uk="{escape(uk)}" data-en="{escape(en)}"'


def icon(name: str) -> str:
    return f'<svg class="icon" aria-hidden="true"><use href="#i-{name}"/></svg>'


def when(raw: str, year: bool = False) -> str:
    """Час із CSV словами. Стовпець необов'язковий і довільний, тож незрозуміле лишаємо як є."""
    try:
        t = datetime.fromisoformat(raw.strip())
    except ValueError:
        return f"<time>{escape(raw)}</time>"
    tail = (f" {t.year}," if year else "") + (f" {t:%H:%M}" if ":" in raw else "")
    return f'<time datetime="{t.isoformat()}">{two(f"{t.day} {MONTHS_UK[t.month - 1]}", f"{t.day} {t:%b}")}{tail.rstrip(",")}</time>'


def _translations() -> dict[tuple[str, str], dict]:
    """Ключ: id разом із текстом, бо REQ-001 у чужому файлі вже інше повідомлення."""
    rows = lambda name: csv.DictReader((HERE / name).read_text(encoding="utf-8-sig").splitlines(keepends=True))  # noqa: E731
    english = {row["id"]: row for row in rows("translations_en.csv")}
    return {(r["id"], r["raw_text"]): english[r["id"]] for name in ("input_requests.csv", "hard_requests.csv") for r in rows(name)}


ODD_DUE = f'<small class="odd">{two("Перевірка: строк не пасує до низького пріоритету", "Check: a due date does not fit a low priority")}</small>'


def _names(field: str, value) -> tuple[str, str]:
    """Значення людськими словами. З «питання/консультація» досить першого слова: рядок черги вузький."""
    short = lambda name: name[:1].upper() + name[1:].split("/")[0]  # noqa: E731
    if field == "category":
        return short(value), CATEGORY[Category(value)]
    if field == "target_department":
        dept = Department(value) if value else Department.UNKNOWN
        return short(dept.value), DEPARTMENT[dept]
    if field == "priority":
        return PRIORITY[Priority(value)]
    return ("Так", "Yes") if value else ("Ні", "No")


def _value(field: str, value) -> str:
    return two(*_names(field, value))


def _tag(field: str, value, default: bool = False) -> str:
    """default: правило не спрацювало, значення типове. Така мітка пунктирна."""
    return f'<span class="tag {value if field == "priority" else "category"}{" default" if default else ""}">{_value(field, value)}</span>'


def _cell(field: str, value, default: bool = False) -> str:
    """Те саме для картки: тут є місце сказати, що значення типове."""
    if field not in ("priority", "category"):
        return _value(field, value)
    why = two("правило не спрацювало, взято типову", "no rule matched, this is the default")
    return _tag(field, value, default) + (f'<small>{why}</small>' if default else "")


def browser_rules() -> str:
    """Правила з demo.py і готові клітинки картки для скрипта сторінки. Другої копії в ньому немає."""
    pairs = lambda rules: [[value.value, pattern] for value, pattern in rules]  # noqa: E731
    default = demo.classify({"id": "", "raw_text": ""}).category.value
    data = {
        "rules": {"category": pairs(demo.CATEGORY_RULES), "target_department": pairs(demo.DEPARTMENT_RULES),
                  "priority": pairs(demo.PRIORITY_RULES), "mentioned_deadline": [["", demo.DEADLINE]]},
        "enough_words": demo.ENOUGH_WORDS, "never_vague": Category.OUT_OF_SCOPE.value,
        "reasons": demo.REASONS, "meaning": demo.MEANING,
        "cells": {
            "priority": {p.value: _cell("priority", p.value) for p in Priority},
            "category": {c.value: _cell("category", c.value) for c in Category} | {"": _cell("category", default, True)},
            "target_department": {d.value: _cell("target_department", d.value) for d in Department} | {"": _cell("target_department", None)},
            "needs_clarification": {"true": _cell("needs_clarification", True), "false": _cell("needs_clarification", False)},
            "mentioned_deadline": {"": two(*NOT_NAMED), "odd": ODD_DUE},
        },
    }
    return json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")  # «</script>» у даних не закриє скрипт


class Ticket:
    """Одне звернення двічі: рядок черги і відкрита картка."""

    def __init__(self, r: ClassifiedRequest, tr: dict, gold: dict | None):
        self.r, self.tr, self.gold, self.data = r, tr, gold, r.model_dump(mode="json")
        self.rules = r.processing_status is ProcessingStatus.DEMO
        self.default = self.rules and r.confidence < 0.5  # 0.3 у demo.py: жодне правило категорії не спрацювало
        self.wrong = [f for f in FIELDS if gold and gold[f] != self.data[f]]
        # Правила не пишуть теми, у них це початок самого повідомлення
        self.subject = two(*(x if x.endswith("..") else x.removesuffix(".") for x in (r.short_summary, self.en("short_summary"))))
        self.link = "#" + quote(r.id)
        self.channel = icon(CHANNEL_ICON.get(r.channel.lower(), "chat")) + escape(r.channel) if r.channel.strip() else ""  # стовпець необов'язковий

    def en(self, field: str) -> str:
        translated = self.tr.get("raw_text") or self.r.raw_text
        if self.rules and field == "short_summary":
            return (translated if translated != self.r.raw_text else self.data[field]) if translated.strip() else "[empty message]"
        if self.rules and field == "priority_reason":
            reason = demo.reason_en(self.data[field])
            return reason if translated == self.r.raw_text else reason.replace("in the text", "in the original")
        return self.tr.get(field) or self.data[field] or ""

    def lines(self, field: str) -> str:
        uk = self.data[field]
        other = demo.QUESTIONS_EN if self.rules else (self.tr.get(field) or "").split("|")
        return "".join(f"<li>{two(a, b)}</li>" for a, b in zip(uk, other if len(other) == len(uk) else uk))

    def row(self, first: bool) -> str:
        r, data = self.r, self.data
        due = r.mentioned_deadline.strip()
        flags = f'<span class="flag ask">{icon("ask")}{two("Спершу уточнити", "Ask first")}</span> ' if r.needs_clarification else ""
        if r.related_request_ids:
            flags += f'<span class="flag">{icon("same")}{two("Повтор", "Repeated")}</span> '
        if self.wrong:
            n = len(self.wrong)
            flags += f'<span class="flag bad">{icon("differs")}{two(f"помилок: {n} з {len(FIELDS)}", f"{n} of {len(FIELDS)} wrong")}</span>'
        return f"""<li data-priority="{r.priority.value}" data-ask="{int(r.needs_clarification)}" data-same="{int(bool(r.related_request_ids))}"
 data-wrong="{int(bool(self.wrong))}" data-department="{escape(data["target_department"] or "")}">
<a class="row" href="{self.link}"{' aria-current="true"' if first else ""}>
<span class="level">{_tag("priority", data["priority"])}</span>
<span class="subject">{self.subject}</span>
<span class="about">{_tag("category", data["category"], self.default)} {f'<span class="from">{self.channel}</span> ' if self.channel else ""}{flags}</span>
<span class="department">{_value("target_department", data["target_department"])}</span>
<span class="due">{icon("clock") + "<span>" + two(due, self.en("mentioned_deadline")) + "</span>" if due else ""}</span>
{when(r.timestamp)}
</a></li>"""

    def card(self, subjects: dict[str, str], first: bool) -> str:
        r, data, tr = self.r, self.data, self.tr
        original = "Original in Ukrainian" if r.language is Language.UK else "Original"
        original = f'<details class="for-en"><summary>{icon("down")}{two("Оригінал", original)}</summary><p lang="uk">{escape(r.raw_text)}</p></details>' if tr.get("raw_text") not in (None, "", r.raw_text) else ""
        source = f'<p class="from">{self.channel} {when(r.timestamp, year=True)}</p>' if self.channel or r.timestamp else ""
        body = "" if self.rules else f'<p class="summary">{self.subject}</p>'
        if r.processing_status is ProcessingStatus.FALLBACK:
            body += f'<p class="note bad">{two("Відповіді немає, розібрати вручну", "No answer, a person has to read it")}: {escape(r.error or "")}</p>'
        if r.clarifying_questions:
            body += f"""<div class="note ask"><h4>{icon("ask")}{two("Спершу уточнити", "Ask first")}</h4>
<ul>{self.lines("clarifying_questions")}</ul>
<button class="copy" type="button">{two("Скопіювати запитання", "Copy the questions")}</button></div>"""
        if r.requested_actions and not self.rules:  # правила лише повторюють тут текст повідомлення
            body += f'<h4>{two("Що зробити", "To do")}</h4><ul class="todo">{self.lines("requested_actions")}</ul>'
        if r.related_request_ids:
            links = "".join(f'<li><a href="#{quote(i)}">{escape(i)}</a> {subjects.get(i, "")}</li>' for i in r.related_request_ids)
            body += f'<h4>{two("Те саме просять у", "Same request as")}</h4><ul class="same">{links}</ul>'
        return f"""<article class="ticket{" current" if first else ""}{" by-rules" if self.rules else ""}" id="{escape(r.id)}">
<h2>{escape(r.id)}</h2>
<div class="letter">{source}
<blockquote>{two(r.raw_text, tr.get("raw_text") or r.raw_text)}</blockquote>{original}</div>
<h3>{two("Що зрозуміли правила за словами", "What the keyword rules understood") if self.rules else two("Що зрозумів Gemini", "What Gemini understood")}</h3>
{body}{self.fields()}
<h4>{two("Чому такий пріоритет", "Why this priority")}</h4><p class="why">{two(r.priority_reason, self.en("priority_reason"))}</p>
</article>"""

    def fields(self) -> str:
        """Поля звернення, а поруч правильна відповідь, якщо вона є."""
        order = ["priority", "category", "target_department", "needs_clarification"]
        rows = ""
        for f in order:
            check = ""
            if self.gold:
                right = f"<b>{_value(f, self.gold[f])}</b>" if f in self.wrong else two("так само", "same")
                check = f'<td><span class="check">{icon("differs" if f in self.wrong else "check")}{right}</span></td>'
            rows += (f'<tr{" class=wrong" if f in self.wrong else ""}><th scope="row">{two(*FIELD[f])}</th>'
                     f'<td data-field="{f}">{_cell(f, self.data[f], self.default and f == "category")}</td>{check}</tr>')
        due = self.r.mentioned_deadline.strip()
        value = two(due, self.en("mentioned_deadline")) if due else two(*NOT_NAMED)
        if due and self.r.priority is Priority.LOW:  # та сама перевірка, що в report.py
            value += ODD_DUE
        rows += f'<tr><th scope="row">{two("Строк", "Due")}</th><td data-field="mentioned_deadline">{value}</td>{"<td>" + two("не звіряли", "not checked") + "</td>" if self.gold else ""}</tr>'
        head, verdict = "", ""
        if self.gold:
            n, of = len(self.wrong), len(order)
            head = f'<thead><tr><td></td><th scope="col">{two("Відповідь", "Answer")}</th><th scope="col">{two("Як правильно", "Correct")}</th></tr></thead>'
            verdict = (f'<p class="verdict bad">{icon("differs")}{two(f"Неправильно: {n} з {of} полів", f"{n} of {of} fields {"is" if n == 1 else "are"} wrong")}</p>'
                       if n else f'<p class="verdict">{icon("check")}{two(f"Усі {of} поля правильні", f"All {of} fields are right")}</p>')
        return f'{verdict}<table class="fields">{head}<tbody>{rows}</tbody></table>'


def one_set(key: str, note: tuple, results: list[ClassifiedRequest], gold: dict | None, first: bool, saved: bool) -> str:
    """Один прогін: подання з лічильниками, черга від термінових до низьких і картки звернень."""
    order, known = list(PRIORITY), _translations()
    tickets = []
    for r in sorted(results, key=lambda r: order.index(r.priority)):
        tr = known.get((r.id, r.raw_text), {})
        # Відповіді перекладено для збереженого прогону і для правил: новий прогін моделі відповість іншими словами
        fixed = saved or r.processing_status is ProcessingStatus.DEMO
        tickets.append(Ticket(r, tr if fixed else {"raw_text": tr.get("raw_text")}, gold and gold[r.id]))
    subjects = {t.r.id: t.subject for t in tickets}
    count = lambda test: sum(1 for t in tickets if test(t))  # noqa: E731
    views = [("all", "", len(tickets), two("Усі", "All")),
             ("priority", "high", count(lambda t: t.r.priority is Priority.HIGH), two("Терміново", "Urgent")),
             ("ask", "1", count(lambda t: t.r.needs_clarification), two("Спершу уточнити", "Ask first")),
             ("same", "1", count(lambda t: t.r.related_request_ids), two("Повторюються", "Repeated"))]
    if gold:
        views.append(("wrong", "1", count(lambda t: t.wrong), two("З помилками", "Mistakes")))
    button = lambda by, value, n, name: (  # noqa: E731
        f'<button type="button" data-by="{by}" data-value="{escape(value)}" aria-pressed="{str(by == "all").lower()}"{"" if n else " disabled"}>'
        f'<span class="name">{name}</span> <span class="count">{n}</span></button>')
    turn = lambda by, uk, en: f'<button type="button" class="turn" data-turn="{by}" tabindex="-1" hidden {label(uk, en)}>{icon("back")}</button>'  # noqa: E731
    departments = Counter(t.data["target_department"] or "" for t in tickets)
    departments = sorted(departments.items(), key=lambda x: (not x[0], -x[1]))
    names = {d: _names("target_department", d) for d, _ in departments}
    option = lambda value, uk, en: f'<option value="{escape(value)}" {label(uk, en)}>{escape(en)}</option>'  # noqa: E731
    column = lambda uk, en: f"<span>{two(uk, en)}</span>"  # noqa: E731
    return f"""<div class="set{" current" if first else ""}" id="{key}">
<nav class="views" {label("Подання", "Views")}>
{turn(-1, "Попередні подання", "Previous views")}<div class="strip"><h2>{two("Подання", "Views")}</h2>{"".join(button(*v) for v in views)}</div>{turn(1, "Ще подання", "More views")}
<div class="departments"><h2>{two("Відділи", "Departments")}</h2>{"".join(button("department", d, n, two(*names[d])) for d, n in departments)}</div>
<div class="choose"><select {label("Відділ", "Department")}>{option("all", "Відділ: усі", "Department: all")}{"".join(option(d, *(f"{name} {n}" for name in names[d])) for d, n in departments)}</select>{icon("down")}</div></nav>
<section class="queue">
<div class="head"><p><strong class="title">{views[0][3]}</strong> <span class="count">{len(tickets)}</span></p>
<p class="keys"><kbd>↓</kbd> <kbd>↑</kbd> {two("або", "or")} <kbd>J</kbd> <kbd>K</kbd>{two(": гортати", " to move")}</p><p class="about-set">{two(*note)}</p></div>
<div class="columns" aria-hidden="true">{column("Пріоритет", "Priority")}{column("Звернення", "Request")}{column("Відділ", "Department")}{column("Строк", "Due")}{column("Надійшло", "Received")}</div>
<ol>{"".join(t.row(i == 0) for i, t in enumerate(tickets))}</ol></section>
<section class="open-request" {label("Відкрите звернення", "Open request")}>
<div class="bar"><a class="back" href="#{key}">{icon("back")}{two("Черга", "Queue")}</a><strong class="now">{escape(tickets[0].r.id)}</strong>
<span class="position">1 / {len(tickets)}</span><button type="button" class="step" data-step="-1" disabled {label("Попереднє звернення", "Previous request")}>{icon("up")}</button><button type="button" class="step" data-step="1" {label("Наступне звернення", "Next request")}>{icon("down")}</button></div>
<div class="scroll" tabindex="0" role="region" {label("Звернення", "Request")}>{"".join(t.card(subjects, i == 0) for i, t in enumerate(tickets))}</div></section></div>"""


def own_message(hits: int, total: int) -> str:
    """Місце для власного повідомлення. Картка та сама, її порожні клітинки заповнює скрипт сторінки."""
    card = Ticket(demo.classify({"id": "own-card", "raw_text": ""}), {}, None).card({}, False)
    examples = [
        ("Зламався експорт рахунків, треба терміново", "The sales dashboard is broken, please fix it asap"),
        ("дякую за бота, тільки він з учорашнього вечора мовчить", "thanks for the bot, only it has been silent since last night"),
        ("Подивіться, будь ласка, чому цифри знову не сходяться", "Could you check why the numbers do not add up again?"),
    ]
    buttons = "".join(f'<li><button type="button">{two(*e)}</button></li>' for e in examples)
    return f"""<section class="own" id="own">
<div class="form"><h2>{two("Своє повідомлення", "Your message")}</h2>
<p>{two(f"Його розберуть правила за словами, просто в браузері. Це не модель: на складнішому наборі вони вгадали {hits} категорії з {total}.", f"Keyword rules will read it, right in your browser. They are not the model: on the harder set they got only {hits} of {total} categories right.")}
<span class="for-en" lang="en">Most of their words are Ukrainian; in English try “bug”, “report” or “asap”.</span></p>
<textarea rows="5" spellcheck="false" {label("Напишіть або вставте повідомлення", "Write or paste a message")}></textarea>
<p class="heard" role="status"></p></div>
<div class="result scroll" tabindex="0" role="region" {label("Розібране повідомлення", "The message as a ticket")}>
<p class="empty">{icon("queue")}{two("Тут з’явиться картка звернення", "The ticket will appear here")}</p>{card}</div>
<div class="more"><h3>{two("Приклади", "Examples")}</h3><ul class="examples">{buttons}</ul>
<h3>{two("Щоб відповіла модель", "To get an answer from the model")}</h3>
<p>{two("Потрібні Python і свій ключ Gemini у файлі .env. Повідомлення покладіть у CSV зі стовпцями id і raw_text:", "You need Python and your own Gemini key in the file .env. Put the messages in a CSV with the columns id and raw_text:")}</p>
<pre><code>python main.py --input my.csv</code></pre>
<p><a href="https://github.com/LatkoArtem/request-triage-llm#run-it">{two("Усі кроки в README", "All the steps, in the README")}</a></p></div>
</section>"""


def page(sets: list[tuple], quality: str = "", own: str = "", saved: bool = False) -> str:
    """
    sets: (ключ, назва, пояснення, результати, правильні відповіді). saved: це прогін, відповіді якого перекладено.
    Частина назви в дужках [ ] на телефоні не показується.
    """
    tabs = ""
    if len(sets) > 1:
        names = [(key, name) for key, name, *_ in sets] + ([("own", ("Своє[ повідомлення]", "Your message"))] if own else [])
        tabs = f'<nav class="tabs" {label("Набір повідомлень", "Set of messages")}>' + "".join(
            f'<a href="#{key}"{" aria-current=true" if i == 0 else ""}>{two(*name).replace("[", "<span class=wide>").replace("]", "</span>")}</a>' for i, (key, name) in enumerate(names)) + "</nav>"
    font = lambda subset, weight: b64encode((HERE / f"fonts/fira-sans-{subset}-{weight}-normal.woff2").read_bytes()).decode()  # noqa: E731
    parts = {
        "FONTS": "\n".join(
            f'@font-face {{ font-family: "Fira Sans"; font-weight: {weight}; unicode-range: {span}; src: url(data:font/woff2;base64,{font(subset, weight)}) format("woff2"); }}'
            for weight in (400, 600) for subset, span in FONT),
        "FIRST": sets[0][0],
        "ACCURACY_LINK": f'<a href="#accuracy">{icon("accuracy")}<span>{two("Точність", "Accuracy")}</span></a>' if quality else "",
        "TABS": tabs,
        "SETS": "".join(one_set(key, note, results, gold, i == 0, saved) for i, (key, _, note, results, gold) in enumerate(sets)),
        "OWN": own,
        "QUALITY": f'<section class="accuracy" id="accuracy">{quality}</section>' if quality else "",
        "RULES": browser_rules(),
    }
    # Спершу шаблон, потім дані: повідомлення з «{{…}}» усередині не має нічого підставити
    html = (HERE / "report_page.html").read_text(encoding="utf-8")
    pieces = re.split(r"\{\{(\w+)\}\}", html)
    return "".join(parts[x] if i % 2 else x for i, x in enumerate(pieces))


def quality_table(groups: list[tuple]) -> str:
    """groups: (назва набору, [(хто відповідав, збіги за полями, скільки всього)]). Останній стовпець: точка порівняння."""
    top = "".join(f"<th scope='colgroup' colspan='{len(columns)}'>{two(*name)}</th>" for name, columns in groups)
    columns = [c for _, group in groups for c in group]
    head = "".join(f"<th scope='col'>{two(*name)}</th>" for name, *_ in columns)
    rows = "".join(
        f"<tr><th scope='row'>{two(*FIELD[f])}</th>" + "".join(f"<td style='--part:{hits[f] / total:.0%}'>{hits[f]}/{total}</td>" for _, hits, total in columns) + "</tr>"
        for f in FIELDS)
    caption = two("Скільки відповідей збіглося з тими, що записала людина", "How many answers match the ones a person wrote down")
    return f"<table><caption>{caption}</caption><colgroup>{"<col>" * (len(columns) + 1)}</colgroup><thead><tr><td></td>{top}</tr><tr><td></td>{head}</tr></thead><tbody>{rows}</tbody></table>"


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
    always_the_same = {f: Counter(g[f] for g in hard_gold.values()).most_common(1)[0][1] for f in FIELDS}
    rules_hard = score(hard_gold, dump(rules["hard"]))[0]
    hits, best = rules_hard["category"], always_the_same["category"]
    paragraphs = [
        ("Перший набір надто легкий. Правила написано саме під ці повідомлення з тестового завдання, тому там вони майже не поступаються моделі.",
         "The first set is too easy. The rules were written for these very messages of the test assignment, so there they are almost as good as the model."),
        ("Складніші повідомлення або обходять слова, які шукають правила, або вживають їх в іншому значенні: іронія, кілька прохань в одному, спокійне «все горить», аварія без жодного термінового слова. Правильні відповіді записано до першого запуску.",
         "The harder messages either avoid the words the rules look for or use them in another sense: irony, several requests in one, a calm “everything is on fire”, an outage without a single urgent word. The correct answers were written before the first run."),
        ("Два складніші повідомлення, REQ\u2011117 і REQ\u2011120, про те саме. Правила цієї пари не знайшли.",
         "Two of the harder messages, REQ\u2011117 and REQ\u2011120, are about the same thing. The rules did not find this pair."),
        ("Gemini на складнішому наборі ще не запускали: для цього потрібен ключ.",
         "Gemini has not been run on the harder set yet, that needs a key."),
    ]
    by_rules = ("Правила за словами", "Keyword rules")
    quality = (
        f"<h2>{two('Точність', 'Accuracy')}</h2><p class='lead'>"
        + two(f"У складнішому наборі правила за словами вгадали {hits} категорії з {hard_n}. Якби на все відповідати найчастішою категорією, вийшло б {best} з {hard_n}.",
              f"In the harder set the keyword rules got the category right {hits} times out of {hard_n}. Always answering with the most common category would be right {best} times.")
        + "</p>" + quality_table([
            (("Перший набір", "First set"), [
                (("Gemini", "Gemini"), score(gold, dump(model))[0], known_n),
                (by_rules, score(gold, dump(rules["known"]))[0], known_n)]),
            (("Складніший набір", "Harder set"), [
                (by_rules, rules_hard, hard_n),
                (("Завжди найчастіша відповідь", "Always the most common answer"), always_the_same, hard_n)]),
        ])
        + "<div class='notes'>" + "".join(f"<p>{two(*p)}</p>" for p in paragraphs)
        + f"<p><a href='https://github.com/LatkoArtem/request-triage-llm#how-good-are-the-answers'>{two('Межі цих чисел у README', 'The limits of these numbers, in the README')}</a></p></div>"
    )
    sets = [
        ("first", (f"Gemini, {known_n}", f"Gemini, {known_n}"),
         ("Збережений прогін Gemini з 1 серпня 2026 року. Правильні відповіді записала людина.", "A saved Gemini run from 1 August 2026. A person wrote the correct answers."), model, gold),
        ("harder", (f"Правила[ за словами], {hard_n}", f"Keyword rules, {hard_n}"),
         ("Вигадані складніші повідомлення, без моделі. Правильні відповіді записала людина.", "Invented, harder messages, no model. A person wrote the correct answers."), rules["hard"], hard_gold),
    ]
    (out / "index.html").write_text(page(sets, quality, own_message(hits, hard_n), saved=True), encoding="utf-8")
    print(f"Готово: {out.as_posix()}/index.html")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    build_site(Path(sys.argv[1] if len(sys.argv) > 1 else "site"))
