"""Проверки базового парсинга чеков."""

from datetime import date

from core.date_parser import parse_command_period_start, parse_receipt_date
from core.ocr import parse_amounts, parse_merchant


def test_parse_receipt_date_numeric() -> None:
    """Дата DD.MM.YYYY распознаётся из текста."""

    assert parse_receipt_date("Дата покупки 22.01.2026") == date(2026, 1, 22)


def test_parse_command_period_start() -> None:
    """Дата начала отчёта берёт текущий год."""

    assert parse_command_period_start("03.02", today=date(2026, 6, 26)) == date(2026, 2, 3)


def test_parse_amounts_keeps_last_total_candidate() -> None:
    """Суммы извлекаются в порядке появления."""

    assert parse_amounts("Скидка 100 Итого 1 234,56")[-1] == 1234.56


def test_parse_merchant() -> None:
    """Первая содержательная строка считается названием магазина."""

    assert parse_merchant("MAGNUM\n22.01.2026\nИтого 5420") == "MAGNUM"
