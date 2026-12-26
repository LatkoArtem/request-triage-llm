"""Тести не ходять у мережу і не читають .env розробника."""

import asyncio
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# До імпорту застосунку: load_dotenv не перезаписує вже задане, навіть порожнє.
os.environ.update(
    GEMINI_API_KEY="", GEMINI_MODEL="gemini-3.6-flash", RPM="0", CONCURRENCY="5",
    GOOGLE_SHEET_ID="", TELEGRAM_BOT_TOKEN="", TELEGRAM_CHAT_ID="",
)

import pytest

import llm_client
import main


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    """Кожен тест має свою папку output, нового клієнта і не чекає на backoff."""
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda *_: sleep(0))
    monkeypatch.setattr(main, "OUTPUT_DIR", tmp_path / "output")
    monkeypatch.setattr(main, "CACHE_FILE", tmp_path / "output/cache.jsonl")
    monkeypatch.setattr(main, "DEDUP_CACHE_FILE", tmp_path / "output/dedup_cache.json")
    monkeypatch.setattr(llm_client, "_client", None)
    monkeypatch.setattr(llm_client, "usage", {"prompt": 0, "output": 0, "calls": 0})
    monkeypatch.setattr(main, "usage", llm_client.usage)


def gemini_ok(payload, finish="STOP"):
    """Відповідь generateContent у формі, яку описує https://aistudio.google.com/docs/api/generate-content"""
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    return 200, {
        "candidates": [{"content": {"role": "model", "parts": [{"text": text}]}, "finishReason": finish, "index": 0}],
        "usageMetadata": {
            "promptTokenCount": 100, "candidatesTokenCount": 20, "thoughtsTokenCount": 300, "totalTokenCount": 420,
        },
        "modelVersion": "gemini-3.6-flash",
    }


def gemini_error(code, status, message):
    return code, {"error": {"code": code, "message": message, "status": status}}


@pytest.fixture
def gemini(monkeypatch):
    """Локальний сервер замість Gemini: справжній SDK робить справжні HTTP-запити до нього."""

    class Stub:
        requests: list = []
        answer = None  # функція: тіло запиту -> (код, відповідь)

    stub = Stub()
    stub.requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            stub.requests.append({"path": self.path, "key": self.headers.get("x-goog-api-key"), "body": body})
            code, answer = stub.answer(body)
            data = json.dumps(answer).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    yield stub
    server.shutdown()
    server.server_close()
