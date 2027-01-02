"""Команди з README: окремий процес, без ключа і без мережі."""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent


@pytest.fixture
def project(tmp_path):
    for item in [*ROOT.glob("*.py"), *ROOT.glob("*.csv"), ROOT / "report_page.html"]:
        shutil.copy(item, tmp_path)
    shutil.copytree(ROOT / "fonts", tmp_path / "fonts")
    shutil.copytree(ROOT / "output", tmp_path / "output", ignore=shutil.ignore_patterns("demo", "*cache*"))
    return tmp_path


def cli(project, *args, **settings):
    # PYTHONUTF8 прибрано навмисно: на Windows вивід у канал має лишатися в UTF-8 і без неї.
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING")} | settings
    result = subprocess.run([sys.executable, *args], cwd=project, env=env, capture_output=True)
    return result.returncode, (result.stdout + result.stderr).decode("utf-8")


def saved(project):
    return {p.name: p.read_bytes() for p in (project / "output").iterdir() if p.is_file()}


def test_demo_needs_no_key_and_does_not_touch_the_saved_run(project):
    before = saved(project)
    code, out = cli(project, "main.py", "--demo")
    assert code == 0, out
    assert out.startswith("ДЕМО")
    assert saved(project) == before

    rows = json.loads((project / "output/demo/output.json").read_text("utf-8"))
    assert len(rows) == 18 and {r["processing_status"] for r in rows} == {"demo"}
    assert {r["id"]: r["related_request_ids"] for r in rows}["REQ-013"] == ["REQ-001"]
    assert "> Демо:" in (project / "output/demo/report.md").read_text("utf-8")
    page = (project / "output/demo/report.html").read_text("utf-8")
    assert "Demo: keyword rules from demo.py filled in the fields, not a language model." in page
    assert "Демо: поля заповнили правила за словами з demo.py, а не мовна модель." in page  # та сама назва, що в картці
    assert "By this evening" in page and "by the end of the month" in page  # строки теж перекладено


def test_without_a_key_the_run_stops_before_writing(project):
    before = saved(project)
    code, out = cli(project, "main.py")
    assert code == 1
    assert "GEMINI_API_KEY не заданий" in out and "--demo" in out and "Traceback" not in out
    assert "Класифікую" not in out  # зупинка одразу, без спроб і пауз
    assert saved(project) == before


def test_empty_settings_mean_the_defaults(project):
    empty = dict(RPM="", CONCURRENCY="", GEMINI_MODEL="")
    code, out = cli(project, "main.py", "--demo", "--limit", "1", **empty)
    assert code == 0, out
    code, out = cli(project, "-c", "import llm_client as c; print(c.MODEL, c.limiter.rpm)", **empty)
    assert out.split() == ["gemini-3.6-flash", "15"]


@pytest.mark.parametrize("args, expected", [
    (["--only", "REQ-017, REQ-002"], ["REQ-002", "REQ-017"]),
    (["--limit", "3"], ["REQ-001", "REQ-002", "REQ-003"]),
])
def test_only_and_limit_choose_messages(project, args, expected):
    code, out = cli(project, "main.py", "--demo", *args)
    assert code == 0, out
    assert [r["id"] for r in json.loads((project / "output/demo/output.json").read_text("utf-8"))] == expected


def numbers(out):
    return {m[0]: (m[1], m[2]) for m in re.findall(r"^  (\w+) +(\d+)/18 +\d+% +(\d+)/18", out, re.M)}


def test_evaluation_of_the_saved_run_gives_the_numbers_of_the_readme(project):
    code, out = cli(project, "evaluate.py")
    assert code == 0, out
    assert numbers(out) == {
        "category": ("17", "7"), "target_department": ("18", "4"),
        "priority": ("18", "8"), "needs_clarification": ("18", "15"),
    }
    assert "ДЕМО" not in out


def test_evaluation_of_the_demo_says_that_it_is_not_the_model(project):
    cli(project, "main.py", "--demo")
    code, out = cli(project, "evaluate.py", "output/demo/output.json")
    assert code == 0 and out.startswith("ДЕМО") and "модель «" not in out
    assert [n for n, _ in numbers(out).values()] == ["17", "18", "18", "17"]


def test_own_file_with_an_unusual_name(project):
    name = "мої запити & інше.csv"
    (project / name).write_text(
        'id,raw_text\n1,"Зламався експорт, терміново"\n2,\n3,у нас багато роботи й нова робота\n',
        "utf-8-sig")  # з BOM, як зберігає Excel; input_requests.csv записано без нього
    code, out = cli(project, "main.py", "--demo", "--input", name)
    assert code == 0, out
    first, empty, third = json.loads((project / "output/demo/output.json").read_text("utf-8"))
    assert (first["category"], first["priority"]) == ("баг/підтримка", "high")
    assert empty["needs_clarification"] is True
    assert third["category"] == "питання/консультація" and third["confidence"] == 0.3  # не «баг» і не «бот»


@pytest.mark.parametrize("text, expected", [
    ("id;raw_text\n1;привіт\n", "немає колонок: id, raw_text"),
    ("id,raw_text\n", "немає жодного запиту"),
    ("id,raw_text\n,привіт\n", "рядки без id"),
    ("id,raw_text\n1,а\n1,б\n", "id 1 повторюється"),
    ("id,raw_text\n1,треба звіт, терміново\n", "зайві колонки"),
    ("", "порожній"),
    ("id,raw_text\n1,привіт\n".encode("cp1251"), "не в кодуванні UTF-8"),
])
def test_broken_file_is_explained(project, text, expected):
    (project / "bad.csv").write_bytes(text if isinstance(text, bytes) else text.encode())
    code, out = cli(project, "main.py", "--demo", "--input", "bad.csv")
    assert code == 1 and expected in out and "Traceback" not in out


@pytest.mark.parametrize("limit", ["0", "-1", "три"])
def test_limit_below_one_is_refused(project, limit):
    code, out = cli(project, "main.py", "--demo", "--limit", limit)
    assert code == 2 and "потрібне ціле число від 1" in out
    assert not (project / "output/demo").exists()


def test_unknown_id_or_missing_file_is_explained(project):
    before = saved(project)
    assert "немає id: REQ-999" in cli(project, "main.py", "--demo", "--only", "REQ-001,REQ-999")[1]
    assert "Помилка" in cli(project, "main.py", "--demo", "--input", "none.csv")[1]
    assert saved(project) == before
