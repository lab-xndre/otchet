from __future__ import annotations

from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from .classifier import classify_category
from .date_parser import parse_date_text, parse_month_period
from .image_processor import process_receipt_image
from .ocr import parse_amounts, parse_money_value


def _assert_equal(actual: object, expected: object, label: str) -> None:
    """Проверяет равенство и показывает понятную метку ошибки."""

    if actual != expected:
        raise AssertionError(f"{label}: expected {expected!r}, got {actual!r}")


def run() -> None:
    """Запускает быстрый самотест core-модулей без внешних сервисов."""

    _assert_equal(parse_date_text("01.02.2026"), date(2026, 2, 1), "DD.MM.YYYY")
    _assert_equal(parse_date_text("01/02/26"), date(2026, 2, 1), "DD/MM/YY")
    _assert_equal(
        parse_date_text("от 5 марта 2026"),
        date(2026, 3, 5),
        "Russian month",
    )

    period = parse_month_period("март 2026")
    _assert_equal(period.start if period else None, date(2026, 3, 1), "month start")
    _assert_equal(period.end if period else None, date(2026, 3, 31), "month end")

    _assert_equal(parse_money_value("ИТОГО 1 234,56"), 1234.56, "spaced comma amount")
    _assert_equal(parse_money_value("15.03.2026"), None, "date is not amount")
    _assert_equal(parse_amounts("15.03.2026"), (), "date parts are not amounts")
    _assert_equal(
        parse_money_value("товар 100\nитого 50,00"),
        50.0,
        "preferred total line",
    )

    _assert_equal(
        classify_category("кофе и продукты").category,
        "Питание",
        "default food category",
    )
    _assert_equal(
        classify_category("такси до офиса").category,
        "Логистика",
        "default taxi category",
    )

    with TemporaryDirectory() as directory:
        source = Path(directory) / "receipt.png"
        target = Path(directory) / "receipt.jpg"
        Image.new("RGBA", (1, 1), (255, 255, 255, 0)).save(source)
        processed = process_receipt_image(source, target)
        _assert_equal(target.exists(), True, "processed image exists")
        _assert_equal((processed.width, processed.height), (1, 1), "tiny image processed")


if __name__ == "__main__":
    run()
    print("core selftest ok")
