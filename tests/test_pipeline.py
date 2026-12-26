"""
Офлайн-перевірка логіки: без мережі й без ключа.

Перевіряє те, що реально може зламатись мовчки: серіалізацію схеми,
агрегати звіту, поведінку на невалідній відповіді LLM і на 429.
"""

import asyncio
import json
from types import SimpleNamespace

import llm_client
import main
from integrations import build_digest
from report import build_csv, build_report
from schema import (
    Category,
    ClassifiedRequest,
    Department,
    Language,
    Priority,
    ProcessingStatus,
    RequestAnalysis,
    fallback_request,
)

ROW = {"id": "REQ-001", "channel": "Slack", "timestamp": "2026-06-08 09:14", "raw_text": "треба звіт"}


def make(**overrides) -> ClassifiedRequest:
    base = dict(
        id="REQ-000",
        channel="Slack",
        timestamp="2026-06-08 09:00",
        raw_text="текст",
        language=Language.UK,
        short_summary="Коротка суть",
        category=Category.AUTOMATION,
        target_department=Department.MARKETING,
        requested_actions=["зробити щось"],
        priority=Priority.MEDIUM,
        priority_reason="бо так",
        needs_clarification=False,
        confidence=0.9,
    )
    return ClassifiedRequest(**{**base, **overrides})


def test_unknown_department_serializes_to_null():
    data = make(target_department=Department.UNKNOWN).model_dump(mode="json")
    assert data["target_department"] is None, data["target_department"]
    assert make().model_dump(mode="json")["target_department"] == "маркетинг"


def test_empty_deadline_serializes_to_null():
    assert make().model_dump(mode="json")["mentioned_deadline"] is None
    assert make(mentioned_deadline="  до п'ятниці ").model_dump(mode="json")["mentioned_deadline"] == "до п'ятниці"


def test_confidence_is_clamped():
    # Модель зрідка віддає значення поза [0,1] — це не привід палити retry.
    assert make(confidence=1.4).confidence == 1.0
    assert make(confidence=-0.2).confidence == 0.0


def test_report_aggregates():
    results = [
        make(id="A", category=Category.AUTOMATION, priority=Priority.HIGH, mentioned_deadline="сьогодні"),
        make(id="B", category=Category.AUTOMATION, priority=Priority.LOW),
        make(
            id="C",
            category=Category.OUT_OF_SCOPE,
            target_department=Department.UNKNOWN,
            needs_clarification=True,
            clarifying_questions=["Що саме треба?"],
            confidence=0.3,
        ),
    ]
    md = build_report(results)
    assert "Усього запитів: **3**" in md
    assert "- автоматизація: 2" in md
    assert "- інтеграція: 0" in md          # порожні категорії теж видно
    assert "- high: 1" in md
    assert "- не визначено: 1" in md
    assert "## Потребують уточнення (1)" in md
    assert "Що саме треба?" in md
    assert "(дедлайн: сьогодні)" in md
    assert "## Низька впевненість моделі (1)" in md

    rows = build_csv(results).strip().split("\n")
    assert len(rows) == 4, rows                       # заголовок + 3
    assert rows[0].startswith("id,channel")
    assert "ProcessingStatus" not in build_csv(results)  # enum'и мають бути значеннями


def test_confidence_under_the_limit_from_the_readme_gets_a_section():
    section = build_report([make(id="A", confidence=0.59), make(id="B", confidence=0.6)]).split("## Низька впевненість")[1]
    assert section.startswith(" моделі (1)") and "**A** (0.59)" in section and "**B**" not in section


def test_duplicate_section():
    results = [
        make(id="A", related_request_ids=["B"]),
        make(id="B", related_request_ids=["A"]),
    ]
    md = build_report(results)
    assert "## Схоже на дублікати (1)" in md
    assert "A, B" in md


def test_fallback_row_is_visible_not_swallowed():
    r = fallback_request(ROW, "429 RESOURCE_EXHAUSTED")
    assert r.processing_status is ProcessingStatus.FALLBACK
    assert r.needs_clarification is True
    md = build_report([r])
    assert "## Помилки обробки (1)" in md
    assert "429" in md
    assert json.loads(json.dumps(r.model_dump(mode="json"), ensure_ascii=False))["id"] == "REQ-001"


def test_digest_mentions_urgent_and_unclear():
    text = build_digest([
        make(id="A", priority=Priority.HIGH),
        make(id="B", needs_clarification=True),
    ])
    assert "🔥 Терміново (1)" in text and "A —" in text
    assert "❓ Потребують уточнення (1)" in text and "B —" in text


def test_invalid_llm_output_falls_back_after_retries(monkeypatch):
    calls = 0

    async def broken(_prompt):
        nonlocal calls
        calls += 1
        return RequestAnalysis.model_validate_json('{"nonsense": true}')  # ValidationError

    monkeypatch.setattr(llm_client, "_generate", broken)
    monkeypatch.setattr(llm_client, "MAX_ATTEMPTS", 2)
    result = asyncio.run(llm_client.classify_request(ROW))
    assert calls == 2, calls
    assert result.processing_status is ProcessingStatus.FALLBACK
    assert "невалідна структура" in (result.error or "")


def test_transient_error_is_retried_then_succeeds(monkeypatch):
    calls = 0

    async def flaky(_prompt):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("429 RESOURCE_EXHAUSTED: quota")
        return RequestAnalysis(
            language=Language.UK,
            short_summary="ок",
            category=Category.REPORT_ANALYTICS,
            target_department=Department.ANALYTICS,
            requested_actions=["зробити звіт"],
            priority=Priority.MEDIUM,
            priority_reason="є потреба, дедлайну немає",
            needs_clarification=False,
            confidence=0.8,
        )

    monkeypatch.setattr(llm_client, "_generate", flaky)
    result = asyncio.run(llm_client.classify_request(ROW))
    assert calls == 2, calls
    assert result.processing_status is ProcessingStatus.OK
    assert result.id == "REQ-001" and result.raw_text == "треба звіт"
    assert result.category is Category.REPORT_ANALYTICS


def test_contradictions_catch_broken_records_without_gold_labels():
    from report import find_contradictions

    clean = [make(id="OK", requested_actions=["зробити щось"])]
    assert find_contradictions(clean) == [], find_contradictions(clean)

    broken = [
        make(id="A", needs_clarification=True, clarifying_questions=[]),
        make(id="B", requested_actions=[]),
        make(id="C", category=Category.OUT_OF_SCOPE, priority=Priority.HIGH),
        make(id="D", mentioned_deadline="сьогодні", priority=Priority.LOW),
        # Дублікати з різними категоріями: помиляється або дедуплікація,
        # або класифікація — у будь-якому разі це треба побачити.
        make(id="E", related_request_ids=["F"], category=Category.AUTOMATION),
        make(id="F", related_request_ids=["E"], category=Category.INTEGRATION),
    ]
    flagged = {rid for rid, _ in find_contradictions(broken)}
    assert {"A", "B", "C", "D"} <= flagged, flagged
    assert "E, F" in flagged, flagged


def test_json_output_can_be_read_back():
    # На цьому тримається кеш: те, що ми записали в output.json, має
    # без ручного мапінгу читатись назад у модель (null -> "не визначено" тощо).
    original = make(target_department=Department.UNKNOWN, mentioned_deadline="")
    restored = ClassifiedRequest.model_validate(original.model_dump(mode="json"))
    assert restored == original


def test_cache_key_reacts_to_every_field_and_model(monkeypatch):
    base = dict(ROW)
    key = main.cache_key(base)
    assert main.cache_key(dict(base)) == key                       # стабільний
    for field in base:                                             # виправили будь-яке поле
        assert main.cache_key({**base, field: "інше"}) != key, field
    monkeypatch.setattr(main, "MODEL", "gemini-інша")
    assert main.cache_key(base) != key                             # модель змінили


def test_rpm_limiter_evicts_old_calls_and_can_be_disabled():
    import time

    limiter = llm_client._RpmLimiter(2)
    limiter._calls.extend([time.monotonic() - 61, time.monotonic() - 61])
    asyncio.run(limiter.acquire())  # обидва старіші за 60с — мають випасти з вікна
    assert len(limiter._calls) == 1, limiter._calls

    disabled = llm_client._RpmLimiter(0)
    asyncio.run(disabled.acquire())
    assert not disabled._calls


def test_rpm_limiter_waits_when_the_minute_is_full(monkeypatch):
    clock = [0.0]

    async def sleep(seconds):
        clock[0] += seconds

    monkeypatch.setattr(llm_client, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(asyncio, "sleep", sleep)
    limiter = llm_client._RpmLimiter(2)

    async def three_calls():
        started = []
        for _ in range(3):
            await limiter.acquire()
            started.append(clock[0])
        return started

    first, second, third = asyncio.run(three_calls())
    assert (first, second) == (0, 0)
    assert 60 <= third < 61
