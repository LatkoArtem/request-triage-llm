"""Запити до Gemini через справжній SDK. Замість сервера Google відповідає локальна заглушка."""

import asyncio
import json
import re
import sys
from pathlib import Path

import pytest

import llm_client
import main
from conftest import gemini_error, gemini_ok
from schema import Category, ProcessingStatus
from test_pipeline import make

INPUT = Path("input_requests.csv")
SAVED = Path("output")
ROW = {"id": "REQ-001", "channel": "Slack", "timestamp": "2026-06-08 09:14", "raw_text": "треба звіт"}
ANALYSIS = {
    "language": "uk",
    "short_summary": "Потрібен звіт",
    "category": "звіт/аналітика",
    "target_department": "не визначено",
    "requested_actions": ["зробити звіт"],
    "mentioned_deadline": "",
    "priority": "medium",
    "priority_reason": "Є потреба, дедлайну немає",
    "needs_clarification": False,
    "clarifying_questions": [],
    "confidence": 0.8,
}


def classify(row=ROW):
    return asyncio.run(llm_client.classify_request(row))


def run(**options):
    args = dict(input_csv=INPUT, limit=None, concurrency=5, no_cache=False, only=None) | options
    asyncio.run(main.run(**args))


def prompt_of(body):
    return body["contents"][0]["parts"][0]["text"]


def is_dedup(body):
    return "Знайди групи" in prompt_of(body)


def written(name):
    return (main.OUTPUT_DIR / name).read_text("utf-8")


def replay(body):
    """Віддає збережені відповіді моделі з output/output.json, ніби їх щойно дав сервер."""
    saved = {r["id"]: r for r in json.loads((SAVED / "output.json").read_text("utf-8"))}
    prompt = prompt_of(body)
    if is_dedup(body):
        return gemini_ok({"groups": [{"request_ids": ["REQ-001", "REQ-013"]}]})
    answer = saved[re.search(r"Запит #(\S+)", prompt)[1]]
    return gemini_ok({
        k: "не визначено" if k == "target_department" and answer[k] is None else answer[k] or "" if k == "mentioned_deadline" else answer[k]
        for k in ANALYSIS
    })


def test_request_carries_the_prompt_the_schema_and_no_deprecated_parameters(gemini):
    gemini.answer = lambda _: gemini_ok(ANALYSIS)
    result = classify()

    [request] = gemini.requests
    assert request["path"].endswith("/models/gemini-3.6-flash:generateContent")
    assert request["key"] == "test-key"
    assert "треба звіт" in request["body"]["contents"][0]["parts"][0]["text"]
    assert "тріаж-аналітик" in request["body"]["systemInstruction"]["parts"][0]["text"]
    config = request["body"]["generationConfig"]
    assert config["responseMimeType"] == "application/json"
    assert "temperature" not in config
    schema = json.dumps(config, ensure_ascii=False)
    assert all(c.value in schema for c in Category)

    assert result.processing_status is ProcessingStatus.OK
    assert result.category is Category.REPORT_ANALYTICS
    assert result.raw_text == "треба звіт"


def test_thinking_tokens_count_as_output(gemini):
    gemini.answer = lambda _: gemini_ok(ANALYSIS)
    classify()
    assert llm_client.usage == {"prompt": 100, "output": 320, "calls": 1}


@pytest.mark.parametrize("first", [
    gemini_error(429, "RESOURCE_EXHAUSTED", "You exceeded your current quota"),
    gemini_error(503, "UNAVAILABLE", "The model is overloaded"),
    gemini_ok('{"language": "uk", "short_summary": "обрі', finish="MAX_TOKENS"),
])
def test_quota_server_error_and_cut_answer_are_retried(gemini, first):
    answers = [first, gemini_ok(ANALYSIS)]
    gemini.answer = lambda _: answers.pop(0)
    assert classify().processing_status is ProcessingStatus.OK
    assert len(gemini.requests) == 2


@pytest.mark.parametrize("error", [
    gemini_error(400, "INVALID_ARGUMENT", "API key not valid. Please pass a valid API key."),
    gemini_error(404, "NOT_FOUND", "models/none is not found"),
])
def test_wrong_key_or_model_is_not_retried(gemini, error):
    gemini.answer = lambda _: error
    result = classify()
    assert len(gemini.requests) == 1
    assert result.processing_status is ProcessingStatus.FALLBACK
    assert error[1]["error"]["message"] in result.error


def test_blocked_answer_becomes_a_visible_fallback(gemini):
    gemini.answer = lambda _: (200, {"promptFeedback": {"blockReason": "PROHIBITED_CONTENT"}})
    result = classify()
    assert len(gemini.requests) == 3  # число з README, а не константа з коду
    assert result.processing_status is ProcessingStatus.FALLBACK
    assert "порожня відповідь" in result.error


def test_replayed_answers_give_the_saved_files_and_the_second_run_is_free(gemini):
    gemini.answer = replay
    run()
    assert len(gemini.requests) == 19  # 18 запитів і одна дедуплікація
    for name in ("output.json", "report.csv"):
        assert (main.OUTPUT_DIR / name).read_text("utf-8") == (SAVED / name).read_text("utf-8"), name
    # Рядок про модель з'явився після збереженого прогону, решта звіту та сама.
    source = "> Модель: `gemini-3.6-flash`, промпт v3.\n\n"
    report = (main.OUTPUT_DIR / "report.md").read_text("utf-8")
    assert source in report
    assert report.replace(source, "") == (SAVED / "report.md").read_text("utf-8")

    run()
    assert len(gemini.requests) == 19
    assert (main.OUTPUT_DIR / "output.json").read_text("utf-8") == (SAVED / "output.json").read_text("utf-8")


def test_failed_request_stays_in_the_output_and_is_tried_again_next_time(gemini):
    def no_quota_for_one(body):
        if "REQ-005" in body["contents"][0]["parts"][0]["text"].split("\n")[0]:
            return gemini_error(429, "RESOURCE_EXHAUSTED", "quota")
        return replay(body)

    gemini.answer = no_quota_for_one
    run()
    rows = json.loads((main.OUTPUT_DIR / "output.json").read_text("utf-8"))
    assert [r["id"] for r in rows if r["processing_status"] == "fallback"] == ["REQ-005"]
    assert "## Помилки обробки (1)" in (main.OUTPUT_DIR / "report.md").read_text("utf-8")

    gemini.answer = replay
    before = len(gemini.requests)
    run()
    assert len(gemini.requests) - before <= 2  # лише REQ-005 і дедуплікація
    assert (main.OUTPUT_DIR / "output.json").read_text("utf-8") == (SAVED / "output.json").read_text("utf-8")


def test_run_that_failed_completely_keeps_the_previous_files(gemini):
    gemini.answer = lambda _: gemini_error(400, "INVALID_ARGUMENT", "API key not valid.")
    main.OUTPUT_DIR.mkdir()
    (main.OUTPUT_DIR / "output.json").write_text("попередній результат", "utf-8")
    with pytest.raises(RuntimeError, match="API key not valid"):
        run()
    assert (main.OUTPUT_DIR / "output.json").read_text("utf-8") == "попередній результат"


def test_search_for_duplicates_is_retried(gemini):
    errors = [gemini_error(429, "RESOURCE_EXHAUSTED", "quota"), gemini_error(503, "UNAVAILABLE", "overloaded")]
    gemini.answer = lambda body: errors.pop(0) if is_dedup(body) and errors else replay(body)
    run()
    assert len(gemini.requests) == 18 + 3
    assert written("output.json") == (SAVED / "output.json").read_text("utf-8")
    assert "не завершено" not in written("report.md")


def test_failed_search_for_duplicates_is_visible_and_repeated_next_time(gemini, capsys):
    gemini.answer = lambda body: gemini_error(503, "UNAVAILABLE", "overloaded") if is_dedup(body) else replay(body)
    run()
    assert len(gemini.requests) == 18 + 3
    rows = json.loads(written("output.json"))
    assert len(rows) == 18 and not any(r["related_request_ids"] for r in rows)
    assert "Пошук дублікатів не завершено" in written("report.md")
    assert "overloaded" in capsys.readouterr().out

    gemini.answer = replay
    run()
    assert len(gemini.requests) == 18 + 3 + 1  # класифікація вже в кеші
    assert written("output.json") == (SAVED / "output.json").read_text("utf-8")
    assert "не завершено" not in written("report.md")


def test_partial_search_for_duplicates_is_not_cached(gemini):
    results = [make(id=f"REQ-{i}", short_summary=f"Задача {i}") for i in range(160)]  # дві групи: 150 і 10
    second_group_works = False

    def answer(body):
        if "REQ-151:" not in prompt_of(body):
            return gemini_ok({"groups": [{"request_ids": ["REQ-0", "REQ-1"]}]})
        if second_group_works:
            return gemini_ok({"groups": [{"request_ids": ["REQ-151", "REQ-152"]}]})
        return gemini_error(400, "INVALID_ARGUMENT", "no")

    gemini.answer = answer
    main.OUTPUT_DIR.mkdir()
    assert asyncio.run(main.dedup_groups(results)) == ([["REQ-0", "REQ-1"]], False)
    second_group_works = True
    everything = ([["REQ-0", "REQ-1"], ["REQ-151", "REQ-152"]], True)
    assert asyncio.run(main.dedup_groups(results)) == everything
    before = len(gemini.requests)
    assert asyncio.run(main.dedup_groups(results)) == everything
    assert len(gemini.requests) == before


def test_second_run_is_free_when_there_are_no_duplicates(gemini):
    gemini.answer = lambda body: gemini_ok({"groups": []}) if is_dedup(body) else replay(body)
    run()
    run()
    assert len(gemini.requests) == 19


def test_no_cache_asks_again_only_about_the_chosen_messages(gemini, monkeypatch):
    gemini.answer = replay
    run()

    def surer(body):
        code, answer = replay(body)
        part = answer["candidates"][0]["content"]["parts"][0]
        part["text"] = part["text"].replace('"confidence": 0.4', '"confidence": 0.5')
        return code, answer

    gemini.answer = surer
    monkeypatch.setattr(sys, "argv", ["main.py", "--no-cache", "--only", "REQ-002"])
    main.main()
    assert len(gemini.requests) == 19 + 2  # REQ-002 і пошук дублікатів
    assert [(r["id"], r["confidence"]) for r in json.loads(written("output.json"))] == [("REQ-002", 0.5)]

    run()
    assert len(gemini.requests) == 19 + 2  # відповіді про решту лишилися в кеші
    assert {r["id"]: r["confidence"] for r in json.loads(written("output.json"))}["REQ-002"] == 0.5

    monkeypatch.setattr(sys, "argv", ["main.py", "--no-cache"])
    main.main()
    assert len(gemini.requests) == 19 + 2 + 19
