"""HTML-звіт показує кожне повідомлення, екранує чужий текст і бере числа з evaluate.py."""

import re

import demo
import html_report
from evaluate import GOLD, load_gold, score
from main import load_requests


def test_site_has_every_message_and_real_numbers(tmp_path):
    html_report.build_site(tmp_path)
    html = (tmp_path / "index.html").read_text("utf-8")
    ids = re.findall(r'<article class="item" id="(REQ-\d+)"', html)
    expected = [r["id"] for name in ("input_requests.csv", "hard_requests.csv") for r in load_requests(html_report.HERE / name)]
    assert sorted(ids) == sorted(expected)
    assert "{{" not in html and (tmp_path / "golos-text.woff2").is_file()

    hard = {r["id"]: demo.classify(r).model_dump(mode="json") for r in load_requests(html_report.HERE / "hard_requests.csv")}
    hits, _ = score(load_gold(html_report.HERE / "hard_gold.csv"), hard)
    row = re.search(r"needs a question</span></th>(.*?)</tr>", html).group(1)
    assert re.findall(r"<td>(.*?)</td>", row) == ["18/18", "17/18", f"{hits['needs_clarification']}/20"]


def test_every_message_is_translated():
    rows = [r for name in ("input_requests.csv", "hard_requests.csv") for r in load_requests(html_report.HERE / name)]
    translations = html_report._translations()
    assert {r["id"] for r in rows} == set(translations)
    assert all(t["raw_text"] for t in translations.values())


def test_message_text_cannot_become_markup():
    evil = demo.classify({"id": "X-1", "channel": "<b>", "timestamp": "", "raw_text": '<script>alert(1)</script> "звіт"'})
    html = html_report.page([("run", ("", ""), ("", ""), [evil], None)])
    assert "<script>alert" not in html and "&lt;script&gt;alert(1)" in html


def test_labels_cover_the_same_messages():
    for requests, gold in (("input_requests.csv", GOLD), ("hard_requests.csv", "hard_gold.csv")):
        assert set(load_gold(html_report.HERE / gold)) == {r["id"] for r in load_requests(html_report.HERE / requests)}
