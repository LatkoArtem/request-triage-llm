"""
Обгортка над Gemini: один raw_text -> один ClassifiedRequest.

Ключові рішення:
- schema-constrained generation (response_schema): API сам відхиляє відповідь
  неправильної форми, тому нам не треба вигрібати JSON регулярками;
- temperature=0: класифікація — не творча задача, недетермінізм тут шкодить;
- ретраї з backoff на транзієнтні помилки (429 на free tier — це норма),
  і один повторний прохід, якщо pydantic усе ж не прийняв відповідь;
- після цього — fallback-запис, а не виняток: один поганий рядок не має
  валити весь батч.
"""

import asyncio
import os
import random

from dotenv import load_dotenv
from google import genai
from google.genai import types
from pydantic import BaseModel, ValidationError

from schema import ClassifiedRequest, RequestAnalysis, fallback_request

load_dotenv()

MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
MAX_ATTEMPTS = 3

_client: genai.Client | None = None


def get_client() -> genai.Client:
    global _client
    if _client is None:
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY не заданий — скопіюй .env.example у .env")
        _client = genai.Client(api_key=api_key)
    return _client


SYSTEM_PROMPT = """\
Ти — тріаж-аналітик AI-юніту продуктової компанії. До вас приходять запити від \
внутрішніх команд (маркетинг, продажі, аналітика, PM, HR, SMM, контент, бухгалтерія, \
підтримка) у вільній формі. Твоя задача — розібрати один такий запит на структуровані поля.

КАТЕГОРІЯ (обирай рівно одну, за головною суттю запиту):
- "автоматизація" — просять замінити ручну рутину скриптом/сервісом/ботом усередині \
одного процесу: генерація текстів, обробка документів, скринінг резюме, моніторинг, дайджести.
- "інтеграція" — суть саме в тому, щоб зв'язати дві конкретні системи між собою \
(Slack↔PlanFix, CRM↔BigQuery). Якщо названі дві системи і треба потік даних між ними — це інтеграція, \
навіть якщо мета — прибрати ручну роботу.
- "звіт/аналітика" — просять дані, цифри, вивантаження, дашборд, регулярний звіт.
- "баг/підтримка" — щось уже працювало і зламалось, або працює неправильно.
- "питання/консультація" — питають думку, оцінку реалістичності, "чи можна взагалі"; \
впроваджувати зараз нічого не треба.
- "поза скоупом" — задача не для AI-юніту взагалі: закупівлі, HR-адмін, подяки, флуд, \
організаційні питання.

Межові випадки:
- Автоматизація, яка ще й кладе результат у зовнішню систему → дивись, що є ядром задачі. \
"Робити саммарі дзвінків І класти в PlanFix" — ядро це генерація саммарі, отже "автоматизація".
- Дашборд/звіт, який ще й пояснює аномалії природною мовою → "звіт/аналітика".
- "Це баг чи так і має бути?" про наш продукт → "баг/підтримка".
- Подяка, флуд, "все працює супер" → "поза скоупом", requested_actions порожній, \
needs_clarification=false.

ВІДДІЛ (target_department): відділ-ЗАМОВНИК, не виконавець. Обирай зі списку. Якщо з тексту \
не видно — "не визначено". Не вгадуй за каналом чи тоном.

ПРІОРИТЕТ:
- high — явний дедлайн "сьогодні/завтра", слова "терміново/горить/ASAP", CAPS LOCK, \
або зламаний продакшн-процес, який блокує роботу людей чи гроші.
- medium — є конкретна потреба і приблизний строк ("до кінця місяця"), або відчутна \
ручна рутина, але ніщо не горить.
- low — "не горить", ідея на майбутнє, теоретичне питання, подяка, дрібниця.
Тон важить, але сам по собі не робить high: "дуже треба" без дедлайну і без блокера — це medium.

requested_actions: конкретні дії дієсловами ("вивантажити список контрагентів за травень"), \
а не переказ запиту. Якщо в одному повідомленні дві різні задачі — це два окремі елементи. \
Якщо не просять нічого робити — порожній список.

needs_clarification=true тільки тоді, коли запит НЕМОЖЛИВО взяти в роботу як є: незрозуміло \
ні що робити, ні для чого. Якщо суть ясна, а деталі можна уточнити по ходу — false. \
Якщо true — обов'язково дай 2-3 конкретні clarifying_questions.

mentioned_deadline — дослівно з тексту ("сьогодні до вечора", "до кінця місяця"). \
Не вигадуй і не нормалізуй у дату. Немає — порожній рядок.

confidence — твоя реальна впевненість у полях category і priority. Нижче 0.6, \
якщо запит неоднозначний.

Пиши всі текстові поля українською, незалежно від мови оригіналу.\
"""

USER_TEMPLATE = """\
Запит #{request_id} (канал: {channel}, час: {timestamp})
\"\"\"
{raw_text}
\"\"\"
"""

_CONFIG = types.GenerateContentConfig(
    system_instruction=SYSTEM_PROMPT,
    response_mime_type="application/json",
    response_schema=RequestAnalysis,
    temperature=0.0,
)

# Скільки токенів спалив прогін — щоб у README були реальні цифри, а не здогадки.
usage = {"prompt": 0, "output": 0, "calls": 0}


def _is_transient(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(m in text for m in ("429", "resource_exhausted", "500", "503", "unavailable", "timeout", "deadline"))


async def _generate(prompt: str) -> RequestAnalysis:
    resp = await get_client().aio.models.generate_content(
        model=MODEL, contents=prompt, config=_CONFIG
    )
    if resp.usage_metadata:
        usage["prompt"] += resp.usage_metadata.prompt_token_count or 0
        usage["output"] += resp.usage_metadata.candidates_token_count or 0
        usage["calls"] += 1

    # .parsed вже провалідований SDK через response_schema; якщо він None
    # (обрізана відповідь, safety-блок) — парсимо текст самі й даємо pydantic
    # шанс сказати, що саме не так.
    if resp.parsed is not None:
        return resp.parsed
    if not resp.text:
        raise ValueError("порожня відповідь моделі")
    return RequestAnalysis.model_validate_json(resp.text)


async def classify_request(row: dict) -> ClassifiedRequest:
    """Класифікує один рядок CSV. Ніколи не кидає виняток — у гіршому разі fallback."""
    prompt = USER_TEMPLATE.format(
        request_id=row["id"],
        channel=row.get("channel", "?"),
        timestamp=row.get("timestamp", "?"),
        raw_text=(row.get("raw_text") or "").strip() or "[порожнє повідомлення]",
    )

    last_error = "невідома помилка"
    for attempt in range(MAX_ATTEMPTS):
        try:
            analysis = await _generate(prompt)
            # dict(model), а не model_dump(): останній прогнав би поля через
            # field_serializer і перетворив "не визначено" на None, який
            # конструктор ClassifiedRequest вже не прийме.
            return ClassifiedRequest(
                **dict(analysis),
                id=row["id"],
                channel=row.get("channel", ""),
                timestamp=row.get("timestamp", ""),
                raw_text=row.get("raw_text", ""),
            )
        except ValidationError as e:
            last_error = f"невалідна структура: {e.errors()[0]['msg'] if e.errors() else e}"
        except Exception as e:  # мережа, rate limit, safety-блок
            last_error = f"{type(e).__name__}: {e}"
            if not _is_transient(e) and attempt == MAX_ATTEMPTS - 1:
                break

        if attempt < MAX_ATTEMPTS - 1:
            # Експоненційний backoff + джитер: під час 429 усі задачі інакше
            # прокидаються одночасно і знову вбивають квоту.
            await asyncio.sleep(2**attempt + random.random())

    return fallback_request(row, last_error)


# --- Другий прохід: дедуплікація --------------------------------------------
# У реальному інбоксі одну й ту саму задачу просять кілька людей з різних
# каналів (у нашому семплі REQ-013 — це той самий Google Ads звіт, що й REQ-001).
# Це неможливо побачити, класифікуючи запити поодинці, тому робимо окремий
# прохід по вже готових summary: один виклик на весь батч, дешево.

class _DuplicateGroup(BaseModel):
    request_ids: list[str]


class _DuplicateGroups(BaseModel):
    groups: list[_DuplicateGroup]


_DEDUP_PROMPT = """\
Нижче — список запитів до AI-юніту. Знайди групи, які просять фактично ОДНЕ Й ТЕ САМЕ \
(та сама задача, той самий артефакт), навіть якщо сформульовані по-різному або прийшли \
від різних людей.

Не групуй запити лише за схожою темою чи спільною системою. "Дашборд по BigQuery" і \
"саммарі експорту з BigQuery" — це РІЗНІ задачі. Групуй тільки тоді, коли виконання \
одного запиту фактично закриває інший.

Поверни лише групи з двох і більше id. Якщо дублікатів немає — порожній список.

{listing}
"""


async def link_duplicates(results: list[ClassifiedRequest]) -> None:
    """Проставляє related_request_ids на місці. Помилка тут не критична — просто пропускаємо."""
    listing = "\n".join(f"{r.id}: {r.short_summary}" for r in results)
    try:
        resp = await get_client().aio.models.generate_content(
            model=MODEL,
            contents=_DEDUP_PROMPT.format(listing=listing),
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=_DuplicateGroups,
                temperature=0.0,
            ),
        )
        if resp.usage_metadata:
            usage["prompt"] += resp.usage_metadata.prompt_token_count or 0
            usage["output"] += resp.usage_metadata.candidates_token_count or 0
            usage["calls"] += 1
        groups = resp.parsed or _DuplicateGroups.model_validate_json(resp.text or "{}")
    except Exception as e:
        print(f"  ! дедуплікацію пропущено: {type(e).__name__}: {e}")
        return

    by_id = {r.id: r for r in results}
    for group in groups.groups:
        ids = [i for i in group.request_ids if i in by_id]
        for rid in ids:
            by_id[rid].related_request_ids = [other for other in ids if other != rid]
