"""Проверки OCR-парсинга денежных сумм."""

from datetime import date
from pathlib import Path
from unittest.mock import patch

from core.ocr import OCRResult, ReceiptOCR, extract_receipt_fields, parse_amounts, parse_money_value, read_and_extract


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


def test_extracts_date_and_total_from_asseimarket_receipt() -> None:
    """Итог на приложенном чеке распознаётся рядом с двумя финальными метками."""

    text = "\n".join(
        [
            "Asseimarket",
            "КАССИР: Асет",
            "ЧЕК #607788",
            "2026-07-15 22:27",
            "1 шт x 620.00 =620.00тг",
            "2 шт x 440.00 =880.00тг",
            "ИТОГО:",
            "5110.00 тг",
            "БАНКОВСКИЙ СЧЕТ:",
            "5110.00 тг",
        ]
    )

    result = extract_receipt_fields(text)

    assert result["date"] == date(2026, 7, 15)
    assert result["amount"] == 5110.0
    assert result["total_confident"] is True


def test_parse_money_value_corrects_common_ocr_errors_in_total_footer() -> None:
    """OCR may mix Latin/Cyrillic glyphs and letters that resemble digits."""

    text = "\n".join(
        [
            "Товар 1 шт x 620.00",
            "ИTОГ0:",
            "5ll0,0O тг",
            "БАНKОВCKИЙ CЧET:",
            "5 110.00 тг",
        ]
    )

    assert parse_money_value(text) == 5110.0


def test_parse_money_value_recovers_total_starting_with_latin_s() -> None:
    """A leading Latin S is a common OCR substitution for digit five."""

    assert parse_money_value("ИТОГО:\nS110.00 тг") == 5110.0


def test_collect_tesseract_lines_groups_words_and_normalizes_confidence() -> None:
    """Tesseract word data is exposed as receipt lines compatible with Paddle's shape."""

    data = {
        "text": ["ИТОГО:", "5110.00", "тг"],
        "conf": ["95.0", "96.0", "91.0"],
        "left": [10, 180, 280],
        "top": [400, 400, 400],
        "width": [120, 90, 25],
        "height": [22, 22, 22],
        "page_num": [1, 1, 1],
        "block_num": [2, 2, 2],
        "par_num": [1, 1, 1],
        "line_num": [3, 3, 3],
    }

    lines = ReceiptOCR._collect_tesseract_lines(data)

    assert len(lines) == 1
    assert lines[0].text == "ИТОГО: 5110.00 тг"
    assert lines[0].confidence == 0.94
    assert lines[0].bbox == (10, 400, 295, 22)


def test_tesseract_pass_uses_receipt_languages_and_requested_psm() -> None:
    """The primary adapter calls pytesseract with all receipt languages enabled."""

    class FakeTesseract:
        class Output:
            DICT = "dict"

        def __init__(self) -> None:
            self.call: dict[str, object] | None = None

        def image_to_data(self, image, **kwargs):
            self.call = {"image": image, **kwargs}
            return {"text": [], "conf": []}

    tesseract = FakeTesseract()
    image = object()
    ReceiptOCR()._read_tesseract_pass(tesseract, image, psm=11)

    assert tesseract.call == {
        "image": image,
        "lang": "rus+kaz+eng",
        "config": "--oem 1 --psm 11",
        "output_type": "dict",
    }


def test_read_and_extract_marks_labeled_total_as_automatic_choice() -> None:
    """A confirmed total is not returned alongside every item price for UI selection."""

    result = OCRResult(
        text="Товар 620.00\nИТОГО 5110.00 тг",
        lines=(),
        confidence=0.91,
        detected_date="2026-07-15",
        detected_amount=5110.0,
        total_confident=True,
        detected_merchant="Asseimarket",
    )

    with patch("core.ocr.ReceiptOCR.read_image", return_value=result):
        receipt = read_and_extract(Path("receipt.jpg"))

    assert receipt.amount == 5110.0
    assert receipt.amount_options == (5110.0,)
    assert receipt.total_confident is True


def test_parse_money_value_uses_final_total_not_first_item_price() -> None:
    """A split TOTAL footer wins over item lines and a receipt number."""

    text = "\n".join(
        [
            "ЧЕК #607788",
            "1 шт x 620.00 =620.00тг",
            "TOTAL",
            "5 110.00 KZT",
        ]
    )

    assert parse_money_value(text) == 5110.0
