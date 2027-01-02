"""HTML-звіт показує кожне повідомлення, екранує чужий текст, бере числа з evaluate.py, а правила з demo.py."""

import csv
import json
import os
import re
import shutil
import subprocess

import pytest

import demo
import html_report
from evaluate import GOLD, load_gold, score
from main import load_requests
from schema import Category


FILES = ("input_requests.csv", "hard_requests.csv")


def test_site_has_every_message_and_real_numbers(tmp_path):
    html_report.build_site(tmp_path)
    html = (tmp_path / "index.html").read_text("utf-8")
    expected = sorted(r["id"] for name in FILES for r in load_requests(html_report.HERE / name))
    assert sorted(re.findall(r'<article class="ticket[^"]*" id="(REQ-\d+)"', html)) == expected
    assert sorted(re.findall(r'<a class="row" href="#(REQ-\d+)"', html)) == expected
    assert "{{" not in html

    hard = {r["id"]: demo.classify(r).model_dump(mode="json") for r in load_requests(html_report.HERE / "hard_requests.csv")}
    gold = load_gold(html_report.HERE / "hard_gold.csv")
    hits, _ = score(gold, hard)
    row = re.search(r"Ask first</span></th>(<td style.*?)</tr>", html).group(1)
    never = sum(not g["needs_clarification"] for g in gold.values())
    assert re.findall(r"<td[^>]*>(.*?)</td>", row) == ["18/18", "17/18", f"{hits['needs_clarification']}/20", f"{never}/20"]


def test_readme_has_the_same_table_with_the_same_names(tmp_path):
    html_report.build_site(tmp_path)
    table = re.search(r"<table><caption>.*?</table>", (tmp_path / "index.html").read_text("utf-8"), re.S).group(0)
    table = re.sub(r'<span lang="uk">.*?</span>', "", table)
    cells = lambda row: [re.sub(r"<[^>]*>", "", c) for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row)]  # noqa: E731
    sets, who, *rows = [cells(row) for row in re.findall(r"<tr>(.*?)</tr>", table)]
    readme = (html_report.HERE / "README.md").read_text("utf-8").split("| Same as my label |")[1].split("\n\n")[0]
    head, _, *lines = [[c.strip() for c in line.strip("| ").split("|")] for line in readme.splitlines()]
    assert head == [f"{name}, {sets[1 + i // 2].lower()}" for i, name in enumerate(who[1:])]
    assert [[re.sub(r" \(.*\)", "", line[0]), *line[1:]] for line in lines] == rows


def test_page_is_one_file_that_opens_from_the_disk(tmp_path):
    html_report.build_site(tmp_path)
    assert [f.name for f in tmp_path.iterdir()] == ["index.html"]
    html = (tmp_path / "index.html").read_text("utf-8")
    assert html.count("url(data:font/woff2;base64,") == 4
    assert not re.findall(r'(?:src|srcset)="|url\((?!data:)|@import|<link(?! rel="icon" href="data:)', html)


def test_wrong_field_stands_next_to_its_label(tmp_path):
    """REQ-101: правила сказали «звичайний, питання, відділ не визначено», а правильно інакше."""
    html_report.build_site(tmp_path)
    card = (tmp_path / "index.html").read_text("utf-8").split('id="REQ-101"')[1].split("</article>")[0]
    assert "3 of 4 fields are wrong" in card
    rows = [re.sub(r"<[^>]*>", " ", r).split() for r in re.findall(r"<tr class=wrong>(.*?)</tr>", card)]
    assert [r[-1] for r in rows] == ["Urgent", "Bug", "Finance"]


def test_every_message_is_translated():
    rows = [r for name in FILES for r in load_requests(html_report.HERE / name)]
    translations = html_report._translations()
    assert {(r["id"], r["raw_text"]) for r in rows} == set(translations)
    assert all(t["raw_text"] for t in translations.values())


def one(row: dict, **kwargs) -> str:
    return html_report.page([("run", ("", ""), ("", ""), [demo.classify(row)], None)], **kwargs)


def test_translation_belongs_to_the_text_and_not_to_the_number():
    row = load_requests(html_report.HERE / "input_requests.csv")[0]
    assert "the weekly Google Ads report" in one(row)
    assert "the weekly Google Ads report" not in one({**row, "raw_text": "Полагодьте звіт"})


def test_rules_speak_for_themselves_and_not_for_the_model():
    """Для REQ-002 перекладено запитання Gemini, а правила питають своє."""
    html = one(load_requests(html_report.HERE / "input_requests.csv")[1], saved=True)
    assert all(q in html for q in demo.QUESTIONS_EN)
    assert "A request for a bot without any details" not in html
    for text, reason in (("все горить, допоможіть нам усім", "The rule found “горить” (on fire) in the text."), ("табличку", "The message is too short."),
                         ("зробіть нам новий звіт asap", "The rule found “asap” in the text."), ("зробіть нам новий звіт по кампаніях", "No words about urgency.")):
        assert reason in one({"id": "X-1", "raw_text": text})


def test_english_reader_sees_why_a_ukrainian_word_decided():
    """Під перекладом стоїть слово, якого в ньому немає: поруч має бути його значення і слово «оригінал»."""
    row = next(r for r in load_requests(html_report.HERE / "hard_requests.csv") if r["id"] == "REQ-104")
    assert "The rule found “терміново” (urgent) in the original." in one(row)
    words = [w for w in re.split(r"[()|]|\\b", demo.HIGH + "|" + demo.LOW) if re.match("[а-яіїєґ]", w)]
    for word in (w.replace(r"\w*", "ся") for w in words):
        assert re.search(r"“.*” \(.+\)", demo.reason_en(demo.REASONS["word"][0].format(word))), word


def card_of(html: str, rid: str) -> str:
    return html.split(f' id="{rid}"')[1].split("</article>")[0]


def test_default_category_does_not_look_like_an_answer(tmp_path):
    """У 17 повідомленнях складнішого набору жодне правило категорії не спрацювало."""
    html_report.build_site(tmp_path)
    html = (tmp_path / "index.html").read_text("utf-8")
    hard = load_requests(html_report.HERE / "hard_requests.csv")
    unmatched = {r["id"] for r in hard if demo.classify(r).confidence == 0.3}
    assert len(unmatched) == 17
    assert {r["id"] for r in hard if "no rule matched" in card_of(html, r["id"])} == unmatched
    assert html.split('id="own"')[0].count('<span class="tag category default">') == 2 * len(unmatched)  # рядок і картка


def test_card_says_what_the_checks_found_and_names_the_original(tmp_path):
    html_report.build_site(tmp_path)
    html = (tmp_path / "index.html").read_text("utf-8")
    assert "a due date does not fit a low priority" in card_of(html, "REQ-014")  # «не горить» записано як строк
    assert "a due date does not fit a low priority" not in card_of(html, "REQ-005")
    assert "Original in Ukrainian" in card_of(html, "REQ-001")
    assert "Original in Ukrainian" not in card_of(html, "REQ-006") and ">Original<" in card_of(html, "REQ-006")  # лист англійською


def test_page_admits_the_missed_pair(tmp_path):
    html_report.build_site(tmp_path)
    with (html_report.HERE / "hard_gold.csv").open(encoding="utf-8") as f:
        pairs = {tuple(sorted((r["id"], r["related"]))) for r in csv.DictReader(f) if r["related"]}
    assert pairs == {("REQ-117", "REQ-120")}
    assert demo.duplicate_groups([demo.classify(r) for r in load_requests(html_report.HERE / "hard_requests.csv")]) == []
    assert "REQ\u2011117 and REQ\u2011120, are about the same thing. The rules did not find this pair." in (tmp_path / "index.html").read_text("utf-8")


def test_empty_message_is_named_in_both_languages():
    html = one({"id": "X-1", "raw_text": ""})
    assert "[порожнє повідомлення]" in html and "[empty message]" in html


def test_missing_channel_leaves_no_icon_behind():
    """README радить CSV лише зі стовпцями id і raw_text: значок каналу без назви нічого не каже."""
    row = {"id": "X-1", "raw_text": "Зламався звіт"}
    assert 'class="from"' not in one(row) and 'class="from"' not in one({**row, "channel": " "})
    source = re.search(r'<p class="from">(.*?)</p>', one({**row, "timestamp": "2026-05-03T09:10"})).group(1)
    assert "3 May" in source and "<svg" not in source
    assert one({**row, "channel": "Slack"}).count('<use href="#i-hash"/></svg>Slack') == 2  # рядок і картка


def in_browser(data: list, function: str = "triage") -> list:
    """Виконує в Node скрипт сторінки, який розбирає власне повідомлення."""
    script = re.search(r'<script id="rules">(.*?)</script>', one({"id": "X-1", "raw_text": "звіт"}), re.S).group(1)
    run = subprocess.run(["node", "-"], input=f"{script}\nconsole.log(JSON.stringify({json.dumps(data)}.map((x) => {function}(x))))".encode(), capture_output=True)
    assert run.returncode == 0, run.stderr.decode()
    return json.loads(run.stdout)


needs_node = pytest.mark.skipif(not shutil.which("node") and not os.getenv("CI"), reason="немає Node.js")
TRICKY = [
    "", "   ", "бот", "БОТ!", "у нас багато роботи й нова робота", "наш чатбот мовчить другий день поспіль", "бот_2 не відповідає нікому з нас", "2бот", "(бот)",
    "треба\n\nGoogle \t Ads   звіт\u00a0до  кінця\nтижня", "Не  горить, але зробіть звіт завтра", "ЗЛАМАЛОСЯ все, що було вчора", "злама", "не злама-лось, а просто так стоїть",
    "Їжак просить bug-report ASAP будь ласка", "дякую", "питання теоретичне: чи можна взагалі", "до п'ятниці, не пізніше, бо буде пізно", "до п’ятниці, не пізніше, бо буде пізно",
    "é asap", "asapé", "ßasap, усе стоїть", "злама\u0142ося щось у нас знову", "𝒜asap і ще пʼять слів тут", "𝒜 asap", "٣bug", "日本語 bug report", "БОТ́ мовчить, asap",
]


@needs_node
def test_page_answers_exactly_like_demo_py():
    """Ті самі вирази, але інша мова: \\b і \\w у JavaScript без заміни не знають кирилиці."""
    texts = [r["raw_text"] for name in FILES for r in load_requests(html_report.HERE / name)]
    assert len(texts) == 38
    for text, got in zip(texts + TRICKY, in_browser(texts + TRICKY), strict=True):
        r = demo.classify({"id": "X-1", "raw_text": text})
        want = r.model_dump(mode="json", include={"category", "target_department", "priority", "mentioned_deadline", "needs_clarification"})
        want["priority_reason"] = [r.priority_reason, demo.reason_en(r.priority_reason)]
        if r.confidence < 0.5:
            want["category"] = None  # сторінка каже, що це типове значення
        words = got.pop("words")
        assert got == want, text
        assert bool(words) == bool(r.confidence > 0.5 or got["target_department"] or "«" in r.priority_reason or r.mentioned_deadline), text


@needs_node
def test_page_takes_the_rules_from_demo_py(monkeypatch):
    assert in_browser(["потрібен самокат для курʼєра, дуже"])[0]["category"] is None
    monkeypatch.setattr(demo, "CATEGORY_RULES", [(Category.INTEGRATION, r"\b(самокат\w*)\b")])
    [got] = in_browser(["потрібен самокат для курʼєра, дуже"])
    assert got["category"] == "інтеграція" and got["words"] == [[9, 16]]


@needs_node
def test_every_word_of_the_rule_is_highlighted():
    """«сьогодні» двічі: воно і термінове, і початок строку. «бота» не чіпаємо, бо категорію дало «Зламався»."""
    text = "Зламався звіт бота,\nтерміново, сьогодні до\nвечора"
    [got] = in_browser([text])
    assert sorted({text[a:b] for a, b in got["words"]}) == ["Зламався", "сьогодні", "сьогодні до\nвечора", "терміново"]
    assert got["mentioned_deadline"] == "сьогодні до вечора"


@needs_node
def test_repeated_word_is_named_once():
    """Лист із сорока «маркетинг» не має розтягувати рядок «Правила спрацювали на словах» на пів екрана."""
    assert in_browser([["Маркетинг", "звіт", "маркетинг", "МАРКЕТИНГ"], []], "once") == [["МАРКЕТИНГ", "звіт"], []]


def test_message_text_cannot_become_markup():
    html = one({"id": 'X"1 {{QUALITY}}', "channel": "<b>", "timestamp": "someday", "raw_text": '<script>alert(1)</script> "звіт" {{QUALITY}}'})
    assert "<script>alert" not in html and "&lt;script&gt;alert(1)&lt;/script&gt; &quot;звіт&quot; {{QUALITY}}" in html
    assert 'id="X&quot;1 {{QUALITY}}"' in html and 'href="#X%221%20%7B%7BQUALITY%7D%7D"' in html and "someday" in html


def test_labels_cover_the_same_messages():
    for requests, gold in (("input_requests.csv", GOLD), ("hard_requests.csv", "hard_gold.csv")):
        assert set(load_gold(html_report.HERE / gold)) == {r["id"] for r in load_requests(html_report.HERE / requests)}
