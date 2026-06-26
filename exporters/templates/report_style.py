"""Цвета, размеры и общие настройки оформления отчётов."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class WordStyles:
    """Настройки оформления Word-отчёта."""

    font_name: str = "Times New Roman"
    font_size_pt: int = 12
    title_size_pt: int = 16
    table_font_size_pt: int = 11
    receipt_height_cm: float = 3.5


@dataclass(frozen=True)
class ExcelStyles:
    """Настройки оформления Excel-отчёта."""

    header_fill: str = "D9E2F3"
    total_fill: str = "E2F0D9"
    warning_fill: str = "FCE4D6"
    title_fill: str = "1F4E78"
    title_font: str = "FFFFFF"
    currency_format: str = '#,##0.00'
    percent_format: str = '0%'


WORD_STYLES = WordStyles()
EXCEL_STYLES = ExcelStyles()

