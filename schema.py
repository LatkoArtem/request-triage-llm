"""
Структура одного класифікованого запиту.

`RequestAnalysis` — це рівно те, що ми просимо в LLM (вона ж response_schema).
`ClassifiedRequest` додає зверху поля, які LLM не бачить і не вигадує:
початковий id/channel/timestamp/raw_text та службовий статус обробки.

Навіщо кожне поле — у README, розділ "What comes out".
"""

from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field, field_serializer, field_validator


class Category(str, Enum):
    AUTOMATION = "автоматизація"
    INTEGRATION = "інтеграція"
    REPORT_ANALYTICS = "звіт/аналітика"
    BUG_SUPPORT = "баг/підтримка"
    QUESTION_CONSULTATION = "питання/консультація"
    OUT_OF_SCOPE = "поза скоупом"


class Priority(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class Department(str, Enum):
    """
    Контрольований словник замість вільного рядка: інакше на один і той самий
    відділ модель дає "Продажі" / "відділ продажів" / "Sales", і агрегати
    в звіті розсипаються на три різні рядки.
    UNKNOWN серіалізується в JSON як null (див. field_serializer нижче).
    """

    MARKETING = "маркетинг"
    SALES = "продажі"
    ANALYTICS = "аналітика"
    PM = "PM"
    HR = "HR"
    SMM = "SMM"
    CONTENT = "контент"
    FINANCE = "фінанси/бухгалтерія"
    SUPPORT_IT = "підтримка/IT"
    UNKNOWN = "не визначено"


class Language(str, Enum):
    UK = "uk"
    EN = "en"
    MIXED = "mixed"


class ProcessingStatus(str, Enum):
    OK = "ok"
    FALLBACK = "fallback"
    DEMO = "demo"  # заповнили правила з demo.py, а не модель


class RequestAnalysis(BaseModel):
    """Те, що повертає LLM. Порядок полів — це порядок "міркування" моделі."""

    language: Language
    short_summary: str = Field(description="Суть одним реченням")
    category: Category
    target_department: Department
    requested_actions: list[str] = Field(
        default_factory=list, description="Конкретні дії, про які просять; може бути порожнім"
    )
    mentioned_deadline: str = Field(
        default="", description="Дедлайн дослівно з тексту, або порожній рядок"
    )
    priority: Priority
    priority_reason: str = Field(description="Одне речення: чому саме такий пріоритет")
    needs_clarification: bool = Field(
        description="True, якщо запит надто розмитий, щоб брати в роботу як є"
    )
    clarifying_questions: list[str] = Field(
        default_factory=list, description="Що спитати в замовника; порожньо, якщо все ясно"
    )
    confidence: float = Field(description="0.0-1.0 — наскільки модель впевнена в класифікації")

    @field_validator("confidence")
    @classmethod
    def _clamp(cls, v: float) -> float:
        # Модель зрідка віддає 1.2 або -0. Клампимо замість того, щоб палити
        # ще один retry на формально невалідному, але змістовно ок відповіді.
        return min(1.0, max(0.0, v))

    # Зворотні перетворення до серіалізаторів нижче: завдяки їм output.json
    # можна прочитати назад у модель без ручного мапінгу — на цьому тримається
    # кеш прогонів.
    @field_validator("target_department", mode="before")
    @classmethod
    def _dept_from_null(cls, v):
        return Department.UNKNOWN if v is None else v

    @field_validator("mentioned_deadline", mode="before")
    @classmethod
    def _deadline_from_null(cls, v):
        return "" if v is None else v

    @field_serializer("target_department")
    def _dept_to_null(self, v: Department) -> Optional[str]:
        return None if v is Department.UNKNOWN else v.value

    @field_serializer("mentioned_deadline")
    def _deadline_to_null(self, v: str) -> Optional[str]:
        return v.strip() or None


class ClassifiedRequest(RequestAnalysis):
    id: str
    channel: str
    timestamp: str
    raw_text: str
    related_request_ids: list[str] = Field(
        default_factory=list, description="Заповнюється другим проходом (дедуплікація)"
    )
    processing_status: ProcessingStatus = ProcessingStatus.OK
    error: Optional[str] = None


def fallback_request(row: dict, error: str) -> ClassifiedRequest:
    """
    Запит, який не вдалось обробити навіть після ретраїв, не має зникати
    з вивантаження — він потрапляє в output.json і в окрему секцію звіту.
    """
    return ClassifiedRequest(
        id=row["id"],
        channel=row.get("channel", ""),
        timestamp=row.get("timestamp", ""),
        raw_text=row.get("raw_text", ""),
        language=Language.UK,
        short_summary="[не вдалось класифікувати автоматично]",
        category=Category.QUESTION_CONSULTATION,
        target_department=Department.UNKNOWN,
        requested_actions=[],
        priority=Priority.MEDIUM,
        priority_reason="Пріоритет не визначено: помилка обробки, потрібен ручний розбір.",
        needs_clarification=True,
        clarifying_questions=["Потрібен ручний розбір: автоматична класифікація не спрацювала."],
        confidence=0.0,
        processing_status=ProcessingStatus.FALLBACK,
        error=error,
    )
