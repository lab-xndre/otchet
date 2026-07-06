"""Генерация Excel-отчёта с листом расходов и сводкой по категориям."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Sequence

from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

from database.models import Expense, Report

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
    report_sheet.title = "Отчёт"
    summary_sheet = workbook.create_sheet("Сводка по категориям")

    title_fill = PatternFill("solid", fgColor=EXCEL_STYLES.title_fill)
    header_fill = PatternFill("solid", fgColor=EXCEL_STYLES.header_fill)
    total_fill = PatternFill("solid", fgColor=EXCEL_STYLES.total_fill)
    warning_fill = PatternFill("solid", fgColor=EXCEL_STYLES.warning_fill)
    white_font = Font(color=EXCEL_STYLES.title_font, bold=True)
    bold_font = Font(bold=True)
    thin = Side(style="thin", color="BFBFBF")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    report_sheet.merge_cells("A1:D1")
    report_sheet["A1"] = f"ОТЧЁТ О РАСХОДАХ — {user_full_name} — {_format_period(report)}"
    report_sheet["A1"].fill = title_fill
    report_sheet["A1"].font = white_font
    report_sheet["A1"].alignment = Alignment(horizontal="center")

    report_sheet["A2"] = "Период"
    report_sheet["B2"] = report.period_start.strftime("%d.%m.%Y")
    report_sheet["A3"] = "Бюджет"
    report_sheet["B3"] = report.budget
    report_sheet["A4"] = "Остаток"

    for cell in ("A2", "A3", "A4"):
        report_sheet[cell].font = bold_font

    header_row = 6
    headers = ("Дата", "Основание расхода", "Расход", "Чек")
    for column_index, value in enumerate(headers, start=1):
        cell = report_sheet.cell(row=header_row, column=column_index, value=value)
        cell.fill = header_fill
        cell.font = bold_font
        cell.alignment = Alignment(horizontal="center")
        cell.border = border

    start_row = header_row + 1
    for index, expense in enumerate(expenses, start=start_row):
        report_sheet.cell(index, 1, expense.expense_date.strftime("%d.%m.%Y"))
        report_sheet.cell(index, 2, expense.category)
        amount_cell = report_sheet.cell(index, 3, expense.amount)
        amount_cell.number_format = EXCEL_STYLES.currency_format
        report_sheet.cell(index, 4, "")

        receipt_path = expense.receipt_processed_path or expense.receipt_original_path
        if receipt_path and Path(receipt_path).exists():
            image = XLImage(str(receipt_path))
            image.width = 100
            image.height = 300
            report_sheet.add_image(image, f"D{index}")
            report_sheet.row_dimensions[index].height = 80

        for column in range(1, 5):
            cell = report_sheet.cell(index, column)
            cell.border = border
            if column in (1, 2, 3):
                cell.alignment = Alignment(vertical="center", wrap_text=True)

    total_row = start_row + len(expenses)
    report_sheet.cell(total_row, 2, "ИТОГО")
    if expenses:
        report_sheet.cell(total_row, 3, f"=SUM(C{start_row}:C{total_row - 1})")
    else:
        report_sheet.cell(total_row, 3, 0)
    report_sheet.cell(total_row, 4, "")
    for column in range(1, 5):
        cell = report_sheet.cell(total_row, column)
        cell.fill = total_fill
        cell.font = bold_font
        cell.border = border
    report_sheet.cell(total_row, 3).number_format = EXCEL_STYLES.currency_format

    report_sheet["B4"] = f"=B3-C{total_row}"
    report_sheet["B3"].number_format = EXCEL_STYLES.currency_format
    report_sheet["B4"].number_format = EXCEL_STYLES.currency_format

    balance_row = total_row + 1
    report_sheet.cell(balance_row, 2, "ОСТАТОК")
    report_sheet.cell(balance_row, 3, f"=B3-C{total_row}")
    report_sheet.cell(balance_row, 3).number_format = EXCEL_STYLES.currency_format
    for column in range(1, 5):
        cell = report_sheet.cell(balance_row, column)
        cell.fill = warning_fill
        cell.font = bold_font
        cell.border = border

    report_sheet.freeze_panes = "A7"
    report_sheet.auto_filter.ref = f"A{header_row}:D{total_row}"
    report_sheet.column_dimensions["A"].width = 14
    report_sheet.column_dimensions["B"].width = 34
    report_sheet.column_dimensions["C"].width = 14
    report_sheet.column_dimensions["D"].width = 18

    category_totals = _build_category_totals(expenses)
    summary_sheet.append(["Категория", "Сумма", "% от бюджета"])
    for cell in summary_sheet[1]:
        cell.fill = header_fill
        cell.font = bold_font
        cell.border = border
        cell.alignment = Alignment(horizontal="center")

    for row_index, (category, _total) in enumerate(category_totals, start=2):
        summary_sheet.cell(row_index, 1, category)
        total_cell = summary_sheet.cell(row_index, 2, f'=SUMIF(Отчёт!B:B,A{row_index},Отчёт!C:C)')
        total_cell.number_format = EXCEL_STYLES.currency_format
        summary_sheet.cell(row_index, 3, f"=IF(Отчёт!$B$3>0,B{row_index}/Отчёт!$B$3,0)")
        summary_sheet.cell(row_index, 3).number_format = EXCEL_STYLES.percent_format
        for column in range(1, 4):
            cell = summary_sheet.cell(row_index, column)
            cell.border = border
            if column > 1:
                cell.alignment = Alignment(horizontal="right")

    summary_total_row = len(category_totals) + 2
    summary_sheet.cell(summary_total_row, 1, "ИТОГО")
    summary_sheet.cell(summary_total_row, 2, f"=SUM(B2:B{summary_total_row - 1})")
    summary_sheet.cell(summary_total_row, 3, f"=IF(Отчёт!$B$3>0,B{summary_total_row}/Отчёт!$B$3,0)")
    summary_sheet.cell(summary_total_row, 2).number_format = EXCEL_STYLES.currency_format
    summary_sheet.cell(summary_total_row, 3).number_format = EXCEL_STYLES.percent_format
    for column in range(1, 4):
        cell = summary_sheet.cell(summary_total_row, column)
        cell.fill = total_fill
        cell.font = bold_font
        cell.border = border

    summary_sheet.column_dimensions["A"].width = 28
    summary_sheet.column_dimensions["B"].width = 14
    summary_sheet.column_dimensions["C"].width = 14

    percent_range = f"C2:C{max(2, summary_total_row - 1)}"
    if summary_total_row > 2:
        summary_sheet.conditional_formatting.add(
            percent_range,
            CellIsRule(operator="greaterThan", formula=["0.8"], fill=warning_fill),
        )

    workbook.save(output)
    logger.info("Excel-отчёт сохранён: %s", output)
    return output
