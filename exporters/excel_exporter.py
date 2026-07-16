"""Генерация Excel-отчёта с листом расходов и сводкой по категориям."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Sequence

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

from database.models import Expense, Report
from core.report_fields import default_target_direction

from .templates.report_style import EXCEL_STYLES

logger = logging.getLogger(__name__)

MONTHS_RU = {
    1: "Январь",
    2: "Февраль",
    3: "Март",
    4: "Апрель",
    5: "Май",
    6: "Июнь",
    7: "Июль",
    8: "Август",
    9: "Сентябрь",
    10: "Октябрь",
    11: "Ноябрь",
    12: "Декабрь",
}


def _format_amount(amount: float) -> str:
    """Возвращает сумму в стандартном для отчёта формате."""

    return f"{amount:,.2f}".replace(",", " ").replace(".", ",")


def _receipt_type(expense: Expense) -> str:
    """Returns the receipt type shown in the manual Excel report."""

    return expense.receipt_type or "физический"


def _format_period(report: Report) -> str:
    """Формирует русское название периода для заголовка."""

    month_name = MONTHS_RU.get(report.period_start.month, str(report.period_start.month))
    return f"{month_name} {report.period_start.year}"


def _build_category_totals(expenses: Sequence[Expense]) -> list[tuple[str, float]]:
    """Собирает итоги по категориям."""

    totals: dict[str, float] = {}
    for expense in expenses:
        totals[expense.category] = totals.get(expense.category, 0.0) + float(expense.amount)
    return sorted(totals.items(), key=lambda item: (-item[1], item[0]))


def build_excel_report(
    output_path: Path,
    report: Report,
    user_full_name: str,
    expenses: Sequence[Expense],
) -> Path:
    """Создаёт .xlsx с детальным листом и сводкой по категориям."""

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)

    workbook = Workbook()
    report_sheet = workbook.active
    report_sheet.title = "Отчет"

    header_fill = PatternFill("solid", fgColor=EXCEL_STYLES.header_fill)
    total_fill = PatternFill("solid", fgColor=EXCEL_STYLES.total_fill)
    warning_fill = PatternFill("solid", fgColor=EXCEL_STYLES.warning_fill)
    bold_font = Font(bold=True)
    thin = Side(style="thin", color="BFBFBF")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    header_row = 1
    headers = (
        "Дата",
        "Тип чека",
        "Основание расхода",
        "Сумма расхода (тенге)",
        "Статья",
        "Целевое направление",
    )
    for column_index, value in enumerate(headers, start=1):
        cell = report_sheet.cell(row=header_row, column=column_index, value=value)
        cell.fill = header_fill
        cell.font = bold_font
        cell.alignment = Alignment(horizontal="center")
        cell.border = border

    start_row = header_row + 1
    for index, expense in enumerate(expenses, start=start_row):
        report_sheet.cell(index, 1, expense.expense_date.strftime("%d.%m.%Y"))
        report_sheet.cell(index, 2, _receipt_type(expense))
        report_sheet.cell(index, 3, expense.category)
        amount_cell = report_sheet.cell(index, 4, float(expense.amount))
        amount_cell.number_format = EXCEL_STYLES.currency_format
        # The receipt basis and the reporting article are independent fields.
        # Older records without an article stay blank instead of being guessed.
        article = expense.article or ""
        report_sheet.cell(index, 5, article)
        report_sheet.cell(
            index,
            6,
            expense.target_direction or default_target_direction(article) or "",
        )

        for column in range(1, 7):
            cell = report_sheet.cell(index, column)
            cell.border = border
            cell.alignment = Alignment(vertical="center", wrap_text=True)

    total_row = start_row + len(expenses)
    report_sheet.cell(total_row, 2, "ИТОГ:")
    if expenses:
        report_sheet.cell(total_row, 4, f"=SUM(D{start_row}:D{total_row - 1})")
    else:
        report_sheet.cell(total_row, 4, 0)
    report_sheet.cell(total_row, 5, "ОСТАТОК:")
    report_sheet.cell(total_row, 6, f"={float(report.budget)}-D{total_row}")
    for column in range(1, 7):
        cell = report_sheet.cell(total_row, column)
        cell.fill = total_fill
        cell.font = bold_font
        cell.border = border
    report_sheet.cell(total_row, 4).number_format = EXCEL_STYLES.currency_format
    report_sheet.cell(total_row, 6).number_format = EXCEL_STYLES.currency_format
    report_sheet.cell(total_row, 5).fill = warning_fill
    report_sheet.cell(total_row, 6).fill = warning_fill

    report_sheet.freeze_panes = "A2"
    report_sheet.auto_filter.ref = f"A{header_row}:F{max(header_row, total_row - 1)}"
    report_sheet.column_dimensions["A"].width = 14
    report_sheet.column_dimensions["B"].width = 16
    report_sheet.column_dimensions["C"].width = 24
    report_sheet.column_dimensions["D"].width = 22
    report_sheet.column_dimensions["E"].width = 28
    report_sheet.column_dimensions["F"].width = 24

    workbook.save(output)
    logger.info("Excel-отчёт сохранён: %s", output)
    return output
