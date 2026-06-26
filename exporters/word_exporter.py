"""Генерация Word-отчёта с таблицей расходов и фотографиями чеков."""

from __future__ import annotations

import io
import logging
from pathlib import Path
from typing import Sequence

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt
from PIL import Image

from database.models import Expense, Report

from .templates.report_style import WORD_STYLES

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


def _set_cell_shading(cell, fill: str) -> None:
    """Устанавливает заливку ячейки таблицы."""

    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:fill"), fill)
    tc_pr.append(shd)


def _set_cell_text_style(cell, bold: bool = False, size_pt: int = 11) -> None:
    """Проставляет единый стиль текста в ячейке."""

    for paragraph in cell.paragraphs:
        for run in paragraph.runs:
            run.font.name = WORD_STYLES.font_name
            run.font.size = Pt(size_pt)
            run.bold = bold


def _image_stream_for_docx(image_path: Path) -> io.BytesIO:
    """Готовит изображение чекa для вставки в Word."""

    image = Image.open(image_path)
    image = image.convert("RGB")
    if image.width > image.height:
        image = image.rotate(90, expand=True)
    image.thumbnail((520, 760))
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    stream.seek(0)
    return stream


def _format_amount(amount: float) -> str:
    """Возвращает сумму в читабельном виде."""

    return f"{amount:,.2f}".replace(",", " ").replace(".", ",")


def _format_date(value) -> str:
    """Возвращает дату в формате отчёта DD.MM.YYYY."""

    return value.strftime("%d.%m.%Y")


def _format_period(report: Report) -> str:
    """Формирует русское название периода для заголовка."""

    month_name = MONTHS_RU.get(report.period_start.month, str(report.period_start.month))
    return f"{month_name} {report.period_start.year}"


def build_word_report(
    output_path: Path,
    report: Report,
    user_full_name: str,
    expenses: Sequence[Expense],
) -> Path:
    """Создаёт .docx с таблицей расходов и вставкой чеков."""

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)

    document = Document()
    document.styles["Normal"].font.name = WORD_STYLES.font_name
    document.styles["Normal"].font.size = Pt(WORD_STYLES.font_size_pt)
    section = document.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = section.page_height, section.page_width
    section.top_margin = Cm(1.5)
    section.bottom_margin = Cm(1.5)
    section.left_margin = Cm(1.5)
    section.right_margin = Cm(1.5)

    title = document.add_paragraph()
    title.alignment = 1
    run = title.add_run(f"ОТЧЁТ О РАСХОДАХ — {user_full_name} — {_format_period(report)}")
    run.bold = True
    run.font.name = WORD_STYLES.font_name
    run.font.size = Pt(WORD_STYLES.title_size_pt)

    info = document.add_paragraph()
    info.add_run(f"Период: {_format_date(report.period_start)}").bold = True
    info.add_run(f"   Бюджет: {_format_amount(report.budget)}   ")
    info.add_run(f"Итог: {_format_amount(report.total_expenses)}   ")
    info.add_run(f"Остаток: {_format_amount(report.balance)}")

    table = document.add_table(rows=1, cols=4)
    table.style = "Table Grid"
    header_cells = table.rows[0].cells
    headers = ("Дата", "Основание расхода", "Расход", "Чек")
    for cell, text in zip(header_cells, headers, strict=True):
        cell.text = text
        _set_cell_shading(cell, "D9D9D9")
        _set_cell_text_style(cell, bold=True, size_pt=WORD_STYLES.table_font_size_pt)

    for expense in expenses:
        row = table.add_row().cells
        row[0].text = _format_date(expense.expense_date)
        row[1].text = expense.category
        row[2].text = _format_amount(expense.amount)
        row[3].text = ""

        receipt_path = expense.receipt_processed_path or expense.receipt_original_path
        if receipt_path and Path(receipt_path).exists():
            paragraph = row[3].paragraphs[0]
            paragraph.alignment = 1
            paragraph.add_run().add_picture(
                _image_stream_for_docx(Path(receipt_path)),
                height=Cm(WORD_STYLES.receipt_height_cm),
            )

        for cell in row:
            _set_cell_text_style(cell, size_pt=WORD_STYLES.table_font_size_pt)

    total_row = table.add_row().cells
    total_row[0].text = ""
    total_row[1].text = "ИТОГО:"
    total_row[2].text = _format_amount(report.total_expenses)
    total_row[3].text = ""
    for idx, cell in enumerate(total_row):
        _set_cell_shading(cell, "E2F0D9")
        _set_cell_text_style(cell, bold=True, size_pt=WORD_STYLES.table_font_size_pt)
        if idx == 1:
            cell.paragraphs[0].alignment = 2

    balance = document.add_paragraph()
    balance.add_run(f"Остаток: {_format_amount(report.balance)} тг").bold = True

    document.save(output)
    logger.info("Word-отчёт сохранён: %s", output)
    return output
