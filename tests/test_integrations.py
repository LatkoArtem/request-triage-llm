"""Google Sheets і Telegram: справжні бібліотеки, підмінено лише мережу під ними."""

import asyncio
import json
from pathlib import Path

import pytest
import requests

import integrations
import main
from report import CSV_COLUMNS
from schema import Priority
from test_pipeline import make

TOKEN = "123456:test-token"


@pytest.fixture
def http(monkeypatch):
    """Перехоплює кожен HTTP-запит бібліотеки requests, на якій тримається і gspread."""
    sent, answers = [], {}

    def send(_self, request, **_):
        sent.append(request)
        code, body = next((a for part, a in answers.items() if part in request.url), (200, {}))
        response = requests.Response()
        response.status_code, response.url, response.request = code, request.url, request
        response.reason = "OK" if code < 400 else "Bad Request"
        response._content = json.dumps(body).encode()
        response.headers["Content-Type"] = "application/json"
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    return sent, answers


@pytest.fixture
def telegram(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")


def test_nothing_is_sent_without_settings(http):
    integrations.write_to_sheet([make()])
    integrations.send_telegram_digest([make()])
    assert http[0] == []


def test_digest_is_sent_as_html_with_escaped_text(http, telegram, capsys):
    integrations.send_telegram_digest([make(id="A", priority=Priority.HIGH, short_summary="Витрати <50к & <b>бонуси")])
    [request] = http[0]
    body = json.loads(request.body)
    assert request.url == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    assert body["chat_id"] == "42" and body["parse_mode"] == "HTML"
    assert "Витрати &lt;50к &amp; &lt;b&gt;бонуси" in body["text"]
    assert "відправлено" in capsys.readouterr().out


def test_long_digest_is_cut_between_lines():
    text = integrations.build_digest([make(id=f"REQ-{i}", priority=Priority.HIGH, short_summary="с" * 90) for i in range(100)])
    assert len(text) <= 4096
    assert text.count("<b>") == text.count("</b>")
    assert "… і ще рядків:" in text


def test_refused_digest_does_not_print_the_bot_token(http, telegram, capsys):
    http[1]["sendMessage"] = (400, {"ok": False, "description": "Bad Request: chat not found"})
    integrations.send_telegram_digest([make()])
    out = capsys.readouterr().out
    assert "Telegram пропущено" in out and "400" in out
    assert TOKEN not in out


@pytest.fixture
def sheet(monkeypatch, tmp_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    path = tmp_path / "credentials.json"
    path.write_text(json.dumps({
        "type": "service_account", "client_email": "bot@demo.example", "private_key": key.decode(),
        "token_uri": "https://oauth2.googleapis.com/token",
    }), "utf-8")
    monkeypatch.setenv("GOOGLE_SHEET_ID", "sheet-id")
    monkeypatch.setenv("GOOGLE_CREDENTIALS_FILE", str(path))


def test_sheet_gets_the_same_columns_as_the_csv(http, sheet, capsys):
    sent, answers = http
    answers["oauth2.googleapis.com"] = (200, {"access_token": "t", "expires_in": 3600, "token_type": "Bearer"})
    answers["/values/"] = (200, {})
    answers["/spreadsheets/sheet-id"] = (200, {
        "spreadsheetId": "sheet-id",
        "properties": {"title": "Demo", "locale": "uk_UA", "timeZone": "Europe/Kyiv"},
        "sheets": [{"properties": {"sheetId": 0, "title": "requests", "index": 0, "sheetType": "GRID",
                                   "gridProperties": {"rowCount": 100, "columnCount": 26}}}],
    })
    integrations.write_to_sheet([make(id="A", requested_actions=["раз", "два"])])
    assert "Google Sheet оновлено" in capsys.readouterr().out

    write = sent[-1]
    assert write.method == "PUT" and "valueInputOption=RAW" in write.url  # RAW: текст не стає формулою
    header, row = json.loads(write.body)["values"]
    assert header == CSV_COLUMNS
    assert row[0] == "A" and row[CSV_COLUMNS.index("requested_actions")] == "раз; два"
    assert any(":clear" in r.url for r in sent[:-1])


def test_demo_sends_nothing_even_with_all_settings(http, telegram, sheet):
    asyncio.run(main.run(Path("input_requests.csv"), None, 5, no_cache=False, only=None, demo_mode=True))
    assert (main.OUTPUT_DIR / "demo/output.json").exists()
    assert http[0] == []


@pytest.mark.parametrize("setting, file", [("no-such-file.json", "no-such-file.json"), ("", "credentials.json")])
def test_missing_credentials_do_not_stop_the_run(monkeypatch, tmp_path, http, capsys, setting, file):
    monkeypatch.chdir(tmp_path)  # у теці розробника може лежати справжній credentials.json
    monkeypatch.setenv("GOOGLE_SHEET_ID", "sheet-id")
    monkeypatch.setenv("GOOGLE_CREDENTIALS_FILE", setting)
    integrations.write_to_sheet([make()])
    out = capsys.readouterr().out
    assert "Google Sheets пропущено" in out and f"'{file}'" in out
