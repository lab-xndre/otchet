"""Проверки генерации Word и Excel отчётов."""

from __future__ import annotations

from datetime import date

from docx import Document
from openpyxl import load_workbook

from database.models import Expense, Report
from exporters.excel_exporter import build_excel_report
from exporters.word_exporter import build_word_report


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
        ),
        Expense(
            id=2,
            report_id=1,
            user_id=1,
            expense_date=date(2026, 1, 23),
            category="Аренда кв",
            amount=18000,
        ),
    ]


def test_build_word_report_creates_docx(tmp_path) -> None:
    """Word-экспорт создаёт непустой .docx файл."""

    output = build_word_report(tmp_path / "report.docx", _sample_report(), "Тест Пользователь", _sample_expenses())

    assert output.exists()
    assert output.stat().st_size > 0
    document = Document(output)
    assert document.paragraphs[0].text.startswith("ОТЧЁТ О РАСХОДАХ")
    assert document.tables[0].cell(1, 1).text == "Питание"
    assert document.tables[0].cell(2, 2).text == "18 000,00"


def test_build_excel_report_creates_expected_sheets(tmp_path) -> None:
    """Excel-экспорт создаёт лист отчёта и лист сводки."""

    output = build_excel_report(tmp_path / "report.xlsx", _sample_report(), "Тест Пользователь", _sample_expenses())

    workbook = load_workbook(output)
    assert workbook.sheetnames == ["Отчёт", "Сводка по категориям"]
    assert workbook["Отчёт"]["A1"].value.startswith("ОТЧЁТ О РАСХОДАХ")
    assert workbook["Отчёт"]["A7"].value == "22.01.2026"
    assert workbook["Отчёт"]["B7"].value == "Питание"
    assert workbook["Отчёт"]["C9"].value == "=SUM(C7:C8)"
    assert workbook["Сводка по категориям"]["A1"].value == "Категория"
    assert workbook["Сводка по категориям"]["B2"].value.startswith("=SUMIF")
