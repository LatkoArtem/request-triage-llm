"""
HTML-звіт як робоче місце служби підтримки: черга звернень, а поруч відкрите звернення:
що людина написала і що з цього зрозуміла програма. Один файл без зовнішніх запитів,
інтерфейс українською й англійською. Без JavaScript це звичайний список із посиланнями.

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
from schema import Category, ClassifiedRequest, Department, Priority, ProcessingStatus

HERE = Path(__file__).parent
CATEGORY = {
    Category.AUTOMATION: "Automation", Category.INTEGRATION: "Integration", Category.REPORT_ANALYTICS: "Report",
    Category.BUG_SUPPORT: "Bug", Category.QUESTION_CONSULTATION: "Question", Category.OUT_OF_SCOPE: "Out of scope",
}
DEPARTMENT = {
    Department.MARKETING: "Marketing", Department.SALES: "Sales", Department.ANALYTICS: "Analytics", Department.PM: "PM",
    Department.HR: "HR", Department.SMM: "SMM", Department.CONTENT: "Content", Department.FINANCE: "Finance",
    Department.SUPPORT_IT: "Support", Department.UNKNOWN: "Not named",
}
PRIORITY = {Priority.HIGH: ("Терміново", "Urgent"), Priority.MEDIUM: ("Звичайний", "Normal"), Priority.LOW: ("Низький", "Low")}
FIELD = {"category": ("Категорія", "Category"), "target_department": ("Відділ", "Department"),
         "priority": ("Пріоритет", "Priority"), "needs_clarification": ("Чи треба уточнити", "Needs a question")}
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
    """Те саме для підпису, який бачить лише екранний диктор: мову міняє скрипт сторінки."""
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


def _value(field: str, value) -> str:
    """Значення мітки людськими словами. З «питання/консультація» досить першого слова: рядок черги вузький."""
    short = lambda name: name[:1].upper() + name[1:].split("/")[0]  # noqa: E731
    if field == "category":
        return two(short(value), CATEGORY[Category(value)])
    if field == "target_department":
        dept = Department(value) if value else Department.UNKNOWN
        return two(short(dept.value), DEPARTMENT[dept])
    if field == "priority":
        return two(*PRIORITY[Priority(value)])
    return two("Так", "Yes") if value else two("Ні", "No")


def _tag(field: str, value) -> str:
    return f'<span class="tag {value if field == "priority" else "category"}">{_value(field, value)}</span>'


class Ticket:
    """Одне звернення двічі: рядок черги і відкрита картка."""

    def __init__(self, r: ClassifiedRequest, tr: dict, gold: dict | None):
        self.r, self.tr, self.gold, self.data = r, tr, gold, r.model_dump(mode="json")
        self.rules = r.processing_status is ProcessingStatus.DEMO
        self.wrong = [f for f in FIELDS if gold and gold[f] != self.data[f]]
        # Правила не пишуть теми, у них це початок самого повідомлення
        self.subject = two(r.short_summary, self.en("short_summary"))
        self.link = "#" + quote(r.id)

    def en(self, field: str) -> str:
        if self.rules and field == "short_summary":
            return self.tr.get("raw_text") or self.data[field]
        if self.rules and field == "priority_reason":
            return demo.reason_en(self.data[field])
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
            flags += f'<span class="flag bad">{icon("differs")}{two(f"{n} з {len(FIELDS)} не як у мітці", f"{n} of {len(FIELDS)} unlike the label")}</span>'
        return f"""<li data-priority="{r.priority.value}" data-ask="{int(r.needs_clarification)}" data-same="{int(bool(r.related_request_ids))}"
 data-wrong="{int(bool(self.wrong))}" data-department="{escape(data["target_department"] or "")}">
<a class="row" href="{self.link}"{' aria-current="true"' if first else ""}>
<span class="level">{_tag("priority", data["priority"])}</span>
<span class="subject">{self.subject}</span>
<span class="about">{_tag("category", data["category"])} <span class="from">{icon(CHANNEL_ICON.get(r.channel.lower(), "chat"))}{escape(r.channel)}</span> {flags}</span>
<span class="department">{_value("target_department", data["target_department"])}</span>
<span class="due">{icon("clock") + "<span>" + two(due, self.en("mentioned_deadline")) + "</span>" if due else ""}</span>
{when(r.timestamp)}
</a></li>"""

    def card(self, subjects: dict[str, str], first: bool) -> str:
        r, data, tr = self.r, self.data, self.tr
        original = f'<details class="for-en"><summary>{two("Оригінал", "Original in Ukrainian")}</summary><p lang="uk">{escape(r.raw_text)}</p></details>' if tr.get("raw_text") not in (None, "", r.raw_text) else ""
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
        return f"""<article class="ticket{" current" if first else ""}" id="{escape(r.id)}">
<h2>{escape(r.id)}</h2>
<div class="letter"><p class="from">{icon(CHANNEL_ICON.get(r.channel.lower(), "chat"))}<b>{escape(r.channel)}</b> {when(r.timestamp, year=True)}</p>
<blockquote>{two(r.raw_text, tr.get("raw_text") or r.raw_text)}</blockquote>{original}</div>
<h3>{two("Що зрозуміли правила", "What the keyword rules understood") if self.rules else two("Що зрозуміла програма", "What the program understood")}</h3>
{body}{self.fields()}
<h4>{two("Чому такий пріоритет", "Why this priority")}</h4><p class="why">{two(r.priority_reason, self.en("priority_reason"))}</p>
</article>"""

    def fields(self) -> str:
        """Поля звернення, а поруч правильна мітка, якщо вона є."""
        order = ["priority", "category", "target_department", "needs_clarification"]
        rows = ""
        for f in order:
            shown = _tag(f, self.data[f]) if f in ("priority", "category") else _value(f, self.data[f])
            check = ""
            if self.gold:
                right = f"<b>{_value(f, self.gold[f])}</b>" if f in self.wrong else two("так само", "same")
                check = f"<td>{icon('differs' if f in self.wrong else 'check')}{right}</td>"
            rows += f'<tr{" class=wrong" if f in self.wrong else ""}><th scope="row">{two(*FIELD[f])}</th><td>{shown}</td>{check}</tr>'
        due = self.r.mentioned_deadline.strip()
        due = two(due, self.en("mentioned_deadline")) if due else two("Не названо", "Not named")
        rows += f'<tr><th scope="row">{two("Строк", "Due")}</th><td>{due}</td>{"<td>" + two("не звіряли", "not checked") + "</td>" if self.gold else ""}</tr>'
        head, verdict = "", ""
        if self.gold:
            n, of = len(self.wrong), len(order)
            head = f'<thead><tr><td></td><th scope="col">{two("Програма", "Program")}</th><th scope="col">{two("Мітка вручну", "Label by hand")}</th></tr></thead>'
            verdict = (f'<p class="verdict bad">{icon("differs")}{two(f"{n} з {of} полів не як у мітці, поставленій вручну", f"{n} of {of} fields differ{"s" if n == 1 else ""} from the label written by hand")}</p>'
                       if n else f'<p class="verdict">{icon("check")}{two(f"Усі {of} поля збіглися з міткою, поставленою вручну", f"All {of} fields match the label written by hand")}</p>')
        return f'{verdict}<table class="fields">{head}<tbody>{rows}</tbody></table>'


def one_set(key: str, note: tuple, results: list[ClassifiedRequest], gold: dict | None, first: bool, saved: bool) -> str:
    """Один прогін: подання з лічильниками, черга від термінових до низьких і картки звернень."""
    order, known = list(PRIORITY), _translations()
    tickets = []
    for r in sorted(results, key=lambda r: order.index(r.priority)):
        tr = known.get((r.id, r.raw_text), {})
        # Відповіді перекладено лише для збереженого прогону: новий прогін відповість іншими словами
        tickets.append(Ticket(r, tr if saved else {"raw_text": tr.get("raw_text")}, gold and gold[r.id]))
    subjects = {t.r.id: t.subject for t in tickets}
    count = lambda test: sum(1 for t in tickets if test(t))  # noqa: E731
    views = [("all", "", len(tickets), two("Усі", "All")),
             ("priority", "high", count(lambda t: t.r.priority is Priority.HIGH), two("Терміново", "Urgent")),
             ("ask", "1", count(lambda t: t.r.needs_clarification), two("Спершу уточнити", "Ask first")),
             ("same", "1", count(lambda t: t.r.related_request_ids), two("Повторюються", "Repeated"))]
    if gold:
        views.append(("wrong", "1", count(lambda t: t.wrong), two("Не як у мітці", "Unlike the label")))
    button = lambda by, value, n, name: (  # noqa: E731
        f'<button type="button" data-by="{by}" data-value="{escape(value)}" aria-pressed="{str(by == "all").lower()}"{"" if n else " disabled"}>'
        f'<span class="name">{name}</span> <span class="count">{n}</span></button>')
    departments = Counter(t.data["target_department"] or "" for t in tickets)
    departments = "".join(button("department", d, n, _value("target_department", d)) for d, n in sorted(departments.items(), key=lambda x: (not x[0], -x[1])))
    column = lambda uk, en: f"<span>{two(uk, en)}</span>"  # noqa: E731
    return f"""<div class="set{" current" if first else ""}" id="{key}">
<nav class="views" {label("Подання", "Views")}>
<div><h2>{two("Подання", "Views")}</h2>{"".join(button(*v) for v in views)}</div>
<div><h2>{two("Відділи", "Departments")}</h2>{departments}</div></nav>
<section class="queue">
<div class="head"><p><strong class="title">{views[0][3]}</strong> <span class="count">{len(tickets)}</span></p><p class="about-set">{two(*note)}</p>
<p class="keys"><kbd>↑</kbd> <kbd>↓</kbd> {two("або", "or")} <kbd>J</kbd> <kbd>K</kbd></p></div>
<div class="columns" aria-hidden="true">{column("Пріоритет", "Priority")}{column("Звернення", "Request")}{column("Відділ", "Department")}{column("Строк", "Due")}{column("Надійшло", "Received")}</div>
<ol>{"".join(t.row(i == 0) for i, t in enumerate(tickets))}</ol></section>
<section class="open-request" {label("Відкрите звернення", "Open request")}>
<div class="bar"><a class="back" href="#{key}">{icon("back")}{two("Черга", "Queue")}</a><strong class="now">{escape(tickets[0].r.id)}</strong>
<span class="position">1 / {len(tickets)}</span><button type="button" class="step" data-step="-1" disabled {label("Попереднє звернення", "Previous request")}>{icon("up")}</button><button type="button" class="step" data-step="1" {label("Наступне звернення", "Next request")}>{icon("down")}</button></div>
<div class="scroll" tabindex="0" role="region" {label("Звернення", "Request")}>{"".join(t.card(subjects, i == 0) for i, t in enumerate(tickets))}</div></section></div>"""


def page(sets: list[tuple], quality: str = "", saved: bool = False) -> str:
    """sets: (ключ, назва, пояснення, результати, мітки). saved: це прогін, відповіді якого перекладено."""
    tabs = ""
    if len(sets) > 1:
        tabs = f'<nav class="tabs" {label("Набір повідомлень", "Set of messages")}>' + "".join(
            f'<a href="#{key}"{" aria-current=true" if i == 0 else ""}>{two(*name)}</a>' for i, (key, name, *_) in enumerate(sets)) + "</nav>"
    font = lambda subset, weight: b64encode((HERE / f"fonts/fira-sans-{subset}-{weight}-normal.woff2").read_bytes()).decode()  # noqa: E731
    parts = {
        "FONTS": "\n".join(
            f'@font-face {{ font-family: "Fira Sans"; font-weight: {weight}; unicode-range: {span}; src: url(data:font/woff2;base64,{font(subset, weight)}) format("woff2"); }}'
            for weight in (400, 600) for subset, span in FONT),
        "FIRST": sets[0][0],
        "ACCURACY_LINK": f'<a href="#accuracy">{icon("accuracy")}<span>{two("Точність", "Accuracy")}</span></a>' if quality else "",
        "TABS": tabs,
        "SETS": "".join(one_set(key, note, results, gold, i == 0, saved) for i, (key, _, note, results, gold) in enumerate(sets)),
        "QUALITY": f'<section class="accuracy" id="accuracy">{quality}</section>' if quality else "",
    }
    # Спершу шаблон, потім дані: повідомлення з «{{…}}» усередині не має нічого підставити
    html = (HERE / "report_page.html").read_text(encoding="utf-8")
    pieces = re.split(r"\{\{(\w+)\}\}", html)
    return "".join(parts[x] if i % 2 else x for i, x in enumerate(pieces))


def quality_table(groups: list[tuple]) -> str:
    """groups: (назва набору, [(хто відповідав, збіги за полями, скільки всього)])."""
    top = "".join(f"<th scope='colgroup' colspan='{len(columns)}'>{two(*name)}</th>" for name, columns in groups)
    columns = [c for _, group in groups for c in group]
    head = "".join(f"<th scope='col'>{two(*name)}</th>" for name, *_ in columns)
    rows = "".join(
        f"<tr><th scope='row'>{two(*FIELD[f])}</th>" + "".join(f"<td style='--part:{hits[f] / total:.0%}'>{hits[f]}/{total}</td>" for _, hits, total in columns) + "</tr>"
        for f in FIELDS)
    return f"<table><thead><tr><td></td>{top}</tr><tr><td></td>{head}</tr></thead><tbody>{rows}</tbody></table>"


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
    paragraphs = [
        ("Перший набір надто легкий. Правила написано саме під ці повідомлення, тому там вони майже не поступаються моделі.",
         "The first set is too easy. The rules were written for these very messages, so there they are almost as good as the model."),
        ("Складніший набір навмисно без знайомих слів: іронія, кілька прохань в одному, спокійне «все горить» і термінове без жодного такого слова. Мітки до нього записано до першого запуску. Категорію правила вгадують рідше, ніж якби на все відповідати найчастішою міткою, як в останньому стовпці.",
         "The harder set avoids familiar words on purpose: irony, several requests in one, a calm “everything is on fire” and urgent things without a single urgent word. Its labels were written before the first run. The rules get the category right less often than if every answer were the most common label, as in the last column."),
        ("Модель на складнішому наборі ще не запускали: для цього потрібен ключ.",
         "The model has not been run on the harder set yet, that needs a key."),
    ]
    always_the_same = {f: Counter(g[f] for g in hard_gold.values()).most_common(1)[0][1] for f in FIELDS}
    quality = (
        f"<h2>{two('Наскільки це правильно', 'How good is it')}</h2>"
        f"<p>{two('Скільки відповідей збіглося з мітками, поставленими вручну.', 'How many answers match the labels written by hand.')}</p>"
        + quality_table([
            (("Перший набір", "First set"), [
                (("Gemini", "Gemini"), score(gold, dump(model))[0], known_n),
                (("Прості правила", "Keyword rules"), score(gold, dump(rules["known"]))[0], known_n)]),
            (("Складніший набір", "Harder set"), [
                (("Прості правила", "Keyword rules"), score(hard_gold, dump(rules["hard"]))[0], hard_n),
                (("Одна відповідь на все", "One answer for all"), always_the_same, hard_n)]),
        ])
        + "".join(f"<p>{two(*p)}</p>" for p in paragraphs)
        + f"<p><a href='https://github.com/LatkoArtem/request-triage-llm#how-good-are-the-answers'>{two('Межі цих чисел у README', 'The limits of these numbers, in the README')}</a></p>"
    )
    sets = [
        ("first", ("18 повідомлень, Gemini", "18 messages, Gemini"),
         ("Збережений прогін Gemini з 1 серпня 2026 року. Повідомлення з тестового завдання.", "A saved Gemini run from 1 August 2026. The messages come from the test assignment."), model, gold),
        ("harder", ("20 складніших, правила", "20 harder ones, keyword rules"),
         ("Вигадані повідомлення, розібрані без моделі, правилами за ключовими словами. Видно, де вони помиляються.", "Invented messages, read by keyword rules without a model. You can see where they fail."), rules["hard"], hard_gold),
    ]
    (out / "index.html").write_text(page(sets, quality, saved=True), encoding="utf-8")
    print(f"Готово: {out.as_posix()}/index.html")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    build_site(Path(sys.argv[1] if len(sys.argv) > 1 else "site"))
