"""Dataclasses for the SQLite layer."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Mapping


DEFAULT_CATEGORIES: tuple[str, ...] = (
    "Питание",
    "Еда для активистов",
    "Еда для организаторов",
    "Аренда кв",
    "Логистика",
    "Расходы кампуса",
    "Закуп меро",
    "Закуп на мероприятие",
    "Закуп мебели",
    "Вода",
    "Доставка",
    "Мероприятие",
    "Прочее",
)


def _row_get(row: Mapping[str, Any], key: str, default: Any = None) -> Any:
    """Safely reads a value from an SQLite row-like object."""

    try:
        value = row[key]
    except (KeyError, IndexError, TypeError):
        return default
    return default if value is None else value


def _parse_date(value: Any | None) -> date | None:
    """Converts a database value to ``date``."""

    if value in (None, ""):
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    return date.fromisoformat(str(value))


def _parse_datetime(value: Any | None) -> datetime | None:
    """Converts a database value to ``datetime``."""

    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))


def _parse_path(value: Any | None) -> Path | None:
    """Converts a stored filesystem path to ``Path``."""

    if value in (None, ""):
        return None
    return Path(str(value))


@dataclass(slots=True)
class User:
    """Telegram user profile stored in SQLite."""

    id: int
    telegram_id: str
    full_name: str
    pin_hash: str
    monthly_budget: float
    created_at: datetime | None = None
    last_active: datetime | None = None
    is_active: bool = True

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "User":
        """Builds a ``User`` from a SQLite row."""

        return cls(
            id=int(_row_get(row, "id")),
            telegram_id=str(_row_get(row, "telegram_id", "")),
            full_name=str(_row_get(row, "full_name", "")),
            pin_hash=str(_row_get(row, "pin_hash", "")),
            monthly_budget=float(_row_get(row, "monthly_budget", 0)),
            created_at=_parse_datetime(_row_get(row, "created_at")),
            last_active=_parse_datetime(_row_get(row, "last_active")),
            is_active=bool(int(_row_get(row, "is_active", 1))),
        )


@dataclass(slots=True)
class Report:
    """Monthly report stored in SQLite."""

    id: int
    user_id: int
    title: str | None
    period_start: date
    period_end: date | None
    status: str
    total_expenses: float
    budget: float
    balance: float
    created_at: datetime | None = None
    updated_at: datetime | None = None

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "Report":
        """Builds a ``Report`` from a SQLite row."""

        return cls(
            id=int(_row_get(row, "id")),
            user_id=int(_row_get(row, "user_id")),
            title=_row_get(row, "title"),
            period_start=_parse_date(_row_get(row, "period_start")) or date.today(),
            period_end=_parse_date(_row_get(row, "period_end")),
            status=str(_row_get(row, "status", "active")),
            total_expenses=float(_row_get(row, "total_expenses", 0)),
            budget=float(_row_get(row, "budget", 0)),
            balance=float(_row_get(row, "balance", 0)),
            created_at=_parse_datetime(_row_get(row, "created_at")),
            updated_at=_parse_datetime(_row_get(row, "updated_at")),
        )


@dataclass(slots=True)
class Expense:
    """Expense record with receipt metadata."""

    id: int
    report_id: int
    user_id: int
    expense_date: date
    category: str
    amount: float
    receipt_type: str | None = None
    article: str | None = None
    target_direction: str | None = None
    receipt_original_path: Path | None = None
    receipt_processed_path: Path | None = None
    ocr_raw_text: str | None = None
    ocr_confidence: float | None = None
    manually_edited: bool = False
    notes: str | None = None
    telegram_file_id: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "Expense":
        """Builds an ``Expense`` from a SQLite row."""

        return cls(
            id=int(_row_get(row, "id")),
            report_id=int(_row_get(row, "report_id")),
            user_id=int(_row_get(row, "user_id")),
            expense_date=_parse_date(_row_get(row, "expense_date")) or date.today(),
            category=str(_row_get(row, "category", "")),
            amount=float(_row_get(row, "amount", 0)),
            receipt_type=_row_get(row, "receipt_type") or None,
            article=_row_get(row, "article") or None,
            target_direction=_row_get(row, "target_direction") or None,
            receipt_original_path=_parse_path(_row_get(row, "receipt_original_path")),
            receipt_processed_path=_parse_path(_row_get(row, "receipt_processed_path")),
            ocr_raw_text=_row_get(row, "ocr_raw_text"),
            ocr_confidence=(
                float(_row_get(row, "ocr_confidence"))
                if _row_get(row, "ocr_confidence") is not None
                else None
            ),
            manually_edited=bool(int(_row_get(row, "manually_edited", 0))),
            notes=_row_get(row, "notes"),
            telegram_file_id=_row_get(row, "telegram_file_id"),
            created_at=_parse_datetime(_row_get(row, "created_at")),
            updated_at=_parse_datetime(_row_get(row, "updated_at")),
        )


@dataclass(slots=True)
class Category:
    """Category that belongs to one user."""

    id: int
    user_id: int
    name: str
    usage_count: int = 0
    last_used: datetime | None = None

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "Category":
        """Builds a ``Category`` from a SQLite row."""

        return cls(
            id=int(_row_get(row, "id")),
            user_id=int(_row_get(row, "user_id")),
            name=str(_row_get(row, "name", "")),
            usage_count=int(_row_get(row, "usage_count", 0)),
            last_used=_parse_datetime(_row_get(row, "last_used")),
        )


@dataclass(slots=True)
class ActivityLog:
    """Single audit log entry."""

    id: int
    user_id: int | None
    action: str
    details: str | None
    timestamp: datetime | None = None

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "ActivityLog":
        """Builds an ``ActivityLog`` from a SQLite row."""

        return cls(
            id=int(_row_get(row, "id")),
            user_id=(
                int(_row_get(row, "user_id"))
                if _row_get(row, "user_id") is not None
                else None
            ),
            action=str(_row_get(row, "action", "")),
            details=_row_get(row, "details"),
            timestamp=_parse_datetime(_row_get(row, "timestamp")),
        )


@dataclass(slots=True)
class PendingJob:
    """A durable retry job stored in SQLite."""

    id: int
    job_type: str
    status: str
    payload_json: str
    user_id: int | None = None
    report_id: int | None = None
    error_message: str | None = None
    attempts: int = 0
    next_retry_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    completed_at: datetime | None = None

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "PendingJob":
        """Builds a ``PendingJob`` from a SQLite row."""

        return cls(
            id=int(_row_get(row, "id")),
            job_type=str(_row_get(row, "job_type", "")),
            status=str(_row_get(row, "status", "pending")),
            user_id=(
                int(_row_get(row, "user_id"))
                if _row_get(row, "user_id") is not None
                else None
            ),
            report_id=(
                int(_row_get(row, "report_id"))
                if _row_get(row, "report_id") is not None
                else None
            ),
            payload_json=str(_row_get(row, "payload_json", "{}")),
            error_message=_row_get(row, "error_message"),
            attempts=int(_row_get(row, "attempts", 0)),
            next_retry_at=_parse_datetime(_row_get(row, "next_retry_at")),
            created_at=_parse_datetime(_row_get(row, "created_at")),
            updated_at=_parse_datetime(_row_get(row, "updated_at")),
            completed_at=_parse_datetime(_row_get(row, "completed_at")),
        )


@dataclass(slots=True)
class ExpenseDraft:
    """Validated expense data before it is inserted into SQLite."""

    user_id: int
    report_id: int
    expense_date: date
    category: str
    amount: float
    receipt_type: str | None = None
    article: str | None = None
    target_direction: str | None = None
    receipt_original_path: Path | None = None
    receipt_processed_path: Path | None = None
    ocr_raw_text: str | None = None
    ocr_confidence: float | None = None
    manually_edited: bool = False
    notes: str | None = None
    telegram_file_id: str | None = None
