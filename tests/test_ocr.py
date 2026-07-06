"""Проверки OCR-парсинга денежных сумм."""

from core.ocr import parse_amounts, parse_money_value


def test_parse_amounts_returns_multiple_money_candidates() -> None:
    """Несколько денежных сумм сохраняются в порядке появления."""

    text = "Дата 15.03.2026\nТовар 320\nСкидка 20\nИтого 300"

    assert parse_amounts(text) == (320.0, 20.0, 300.0)


def test_parse_money_value_prefers_total_line() -> None:
    """Основная сумма выбирается из строки с итогом."""

    text = "Товар 320\nСкидка 20\nИтого 300"

    assert parse_money_value(text) == 300.0


def test_parse_amounts_ignores_date_fragments() -> None:
    """Части даты не считаются денежными кандидатами."""

    assert parse_amounts("Дата 15.03.2026") == ()
