"""OCR-обёртка для чеков и извлечение ключевых полей."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from .classifier import ClassificationResult, classify_category
from .date_parser import parse_date_text

logger = logging.getLogger(__name__)

@dataclass(frozen=True)
class OCRLine:
    """Одна строка OCR с уверенностью и координатами."""

    text: str
    confidence: float
    bbox: Any | None = None


@dataclass(frozen=True)
class OCRResult:
    """Набор результатов OCR по одному чеку."""

    text: str
    lines: tuple[OCRLine, ...]
    confidence: float
    detected_date: str | None = None
    detected_amount: float | None = None
    detected_merchant: str | None = None
    category: ClassificationResult | None = None


@dataclass(frozen=True)
class ReceiptData:
    """Совместимый результат извлечения данных чека для Telegram-слоя."""

    receipt_date: date
    amount: float
    amount_options: tuple[float, ...]
    merchant: str | None
    raw_text: str
    confidence: float | None


MONEY_PATTERN = re.compile(
    r"(?<!\d)(?:\d{1,3}(?:[ \u00a0]\d{3})+|\d+)(?:[,.]\d{2})?(?!\d)"
)
DATE_TIME_NEIGHBORS = frozenset("./-:")


def _looks_like_date_or_time_part(text: str, start: int, end: int) -> bool:
    before = text[start - 1] if start > 0 else ""
    after = text[end] if end < len(text) else ""
    return before in DATE_TIME_NEIGHBORS or after in DATE_TIME_NEIGHBORS


def parse_money_value(text: str) -> float | None:
    """Преобразует денежную сумму из текста чека в число."""

    normalized = text.replace("\u00a0", " ").strip()
    lines = [line.strip() for line in normalized.splitlines() if line.strip()]

    preferred_lines = [
        line
        for line in lines
        if any(marker in line.lower() for marker in ("итог", "итого", "total", "к оплате", "сумма"))
    ]
    search_space = preferred_lines or lines or [normalized]

    found: list[float] = []
    for line in search_space:
        for match in MONEY_PATTERN.finditer(line):
            if _looks_like_date_or_time_part(line, match.start(), match.end()):
                continue
            candidate = match.group(0)
            cleaned = candidate.replace(" ", "").replace(",", ".")
            try:
                value = float(cleaned)
            except ValueError:
                continue
            if value > 0:
                found.append(value)

    if not found:
        return None

    # Сначала берём сумму из строк с подсказками, затем наибольшую денежную величину.
    for value in found:
        if value >= 10:
            return value
    return found[-1]


def parse_amounts(text: str) -> tuple[float, ...]:
    """Возвращает все найденные суммы в порядке появления."""

    found: list[float] = []
    for match in MONEY_PATTERN.finditer(text):
        if _looks_like_date_or_time_part(text, match.start(), match.end()):
            continue
        candidate = match.group(0)
        cleaned = candidate.replace("\u00a0", " ").replace(" ", "").replace(",", ".")
        try:
            value = float(cleaned)
        except ValueError:
            continue
        if value > 0:
            found.append(value)
    return tuple(found)


def parse_merchant(text: str) -> str | None:
    """Берёт первую содержательную строку как название продавца."""

    for line in (line.strip() for line in text.splitlines()):
        if line:
            return line[:120]
    return None


def extract_receipt_fields(
    text: str,
    known_categories: list[str] | None = None,
    category_usage: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Извлекает дату, сумму, магазин и категорию из OCR-текста."""

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    detected_date = parse_date_text(text)
    detected_amount = parse_money_value(text)
    detected_merchant = lines[0] if lines else None
    category = classify_category(text, known_categories=known_categories, category_usage=category_usage)
    return {
        "date": detected_date,
        "amount": detected_amount,
        "merchant": detected_merchant,
        "category": category,
    }


def _load_paddle_ocr() -> Any:
    try:
        from paddleocr import PaddleOCR
    except Exception as exc:  # pragma: no cover - depends on optional native deps
        logger.warning("PaddleOCR is unavailable: %s", exc)
        raise RuntimeError("PaddleOCR is unavailable. Receipt amount can be entered manually.") from exc
    return PaddleOCR


class ReceiptOCR:
    """Ленивая обёртка над PaddleOCR."""

    def __init__(self, lang: str = "ru", use_gpu: bool = False) -> None:
        self._lang = lang
        self._use_gpu = use_gpu
        self._engine: Any | None = None

    def _get_engine(self) -> Any:
        """Создаёт движок OCR при первом обращении."""

        if self._engine is None:
            PaddleOCR = _load_paddle_ocr()
            self._engine = PaddleOCR(lang=self._lang, use_angle_cls=True, use_gpu=self._use_gpu, show_log=False)
        return self._engine

    def read_image(
        self,
        image_path: Path,
        known_categories: list[str] | None = None,
        category_usage: dict[str, int] | None = None,
    ) -> OCRResult:
        """Запускает OCR по изображению чека."""

        engine = self._get_engine()
        raw_result = engine.ocr(str(image_path), cls=True)
        lines: list[OCRLine] = []
        parts: list[str] = []
        confidences: list[float] = []

        for group in raw_result or []:
            for bbox, payload in group:
                text = str(payload[0]).strip()
                confidence = float(payload[1]) if len(payload) > 1 else 0.0
                if not text:
                    continue
                lines.append(OCRLine(text=text, confidence=confidence, bbox=bbox))
                parts.append(text)
                confidences.append(confidence)

        text = "\n".join(parts)
        extracted = extract_receipt_fields(text, known_categories=known_categories, category_usage=category_usage)
        return OCRResult(
            text=text,
            lines=tuple(lines),
            confidence=(sum(confidences) / len(confidences)) if confidences else 0.0,
            detected_date=extracted["date"].isoformat() if extracted["date"] else None,
            detected_amount=extracted["amount"],
            detected_merchant=extracted["merchant"],
            category=extracted["category"],
        )

    def read_text(
        self,
        image_path: Path,
        known_categories: list[str] | None = None,
        category_usage: dict[str, int] | None = None,
    ) -> OCRResult:
        """Алиас для чтения текста с изображения."""

        return self.read_image(image_path, known_categories=known_categories, category_usage=category_usage)


def read_and_extract(image_path: Path) -> ReceiptData:
    """Запускает OCR и возвращает дату, сумму, продавца и сырой текст."""

    result = ReceiptOCR().read_image(image_path)
    amount_options = parse_amounts(result.text)
    if result.detected_amount is not None and all(abs(result.detected_amount - option) > 0.009 for option in amount_options):
        amount_options = (float(result.detected_amount), *amount_options)
    return ReceiptData(
        receipt_date=date.fromisoformat(result.detected_date) if result.detected_date else date.today(),
        amount=float(result.detected_amount or 0),
        amount_options=amount_options,
        merchant=result.detected_merchant,
        raw_text=result.text,
        confidence=result.confidence,
    )
