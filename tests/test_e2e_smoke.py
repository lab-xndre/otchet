"""End-to-end smoke test for the core reporting flow.

The test avoids Telegram and OCR integrations on purpose: it exercises the
local SQLite layer and the Word/Excel exporters with a deterministic receipt
image fixture.
"""

from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path

from docx import Document
from openpyxl import load_workbook
from PIL import Image, ImageDraw

from database.db import connect, init_db
from database.models import ExpenseDraft
from database.queries import (
    add_expense,
    create_report,
    create_user,
    get_report_by_id,
    get_user_by_id,
    list_expenses,
)
from exporters.excel_exporter import build_excel_report
from exporters.word_exporter import build_word_report


def _run(coro):
    """Runs async helpers from a sync test."""

    return asyncio.run(coro)


def _create_test_receipt(path: Path) -> Path:
    """Creates a tiny valid receipt image for exporter smoke checks."""

    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (240, 320), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((12, 12, 228, 308), outline="black", width=2)
    draw.text((28, 40), "TEST RECEIPT", fill="black")
    draw.text((28, 84), "Food", fill="black")
    draw.text((28, 128), "TOTAL 12345.67", fill="black")
    image.save(path)
    return path


def test_core_flow_creates_database_expense_and_exports(tmp_path) -> None:
    """Smoke-tests DB write, report recalculation and both export formats."""

    database_path = tmp_path / "autoreports.db"
    receipt_path = _create_test_receipt(tmp_path / "storage" / "receipts" / "receipt.png")
    word_path = tmp_path / "exports" / "report.docx"
    excel_path = tmp_path / "exports" / "report.xlsx"

    async def _prepare_report_state():
        await init_db(database_path)
        async with await connect(database_path) as connection:
            user_id, _pin = await create_user(
                connection,
                telegram_id="100100",
                full_name="Smoke User",
                monthly_budget=50000,
            )
            report_id = await create_report(
                connection,
                user_id=user_id,
                period_start=date(2026, 7, 1),
                period_end=date(2026, 7, 31),
                budget=50000,
                title="Smoke July 2026",
            )
            expense_id = await add_expense(
                connection,
                ExpenseDraft(
                    user_id=user_id,
                    report_id=report_id,
                    expense_date=date(2026, 7, 7),
                    category="Food",
                    amount=12345.67,
                    receipt_original_path=receipt_path,
                    receipt_processed_path=receipt_path,
                    ocr_raw_text="TEST RECEIPT\nTOTAL 12345.67",
                    ocr_confidence=0.99,
                    notes="Smoke receipt",
                    telegram_file_id="test-file-id",
                ),
            )
            user = await get_user_by_id(connection, user_id)
            report = await get_report_by_id(connection, report_id)
            expenses = await list_expenses(connection, report_id, limit=50)
            assert user is not None
            assert report is not None
            return expense_id, user.full_name, report, expenses

    expense_id, user_full_name, report, expenses = _run(_prepare_report_state())

    assert expense_id == 1
    assert len(expenses) == 1
    assert report.total_expenses == 12345.67
    assert round(report.balance, 2) == 37654.33
    assert expenses[0].receipt_original_path == receipt_path
    assert expenses[0].ocr_raw_text == "TEST RECEIPT\nTOTAL 12345.67"

    word_output = build_word_report(word_path, report, user_full_name, expenses)
    excel_output = build_excel_report(excel_path, report, user_full_name, expenses)

    assert word_output.exists()
    assert word_output.stat().st_size > 0
    assert excel_output.exists()
    assert excel_output.stat().st_size > 0

    document = Document(word_output)
    word_table = document.tables[0]
    assert word_table.cell(0, 0).text == "Дата"
    assert word_table.cell(0, 1).text == "Основание расхода"
    assert word_table.cell(1, 0).text == "07.07.2026"
    assert word_table.cell(1, 1).text == "Food"
    assert word_table.cell(1, 2).text == "12 345,67"
    assert word_table.cell(2, 1).text == "ИТОГО:"
    assert word_table.cell(2, 2).text == "12 345,67"

    workbook = load_workbook(excel_output, data_only=False)
    report_sheet = workbook[workbook.sheetnames[0]]
    assert workbook.sheetnames == ["Отчет"]
    assert report_sheet["A1"].value == "Дата"
    assert report_sheet["B1"].value == "Тип чека"
    assert report_sheet["C1"].value == "Основание расхода"
    assert report_sheet["D1"].value == "Сумма расхода (тенге)"
    assert report_sheet["A2"].value == "07.07.2026"
    assert report_sheet["B2"].value == "физический"
    assert report_sheet["C2"].value == "Food"
    assert report_sheet["D2"].value == 12345.67
    assert report_sheet["E2"].value is None
    assert report_sheet["F2"].value is None
    assert report_sheet["B3"].value == "ИТОГ:"
    assert report_sheet["D3"].value == "=SUM(D2:D2)"
    assert report_sheet["E3"].value == "ОСТАТОК:"
    assert report_sheet["F3"].value == "=50000.0-D3"
