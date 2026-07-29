"""Проверки OCR-парсинга денежных сумм."""

from datetime import date
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from core.ocr import OCRLine, OCRResult, ReceiptOCR, extract_receipt_fields, parse_amounts, parse_money_value, read_and_extract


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
        "config": "--dpi 300 --oem 1 --psm 11 -c preserve_interword_spaces=1",
        "output_type": "dict",
    }


def test_ocr_variants_include_enhanced_and_binary_copies() -> None:
    image = Image.new("L", (320, 640), 180)

    variants = ReceiptOCR._ocr_variants(image)

    assert len(variants) == 3
    assert all(variant.size == image.size for variant in variants)
    assert set(variants[2].getdata()).issubset({0, 255})


def test_tesseract_retries_multiple_variants_for_uncertain_photo(tmp_path: Path) -> None:
    image_path = tmp_path / "receipt.png"
    Image.new("RGB", (400, 800), "white").save(image_path)
    ocr = ReceiptOCR()

    with (
        patch("core.ocr._load_tesseract", return_value=object()),
        patch.object(ocr, "_read_tesseract_pass", return_value=[]) as read_pass,
    ):
        assert ocr._read_with_tesseract(image_path) == []

    assert read_pass.call_count >= 5


def test_tesseract_does_not_join_lines_from_different_passes(tmp_path: Path) -> None:
    image_path = tmp_path / "receipt.png"
    Image.new("RGB", (400, 800), "white").save(image_path)
    ocr = ReceiptOCR()
    pass_results = [
        [OCRLine(text="ИТОГО", confidence=0.55)],
        [OCRLine(text="ЧЕК 607788", confidence=0.95)],
        [],
        [],
        [],
        [],
    ]

    with (
        patch("core.ocr._load_tesseract", return_value=object()),
        patch.object(ocr, "_read_tesseract_pass", side_effect=pass_results),
    ):
        lines = ocr._read_with_tesseract(image_path)

    text = "\n".join(line.text for line in lines)
    assert not ("ИТОГО" in text and "607788" in text)
    assert extract_receipt_fields(text)["total_confident"] is False


def test_confident_footer_keeps_date_and_merchant_from_full_pass(tmp_path: Path) -> None:
    image_path = tmp_path / "receipt.png"
    Image.new("RGB", (400, 800), "white").save(image_path)
    ocr = ReceiptOCR()
    pass_results = [
        [
            OCRLine(text="Asseimarket", confidence=0.9),
            OCRLine(text="2026-07-15 22:27", confidence=0.9),
        ],
        [],
        [],
        [OCRLine(text="ИТОГО 5110.00 тг", confidence=0.95)],
    ]

    with (
        patch("core.ocr._load_tesseract", return_value=object()),
        patch.object(ocr, "_read_tesseract_pass", side_effect=pass_results),
    ):
        lines = ocr._read_with_tesseract(image_path)

    fields = extract_receipt_fields("\n".join(line.text for line in lines))
    assert fields["date"] == date(2026, 7, 15)
    assert fields["merchant"] == "Asseimarket"
    assert fields["amount"] == 5110.0
    assert fields["total_confident"] is True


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


def test_parse_money_value_prioritizes_physical_receipt_footer_labels() -> None:
    """Footer payment labels win over larger item values and receipt numbers."""

    for label in (
        "\u0418\u0422\u041e\u0413\u041e",
        "TOTAL",
        "\u041a \u041e\u041f\u041b\u0410\u0422\u0415",
        "\u041e\u041f\u041b\u0410\u0427\u0415\u041d\u041e",
        "\u0411\u0410\u041d\u041a\u041e\u0412\u0421\u041a\u0418\u0419 \u0421\u0427\u0415\u0422",
    ):
        text = "\n".join(
            [
                "\u0427\u0435\u043a #607788",
                "\u0422\u043e\u0432\u0430\u0440 8 900 \u0442\u0433",
                f"{label}:",
                "2 950 \u0442\u0433",
            ]
        )

        assert parse_money_value(text) == 2950.0


def test_total_two_lines_below_label_does_not_use_previous_item_price() -> None:
    text = "\n".join(["Товар 8 900 тг", "ИТОГО", "KZT", "2 950"])

    fields = extract_receipt_fields(text)

    assert fields["amount"] == 2950.0
    assert fields["total_confident"] is True


def test_missing_total_below_label_does_not_use_previous_item_price() -> None:
    fields = extract_receipt_fields("Товар 8 900 тг\nИТОГО")

    assert fields["amount"] == 8900.0
    assert fields["total_confident"] is False


def test_item_quantity_and_unit_price_are_not_amount_candidates() -> None:
    assert parse_money_value("2 шт x 440.00 =880.00тг") == 880.0
    assert parse_money_value("2x440=880тг") == 880.0
    assert parse_money_value("ИТОГО: 2x440=880тг") == 880.0


def test_negative_payment_status_is_never_a_confident_total() -> None:
    for status in (
        "UNPAID",
        "NOT PAID",
        "NOT YET PAID",
        "PAYMENT FAILED",
        "PAYMENT DECLINED",
        "НЕ ОПЛАЧЕНО",
        "ОПЛАТА НЕ ПРОШЛА",
        "ПЛАТЕЖ ОТКЛОНЕН",
    ):
        fields = extract_receipt_fields(f"2 950 тг\n{status}")

        assert fields["amount"] == 2950.0
        assert fields["total_confident"] is False


def test_read_and_extract_limits_electronic_receipt_to_meaningful_amounts() -> None:
    """Electronic receipts offer the payment amount, not every item or reference number."""

    result = OCRResult(
        text="\n".join(
            [
                "\u042d\u043b\u0435\u043a\u0442\u0440\u043e\u043d\u043d\u044b\u0439 \u0447\u0435\u043a #910045",
                "\u0422\u043e\u0432\u0430\u0440 1 200 \u0442\u0433",
                "\u0422\u043e\u0432\u0430\u0440 1 750 \u0442\u0433",
                "\u0421\u0443\u043c\u043c\u0430 \u043f\u043b\u0430\u0442\u0435\u0436\u0430: 2 950 \u0442\u0433",
                "\u041a\u043e\u043c\u0438\u0441\u0441\u0438\u044f 0 \u0442\u0433",
            ]
        ),
        lines=(),
        confidence=0.91,
        detected_date="2026-07-15",
        detected_amount=2950.0,
        total_confident=False,
        detected_merchant="\u041e\u043f\u043b\u0430\u0442\u0430",
    )

    with patch("core.ocr.ReceiptOCR.read_image", return_value=result):
        receipt = read_and_extract(Path("electronic-receipt.jpg"))

    assert receipt.amount == 2950.0
    assert receipt.amount_options == (2950.0, 1750.0, 1200.0)


def test_read_and_extract_requires_manual_input_without_meaningful_amount() -> None:
    """Bare reference numbers must not be proposed as receipt amounts."""

    result = OCRResult(
        text="\n".join(["\u0417\u0430\u043a\u0430\u0437 #910045", "\u041a\u043e\u0434 7788", "\u041f\u043e\u0437\u0438\u0446\u0438\u0439 12"]),
        lines=(),
        confidence=0.91,
        detected_date="2026-07-15",
        detected_amount=None,
        total_confident=False,
        detected_merchant="\u041e\u043f\u043b\u0430\u0442\u0430",
    )

    with patch("core.ocr.ReceiptOCR.read_image", return_value=result):
        receipt = read_and_extract(Path("uncertain-receipt.jpg"))

    assert receipt.amount == 0.0
    assert receipt.amount_options == ()


def test_read_and_extract_never_returns_more_than_three_options() -> None:
    result = OCRResult(
        text="\n".join(["Товар 1 200 тг", "Товар 1 750 тг", "Оплата 2 950 тг"]),
        lines=(),
        confidence=0.7,
        detected_date="2026-07-15",
        detected_amount=9999.0,
        total_confident=False,
        detected_merchant="Магазин",
    )

    with patch("core.ocr.ReceiptOCR.read_image", return_value=result):
        receipt = read_and_extract(Path("electronic-receipt.jpg"))

    assert receipt.amount_options == (9999.0, 2950.0, 1750.0)


def test_load_image_rotates_word_oriented_receipt_counterclockwise(tmp_path: Path) -> None:
    """OCR reverses the clockwise rotation applied to files prepared for Word."""

    image_path = tmp_path / "word-oriented-receipt.png"
    image = Image.new("L", (2, 3), 0)
    image.paste(255, (0, 2, 2, 3))
    image.save(image_path)

    loaded = ReceiptOCR._load_image(image_path)

    assert loaded.size == (8, 5)
    assert loaded.getpixel((0, 0)) == 0
    assert loaded.getpixel((loaded.width - 1, 0)) == 255


def test_load_image_keeps_upright_ocr_intermediate_orientation(tmp_path: Path) -> None:
    image_path = tmp_path / "upright-ocr.png"
    image = Image.new("L", (2, 3), 0)
    image.paste(255, (0, 2, 2, 3))
    image.save(image_path)

    loaded = ReceiptOCR._load_image(image_path, report_oriented=False)

    assert loaded.size == (5, 8)
    assert loaded.getpixel((0, 0)) == 0
    assert loaded.getpixel((0, loaded.height - 1)) == 255


def test_confident_first_pass_skips_expensive_ocr_variants(tmp_path: Path) -> None:
    image_path = tmp_path / "receipt.png"
    Image.new("RGB", (400, 800), "white").save(image_path)
    ocr = ReceiptOCR()
    confident = [OCRLine(text="TOTAL 5110.00", confidence=0.96)]

    with (
        patch("core.ocr._load_tesseract", return_value=object()),
        patch.object(ocr, "_read_tesseract_pass", return_value=confident) as read_pass,
        patch.object(ocr, "_ocr_variants") as variants,
    ):
        lines = ocr._read_with_tesseract(image_path)

    assert lines == confident
    assert read_pass.call_count == 1
    variants.assert_not_called()


def test_weak_first_pass_retries_upside_down_orientation(tmp_path: Path) -> None:
    image_path = tmp_path / "upside-down-receipt.png"
    Image.new("RGB", (400, 800), "white").save(image_path)
    ocr = ReceiptOCR()
    corrected = [OCRLine(text="TOTAL 5110.00", confidence=0.96)]

    with (
        patch("core.ocr._load_tesseract", return_value=object()),
        patch.object(ocr, "_read_tesseract_pass", side_effect=[[], corrected]) as read_pass,
    ):
        lines = ocr._read_with_tesseract(image_path)

    assert lines == corrected
    assert read_pass.call_count == 2


def test_paddle_fallback_receives_upright_image(tmp_path: Path) -> None:
    image_path = tmp_path / "word-oriented-receipt.png"
    Image.new("RGB", (2, 3), "white").save(image_path)

    class FakePaddle:
        received_shape = None

        def ocr(self, image, cls=True):
            self.received_shape = image.shape
            return []

    engine = FakePaddle()
    ocr = ReceiptOCR()
    ocr._paddle_engine = engine

    assert ocr._read_with_paddle(image_path) == []
    assert engine.received_shape == (5, 8, 3)
