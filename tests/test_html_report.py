"""HTML-звіт показує кожне повідомлення, екранує чужий текст і бере числа з evaluate.py."""

import re

import demo
import html_report
from evaluate import GOLD, load_gold, score
from main import load_requests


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
    row = re.search(r"Needs a question</span></th>(<td style.*?)</tr>", html).group(1)
    never = sum(not g["needs_clarification"] for g in gold.values())
    assert re.findall(r"<td[^>]*>(.*?)</td>", row) == ["18/18", "17/18", f"{hits['needs_clarification']}/20", f"{never}/20"]


def test_page_is_one_file_that_opens_from_the_disk(tmp_path):
    html_report.build_site(tmp_path)
    assert [f.name for f in tmp_path.iterdir()] == ["index.html"]
    html = (tmp_path / "index.html").read_text("utf-8")
    assert html.count("url(data:font/woff2;base64,") == 4
    assert not re.findall(r'(?:src|srcset)="|url\((?!data:)|@import|<link(?! rel="icon" href="data:)', html)


def test_wrong_field_stands_next_to_its_label(tmp_path):
    """REQ-101: правила сказали «звичайний, питання, відділ не названо», мітка каже інше."""
    html_report.build_site(tmp_path)
    card = (tmp_path / "index.html").read_text("utf-8").split('id="REQ-101"')[1].split("</article>")[0]
    assert "3 of 4 fields differ from the label" in card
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
    for text, reason in (("все горить, допоможіть нам усім", "Demo rule: the text has “горить”."), ("табличку", "Demo rule: the message is too short."),
                         ("зробіть нам новий звіт по кампаніях", "Demo rule: no words about urgency.")):
        assert reason in one({"id": "X-1", "raw_text": text})


def test_message_text_cannot_become_markup():
    html = one({"id": 'X"1 {{QUALITY}}', "channel": "<b>", "timestamp": "someday", "raw_text": '<script>alert(1)</script> "звіт" {{QUALITY}}'})
    assert "<script>alert" not in html and "&lt;script&gt;alert(1)&lt;/script&gt; &quot;звіт&quot; {{QUALITY}}" in html
    assert 'id="X&quot;1 {{QUALITY}}"' in html and 'href="#X%221%20%7B%7BQUALITY%7D%7D"' in html and "someday" in html


def test_labels_cover_the_same_messages():
    for requests, gold in (("input_requests.csv", GOLD), ("hard_requests.csv", "hard_gold.csv")):
        assert set(load_gold(html_report.HERE / gold)) == {r["id"] for r in load_requests(html_report.HERE / requests)}
