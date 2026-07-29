"""Проверки генерации Word и Excel отчётов."""

from __future__ import annotations

from datetime import date
from zipfile import ZipFile

from docx import Document
from openpyxl import load_workbook
from PIL import Image

from core.image_processor import process_receipt_image
from database.models import Expense, Report
from exporters.excel_exporter import build_excel_report
from exporters.word_exporter import _image_stream_for_docx, build_word_report


def _sample_report() -> Report:
    """Возвращает тестовый отчёт для экспортёров."""

    return Report(
        id=1,
        user_id=1,
        title="2026-01",
        period_start=date(2026, 1, 1),
        period_end=None,
        status="active",
        total_expenses=23420,
        budget=100000,
        balance=76580,
    )


def _sample_expenses() -> list[Expense]:
    """Возвращает тестовые расходы для экспортёров."""

    return [
        Expense(
            id=1,
            report_id=1,
            user_id=1,
            expense_date=date(2026, 1, 22),
            category="Питание",
            amount=5420,
            article="Расходы кампуса",
            target_direction="Расходы кампуса",
        ),
        Expense(
            id=2,
            report_id=1,
            user_id=1,
            expense_date=date(2026, 1, 23),
            category="Аренда кв",
            amount=18000,
            article="Расходы кампуса",
            target_direction="Расходы кампуса",
        ),
    ]


def test_build_word_report_creates_docx(tmp_path) -> None:
    """Word-экспорт создаёт непустой .docx файл."""

    output = build_word_report(tmp_path / "report.docx", _sample_report(), "Тест Пользователь", _sample_expenses())

    assert output.exists()
    assert output.stat().st_size > 0
    document = Document(output)
    assert len(document.tables) == 1
    assert document.tables[0].cell(0, 0).text == "Дата"
    assert document.tables[0].cell(1, 1).text == "Питание"
    assert document.tables[0].cell(2, 2).text == "18 000"


def test_build_excel_report_handles_empty_expense_list(tmp_path) -> None:
    """An empty report still has totals, balance and a category summary sheet."""

    output = build_excel_report(tmp_path / "empty.xlsx", _sample_report(), "User One", [])

    workbook = load_workbook(output, data_only=False)
    report_sheet = workbook[workbook.sheetnames[0]]
    assert workbook.sheetnames == ["Отчет"]
    assert report_sheet["A1"].value == "Дата"
    assert [report_sheet.cell(1, column).value for column in range(1, 7)] == [
        "Дата",
        "Тип чека",
        "Основание расхода",
        "Сумма расхода (тенге)",
        "Статья",
        "Целевое направление",
    ]
    assert report_sheet["B2"].value == "ИТОГ:"
    assert report_sheet["D2"].value == 0
    assert report_sheet["E2"].value == "ОСТАТОК:"
    assert report_sheet["F2"].value == "=100000.0-D2"
    assert report_sheet["D2"].number_format == "#,##0.00"


def test_build_word_report_writes_period_budget_and_total_rows(tmp_path) -> None:
    """Word export includes key report metadata and the final total row."""

    output = build_word_report(tmp_path / "report.docx", _sample_report(), "User One", _sample_expenses())
    document = Document(output)
    table = document.tables[0]

    assert table.cell(1, 0).text == "22.01.2026"
    assert table.cell(3, 1).text == "ИТОГО:"
    assert table.cell(3, 2).text == "23 420"
    assert table.cell(4, 1).text == "ОСТАТОК:"
    assert table.cell(4, 2).text == "76 580"


def test_build_excel_report_creates_expected_sheets(tmp_path) -> None:
    """Excel-экспорт создаёт лист отчёта и лист сводки."""

    output = build_excel_report(tmp_path / "report.xlsx", _sample_report(), "Тест Пользователь", _sample_expenses())

    workbook = load_workbook(output)
    assert workbook.sheetnames == ["Отчет"]
    sheet = workbook["Отчет"]
    assert [sheet.cell(1, column).value for column in range(1, 7)] == [
        "Дата",
        "Тип чека",
        "Основание расхода",
        "Сумма расхода (тенге)",
        "Статья",
        "Целевое направление",
    ]
    assert sheet["A2"].value == "22.01.2026"
    assert sheet["B2"].value == "физический"
    assert sheet["C2"].value == "Питание"
    assert sheet["D2"].value == 5420
    assert sheet["E2"].value == "Расходы кампуса"
    assert sheet["F2"].value == "Расходы кампуса"
    assert sheet["B4"].value == "ИТОГ:"
    assert sheet["D2"].number_format == "#,##0.00"
    assert sheet["D4"].value == "=SUM(D2:D3)"
    assert sheet["D4"].number_format == "#,##0.00"
    assert sheet["E4"].value == "ОСТАТОК:"
    assert sheet["F4"].value == "=100000.0-D4"
    assert sheet["F4"].number_format == "#,##0.00"
    assert [sheet.column_dimensions[column].width for column in "ABCDEF"] == [14, 16, 24, 22, 28, 24]


def test_build_word_report_uses_processed_receipt_not_original_photo(tmp_path) -> None:
    """Only the processed receipt image is embedded in the Word document."""

    original = tmp_path / "original.png"
    processed = tmp_path / "processed.png"
    Image.new("RGB", (20, 40), "red").save(original)
    Image.new("RGB", (20, 40), "blue").save(processed)
    expenses = _sample_expenses()
    expenses[0].receipt_original_path = original
    expenses[0].receipt_processed_path = processed

    output = build_word_report(tmp_path / "report.docx", _sample_report(), "User One", expenses)

    document = Document(output)
    assert len(document.inline_shapes) == 1
    with ZipFile(output) as archive:
        media_files = [name for name in archive.namelist() if name.startswith("word/media/")]
        assert len(media_files) == 1
        with archive.open(media_files[0]) as image_file:
            embedded = Image.open(image_file).convert("RGB")
            red, green, blue = embedded.getpixel((0, 0))
    assert blue > red
    assert blue > green


def test_image_stream_for_docx_preserves_prepared_orientation(tmp_path) -> None:
    """Word export never rotates a file that was already prepared by the pipeline."""

    portrait = Image.new("RGB", (2, 3), "white")
    portrait.putpixel((0, 0), (255, 0, 0))
    portrait.putpixel((1, 0), (0, 255, 0))
    portrait.putpixel((0, 2), (0, 0, 255))
    portrait.putpixel((1, 2), (255, 255, 0))
    portrait_path = tmp_path / "portrait.png"
    portrait.save(portrait_path)

    with Image.open(_image_stream_for_docx(portrait_path)) as embedded:
        assert embedded.size == (2, 3)
        assert [embedded.getpixel(point) for point in [(0, 0), (1, 0), (0, 2), (1, 2)]] == [
            (255, 0, 0),
            (0, 255, 0),
            (0, 0, 255),
            (255, 255, 0),
        ]

    landscape = Image.new("RGB", (3, 2), "white")
    landscape.putpixel((0, 0), (0, 0, 255))
    landscape.putpixel((2, 0), (255, 0, 0))
    landscape.putpixel((0, 1), (255, 255, 0))
    landscape.putpixel((2, 1), (0, 255, 0))
    landscape_path = tmp_path / "landscape.png"
    landscape.save(landscape_path)

    with Image.open(_image_stream_for_docx(landscape_path)) as embedded:
        assert embedded.size == (3, 2)
        assert [embedded.getpixel(point) for point in [(0, 0), (2, 0), (0, 1), (2, 1)]] == [
            (0, 0, 255),
            (255, 0, 0),
            (255, 255, 0),
            (0, 255, 0),
        ]

    exif_landscape = Image.new("RGB", (2, 3), "white")
    exif_landscape.putpixel((0, 0), (255, 0, 0))
    exif_landscape.putpixel((1, 0), (0, 255, 0))
    exif_landscape.putpixel((0, 2), (0, 0, 255))
    exif_landscape.putpixel((1, 2), (255, 255, 0))
    exif = exif_landscape.getexif()
    exif[274] = 8
    exif_path = tmp_path / "exif-landscape.png"
    exif_landscape.save(exif_path, exif=exif.tobytes())

    with Image.open(_image_stream_for_docx(exif_path)) as embedded:
        assert embedded.size == (3, 2)
        assert [embedded.getpixel(point) for point in [(0, 0), (2, 0), (0, 1), (2, 1)]] == [
            (0, 255, 0),
            (255, 255, 0),
            (255, 0, 0),
            (0, 0, 255),
        ]


def test_landscape_source_is_rotated_exactly_once_across_pipeline_and_word(tmp_path) -> None:
    """Regression for landscape electronic receipts that used to end upside down."""

    source = tmp_path / "landscape_source.png"
    processed = tmp_path / "report_ready.jpg"
    Image.new("RGB", (360, 220), "white").save(source)

    result = process_receipt_image(
        source,
        processed,
        crop_mode="pre_scanned",
    )

    assert (result.width, result.height, result.rotated_degrees) == (220, 360, 90)
    with Image.open(_image_stream_for_docx(processed)) as embedded:
        assert embedded.size == (220, 360)
