"""
Обгортка над Gemini: один raw_text -> один ClassifiedRequest.

Ключові рішення:
- schema-constrained generation (response_schema): API сам відхиляє відповідь
  неправильної форми, тому нам не треба вигрібати JSON регулярками;
- до трьох спроб із backoff, якщо квоту вичерпано (429), впала мережа або
  сервер, чи pydantic не прийняв відповідь. Решта 4xx повтором не лікується,
  тому спроба одна;
- після цього — fallback-запис, а не виняток: один поганий рядок не має
  валити весь батч. Виняток лише SetupError: з хибним ключем чи моделлю впаде
  кожен рядок, тому прогін зупиняється на першому. Пошук дублікатів
  повторюється так само, а його остаточний збій видно у звіті.
"""

import asyncio
import os
import random
import time
from collections import deque

from dotenv import load_dotenv
from google import genai
from google.genai import errors, types
from pydantic import BaseModel, ValidationError

from schema import ClassifiedRequest, RequestAnalysis, fallback_request

load_dotenv()

try:
    # Якщо в оточенні стоїть aiodns, aiohttp бере асинхронний DNS-резолвер,
    # який на Windows не бачить системних DNS-серверів і валить кожен async-виклик
    # у "Could not contact DNS servers" (синхронний при цьому працює).
    # У чистому venv з requirements.txt aiodns немає і рядок нічого не робить.
    import aiohttp.connector
    import aiohttp.resolver

    aiohttp.connector.DefaultResolver = aiohttp.resolver.ThreadedResolver
except ImportError:
    pass

# "or", а не другий аргумент getenv: порожній рядок у .env теж означає типове значення.
MODEL = os.getenv("GEMINI_MODEL") or "gemini-3.6-flash"
MAX_ATTEMPTS = 3

# Версія промпту входить у ключ кешу. Поки вона не змінена після правки
# SYSTEM_PROMPT, прогін мовчки перевикористовує старі класифікації — я на
# цьому вже спіймався, тому тримаю константу поруч із самим промптом.
PROMPT_VERSION = "v3"

_client: genai.Client | None = None


def get_client() -> genai.Client:
    global _client
    if _client is None:
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            raise RuntimeError(
                "GEMINI_API_KEY не заданий. Ключ береться в Google AI Studio "
                "і вписується у файл .env — шаблон лежить у .env.example. "
                "Подивитись без ключа: python main.py --demo"
            )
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

ВІДДІЛ (target_department): відділ-ЗАМОВНИК, не виконавець.
Якщо відділ названий прямо ("у відділі продажів", "в HR хочемо", "Аналітика хоче") — став його.
Якщо не названий, але однозначно випливає з предмета запиту — теж став. Орієнтири:
- Google Ads, реклама, кампанії, згадки про бренд, моніторинг репутації → маркетинг
- дзвінки з клієнтами, угоди, CRM, комерційні пропозиції → продажі
- BigQuery, дашборди, метрики, звітність по бізнес-показниках → аналітика
- резюме, вакансії, скринінг кандидатів, онбординг → HR
- статті, блог, тексти, tone of voice, інтерв'ю → контент
- пости й креативи для соцмереж, відео для соцмереж → SMM
- рахунки, інвойси, контрагенти, витрати, бюджети → фінанси/бухгалтерія
- канал #support, тікети, звернення користувачів, наші внутрішні сервіси → підтримка/IT
"не визначено" став тільки тоді, коли з тексту не видно ні відділу, ні предмета — як у \
"нам би табличку якусь". Не вгадуй за каналом (Slack/Telegram/Email) чи за тоном.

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

mentioned_deadline — тільки конкретний строк, дослівно з тексту: "сьогодні до вечора", \
"до кінця місяця", "до п'ятниці", "щопонеділка". Не вигадуй і не нормалізуй у дату.
Оцінки терміновості — "не горить", "терміново", "ГОРИТЬ", "asap", "коли буде час" — \
це НЕ дедлайн. Вони впливають на priority, але в це поле не потрапляють.
Немає конкретного строку — порожній рядок.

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

# temperature тут навмисно немає: для Gemini 3.5 Flash і новіших параметр застарів,
# і документація просить прибрати його з усіх запитів:
# https://aistudio.google.com/docs/whats-new-gemini-3.6
_CONFIG = types.GenerateContentConfig(
    system_instruction=SYSTEM_PROMPT,
    response_mime_type="application/json",
    response_schema=RequestAnalysis,
)

# Скільки токенів спалив прогін.
usage = {"prompt": 0, "output": 0, "calls": 0}


def _count_usage(resp: types.GenerateContentResponse) -> None:
    meta = resp.usage_metadata
    if meta:
        usage["prompt"] += meta.prompt_token_count or 0
        # Міркування моделі оплачуються як вихідні токени, але лежать в окремому полі.
        usage["output"] += (meta.candidates_token_count or 0) + (meta.thoughts_token_count or 0)
        usage["calls"] += 1


class _RpmLimiter:
    """
    Клієнтський ліміт запитів на хвилину.

    Ретраї з backoff самі по собі 429 переживають, але на великому обсязі це
    погана стратегія: ми б'ємось у стелю квоти, отримуємо 429, чекаємо, б'ємось
    знову. Половина викликів іде в нікуди, а частина рядків доходить до
    fallback просто тому, що витратила всі спроби на очікування.
    Дешевше не перевищувати ліміт, ніж реагувати на його перевищення.

    RPM=0 вимикає обмеження.
    """

    def __init__(self, rpm: int):
        self.rpm = rpm
        self._calls: deque[float] = deque()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        if self.rpm <= 0:
            return
        # Лок тримається і під час сну — так черга залишається FIFO і дві
        # задачі не проскакують крізь одне й те саме вільне місце.
        async with self._lock:
            while True:
                now = time.monotonic()
                while self._calls and now - self._calls[0] >= 60:
                    self._calls.popleft()
                if len(self._calls) < self.rpm:
                    self._calls.append(now)
                    return
                await asyncio.sleep(60 - (now - self._calls[0]) + 0.05)


limiter = _RpmLimiter(int(os.getenv("RPM") or 15))


def _is_permanent(exc: Exception) -> bool:
    return isinstance(exc, errors.ClientError) and exc.code not in (408, 429)


class SetupError(RuntimeError):
    """Google відхилив ключ, доступ, оплату чи модель. Наступні запити впадуть так само."""


def _is_setup_error(exc: Exception) -> bool:
    # Коди: https://aistudio.google.com/docs/api-errors. Хибний ключ приходить і як 401,
    # і як 400 «API key not valid», а звичайний 400 стосується лише одного запиту.
    if not isinstance(exc, errors.ClientError):
        return False
    text = str(exc).lower()
    return exc.code in (401, 402, 403, 404) or "api key" in text or "failed_precondition" in text


async def _generate(prompt: str, config: types.GenerateContentConfig = _CONFIG) -> BaseModel:
    """Один виклик моделі. Повертає об'єкт класу config.response_schema."""
    await limiter.acquire()
    resp = await get_client().aio.models.generate_content(
        model=MODEL, contents=prompt, config=config
    )
    _count_usage(resp)

    # .parsed вже провалідований SDK через response_schema; якщо він None
    # (обрізана відповідь, safety-блок) — парсимо текст самі й даємо pydantic
    # шанс сказати, що саме не так.
    if resp.parsed is not None:
        return resp.parsed
    if not resp.text:
        raise ValueError("порожня відповідь моделі")
    return config.response_schema.model_validate_json(resp.text)


async def _with_retries(*args) -> BaseModel:
    """_generate до трьох разів. Якщо не вийшло, кидає останню помилку або SetupError."""
    for attempt in range(MAX_ATTEMPTS):
        try:
            return await _generate(*args)
        except Exception as e:  # мережа, rate limit, safety-блок, невалідна структура
            if _is_setup_error(e):
                raise SetupError(
                    "Gemini не приймає ключ або модель, прогін зупинено. Файли попереднього прогону не змінено.\n"
                    f"   {e}\n   Перевір GEMINI_API_KEY і GEMINI_MODEL={MODEL} у .env."
                ) from e
            if _is_permanent(e) or attempt == MAX_ATTEMPTS - 1:
                raise
        # Експоненційний backoff + джитер: під час 429 усі задачі інакше
        # прокидаються одночасно і знову вбивають квоту.
        await asyncio.sleep(2**attempt + random.random())


async def classify_request(row: dict) -> ClassifiedRequest:
    """Класифікує один рядок CSV. Кидає лише SetupError, решта збоїв стає fallback-записом."""
    prompt = USER_TEMPLATE.format(
        request_id=row["id"],
        channel=row.get("channel", "?"),
        timestamp=row.get("timestamp", "?"),
        raw_text=(row.get("raw_text") or "").strip() or "[порожнє повідомлення]",
    )

    try:
        analysis = await _with_retries(prompt)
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
    except SetupError:
        raise
    except ValidationError as e:
        return fallback_request(row, f"невалідна структура: {e.errors()[0]['msg'] if e.errors() else e}")
    except Exception as e:
        return fallback_request(row, f"{type(e).__name__}: {e}")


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


_DEDUP_CHUNK = 150

_DEDUP_CONFIG = types.GenerateContentConfig(
    response_mime_type="application/json",
    response_schema=_DuplicateGroups,
)


async def _dedup_chunk(chunk: list[ClassifiedRequest]) -> list[list[str]]:
    listing = "\n".join(f"{r.id}: {r.short_summary}" for r in chunk)
    answer = await _with_retries(_DEDUP_PROMPT.format(listing=listing), _DEDUP_CONFIG)
    return [g.request_ids for g in answer.groups]


async def find_duplicate_groups(results: list[ClassifiedRequest]) -> tuple[list[list[str]], bool]:
    """
    Шукає групи запитів, які просять одне й те саме. Друге значення — чи
    пройшли всі чанки: без нього порожній список після збою не відрізнити
    від «дублікатів немає».

    Ріжемо на чанки: весь інбокс в одному промпті — це і вихід за контекст на
    великих обсягах, і падіння якості (у списку на тисячі рядків модель
    перестає бачити пари). Ціна: дублікати, що потрапили в різні чанки,
    не знайдуться. Вхідний порядок тут допомагає — схожі запити зазвичай
    приходять близько в часі, а отже і в сусідніх рядках CSV.

    Помилка на цьому кроці не критична: основний результат уже є, тому після
    трьох спроб пропускаємо чанк і йдемо далі, а не валимо прогін. SetupError
    зупиняє його й тут: готові відповіді вже в кеші, а старі файли цілі.
    """
    chunks = [results[i : i + _DEDUP_CHUNK] for i in range(0, len(results), _DEDUP_CHUNK)]
    outcomes = await asyncio.gather(
        *(_dedup_chunk(c) for c in chunks), return_exceptions=True
    )

    groups = []
    for outcome in outcomes:
        if isinstance(outcome, SetupError):
            raise outcome
        if isinstance(outcome, BaseException):
            print(f"  ! чанк дедуплікації пропущено: {type(outcome).__name__}: {outcome}")
            continue
        groups.extend(outcome)
    return groups, not any(isinstance(o, BaseException) for o in outcomes)


def apply_duplicate_groups(results: list[ClassifiedRequest], groups: list[list[str]]) -> None:
    by_id = {r.id: r for r in results}
    for group in groups:
        ids = [i for i in group if i in by_id]
        for rid in ids:
            by_id[rid].related_request_ids = [other for other in ids if other != rid]
