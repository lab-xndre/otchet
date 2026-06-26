"""Разбор дат из OCR-текста и команд Telegram."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

MONTHS: dict[str, int] = {
    "января": 1,
    "январь": 1,
    "февраля": 2,
    "февраль": 2,
    "марта": 3,
    "март": 3,
    "апреля": 4,
    "апрель": 4,
    "мая": 5,
    "май": 5,
    "июня": 6,
    "июнь": 6,
    "июля": 7,
    "июль": 7,
    "августа": 8,
    "август": 8,
    "сентября": 9,
    "сентябрь": 9,
    "октября": 10,
    "октябрь": 10,
    "ноября": 11,
    "ноябрь": 11,
    "декабря": 12,
    "декабрь": 12,
}

DATE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?P<day>\d{1,2})[./-](?P<month>\d{1,2})[./-](?P<year>\d{2,4})\b"),
    re.compile(
        r"\b(?:от\s+)?(?P<day>\d{1,2})\s+(?P<month>[а-яё]+)\s+(?P<year>\d{4})\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:от\s+)?(?P<day>\d{1,2})\s+(?P<month>[а-яё]+)\b",
        re.IGNORECASE,
    ),
)


@dataclass(frozen=True)
class MonthPeriod:
    """Промежуток календарного месяца."""

    start: date
    end: date


def _normalize_year(year_text: str) -> int:
    """Преобразует год в четырёхзначный вид."""

    year = int(year_text)
    if year < 100:
        return 2000 + year if year < 70 else 1900 + year
    return year


def _parse_month(month_text: str) -> int:
    """Преобразует название месяца или номер месяца в число."""

    text = month_text.strip().lower()
    if text.isdigit():
        month = int(text)
        if 1 <= month <= 12:
            return month
    if text in MONTHS:
        return MONTHS[text]
    raise ValueError(f"Не удалось распознать месяц: {month_text}")


def _safe_date(day: int, month: int, year: int) -> date | None:
    """Возвращает дату или None, если комбинация невалидна."""

    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_date_text(text: str, fallback: date | None = None) -> date | None:
    """Ищет в тексте первую подходящую дату."""

    cleaned = " ".join(text.split())
    for pattern in DATE_PATTERNS:
        match = pattern.search(cleaned)
        if not match:
            continue
        day = int(match.group("day"))
        month = _parse_month(match.group("month"))
        year_text = match.groupdict().get("year")
        year = _normalize_year(year_text) if year_text else (fallback or datetime.now().date()).year
        parsed = _safe_date(day, month, year)
        if parsed:
            return parsed

    lowered = cleaned.lower()
    if "сегодня" in lowered:
        return fallback or datetime.now().date()
    if "вчера" in lowered:
        return (fallback or datetime.now().date()) - timedelta(days=1)
    if "завтра" in lowered:
        return (fallback or datetime.now().date()) + timedelta(days=1)
    return None


def parse_receipt_date(text: str, fallback: date | None = None) -> date:
    """Ищет дату чека и возвращает fallback или сегодняшнюю дату, если дата не найдена."""

    return parse_date_text(text, fallback=fallback) or fallback or datetime.now().date()


def parse_command_period_start(text: str, today: date | None = None) -> date:
    """Парсит дату начала отчёта в формате DD.MM."""

    reference = today or datetime.now().date()
    match = re.fullmatch(r"\s*(?P<day>\d{1,2})[.](?P<month>\d{1,2})\s*", text)
    if not match:
        raise ValueError("Дата должна быть в формате DD.MM, например 03.02")
    return date(reference.year, int(match.group("month")), int(match.group("day")))


def parse_month_period(text: str, fallback: date | None = None) -> MonthPeriod | None:
    """Определяет месяц по тексту и возвращает его границы."""

    cleaned = " ".join(text.split()).lower()
    reference = fallback or datetime.now().date()

    month_match = re.search(r"\b(?P<month>[а-яё]+)\s+(?P<year>\d{4})\b", cleaned)
    if month_match:
        month = _parse_month(month_match.group("month"))
        year = int(month_match.group("year"))
    else:
        date_value = parse_date_text(text, fallback=reference)
        if date_value is None:
            return None
        month = date_value.month
        year = date_value.year

    start = date(year, month, 1)
    if month == 12:
        end = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        end = date(year, month + 1, 1) - timedelta(days=1)
    return MonthPeriod(start=start, end=end)
