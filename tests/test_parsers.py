"""Проверки базового парсинга чеков."""

from datetime import date

from core.date_parser import parse_command_period_start, parse_receipt_date
from core.ocr import extract_receipt_fields, parse_amounts, parse_merchant, parse_money_value


def test_parse_receipt_date_numeric() -> None:
    """Дата DD.MM.YYYY распознаётся из текста."""

    assert parse_receipt_date("Дата покупки 22.01.2026") == date(2026, 1, 22)


def test_parse_command_period_start() -> None:
    """Дата начала отчёта берёт текущий год."""

    assert parse_command_period_start("03.02", today=date(2026, 6, 26)) == date(2026, 2, 3)


def test_parse_amounts_keeps_last_total_candidate() -> None:
    """Суммы извлекаются в порядке появления."""

    assert parse_amounts("Скидка 100 Итого 1 234,56")[-1] == 1234.56


def test_parse_amounts_ignores_date_and_time_fragments() -> None:
    """Dates and times near separators are not treated as money."""

    assert parse_amounts("Date 15.03.2026 Time 18:45 Total 1 250.00") == (1250.0,)


def test_parse_money_value_prefers_total_line_over_other_numbers() -> None:
    """The total line wins over earlier item counts and prices."""

    text = "\n".join(
        [
            "MAGNUM",
            "Item 2 x 100",
            "Card 1234",
            "total 4 560,70",
        ]
    )

    assert parse_money_value(text) == 4560.70


def test_extract_receipt_fields_returns_core_values() -> None:
    """OCR field extraction keeps merchant, date and amount together."""

    result = extract_receipt_fields("MAGNUM\n15.03.2026\nTotal 7 890.00")

    assert result["merchant"] == "MAGNUM"
    assert result["date"] == date(2026, 3, 15)
    assert result["amount"] == 7890.0
    assert result["category"] is not None


def test_parse_merchant() -> None:
    """Первая содержательная строка считается названием магазина."""

    assert parse_merchant("MAGNUM\n22.01.2026\nИтого 5420") == "MAGNUM"
