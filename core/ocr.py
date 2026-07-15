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
    total_confident: bool = False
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
    total_confident: bool = False


@dataclass(frozen=True)
class _TotalCandidate:
    """A money value tied to a total label in the receipt footer."""

    amount: float
    score: int
    line_index: int


NUMERIC_OCR_CHARS = "0-9OoОоIlІі|SsЗзВвБбGg"
MONEY_PATTERN = re.compile(
    rf"(?<![{NUMERIC_OCR_CHARS}])"
    rf"(?:[{NUMERIC_OCR_CHARS}]{{1,3}}(?:[ \u00a0][{NUMERIC_OCR_CHARS}]{{3}})+|[{NUMERIC_OCR_CHARS}]+)"
    rf"(?:[,.][{NUMERIC_OCR_CHARS}]{{1,2}})?"
    rf"(?![{NUMERIC_OCR_CHARS}])"
)
ISO_DATE_PATTERN = re.compile(
    rf"(?<![{NUMERIC_OCR_CHARS}])"
    rf"(?P<year>[{NUMERIC_OCR_CHARS}]{{4}})\s*[./-]\s*"
    rf"(?P<month>[{NUMERIC_OCR_CHARS}]{{1,2}})\s*[./-]\s*"
    rf"(?P<day>[{NUMERIC_OCR_CHARS}]{{1,2}})"
    rf"(?![{NUMERIC_OCR_CHARS}])"
)
DATE_TIME_NEIGHBORS = frozenset("./-:")
OCR_DIGIT_TRANSLATION = str.maketrans(
    {
        "O": "0",
        "o": "0",
        "О": "0",
        "о": "0",
        "I": "1",
        "l": "1",
        "І": "1",
        "і": "1",
        "|": "1",
        "S": "5",
        "s": "5",
        "З": "3",
        "з": "3",
        "В": "8",
        "в": "8",
        "Б": "8",
        "б": "8",
        "G": "6",
        "g": "6",
    }
)
LATIN_TO_CYRILLIC = str.maketrans(
    {
        "a": "а",
        "b": "в",
        "c": "с",
        "e": "е",
        "h": "н",
        "k": "к",
        "m": "м",
        "o": "о",
        "p": "р",
        "t": "т",
        "x": "х",
        "y": "у",
    }
)


def _looks_like_date_or_time_part(text: str, start: int, end: int) -> bool:
    before = text[start - 1] if start > 0 else ""
    after = text[end] if end < len(text) else ""
    return before in DATE_TIME_NEIGHBORS or after in DATE_TIME_NEIGHBORS


def _parse_money_match(match: re.Match[str]) -> float | None:
    """Converts an OCR money token while correcting common digit lookalikes."""

    raw_value = match.group(0)
    # A real digit keeps letters in merchant/item names from becoming amounts.
    # It still covers mixed OCR tokens such as ``5ll0,0O``.
    if not re.search(r"\d", raw_value):
        return None
    cleaned = raw_value.translate(OCR_DIGIT_TRANSLATION)
    cleaned = cleaned.replace("\u00a0", " ").replace(" ", "").replace(",", ".")
    try:
        value = float(cleaned)
    except ValueError:
        return None
    return value if value > 0 else None


def _normalize_label(text: str) -> str:
    """Normalizes mixed Latin/Cyrillic OCR text used in receipt footer labels."""

    return re.sub(r"[^a-zа-яё0-9]", "", text.lower().translate(LATIN_TO_CYRILLIC)).replace("0", "о")


def _total_label_score(text: str) -> int:
    """Returns a confidence weight when a line resembles a receipt total label."""

    raw = re.sub(r"[^a-z0-9]", "", text.lower())
    normalized = _normalize_label(text)
    if re.search(r"t[o0]t[a@]l", raw):
        return 120
    if "итог" in normalized:
        return 120
    if "коплат" in normalized or "квыдаче" in normalized:
        return 115
    if "банковск" in normalized and ("счет" in normalized or "счёт" in normalized):
        return 110
    if "сумм" in normalized or "всего" in normalized:
        return 100
    return 0


def _has_currency_hint(text: str) -> bool:
    return bool(re.search(r"(?:тг|тенге|kzt|₸|руб|р\.|usd|eur)", text, re.IGNORECASE))


def _parse_receipt_date(text: str) -> date | None:
    """Parses ISO dates common on Kazakhstan receipts before generic date formats."""

    for match in ISO_DATE_PATTERN.finditer(text):
        try:
            parsed = date(
                int(match.group("year").translate(OCR_DIGIT_TRANSLATION)),
                int(match.group("month").translate(OCR_DIGIT_TRANSLATION)),
                int(match.group("day").translate(OCR_DIGIT_TRANSLATION)),
            )
        except ValueError:
            continue
        return parsed
    return parse_date_text(text)


def _find_labeled_total(text: str) -> _TotalCandidate | None:
    """Finds the best amount located next to a recognized receipt total label."""

    lines = [line.strip() for line in text.replace("\u00a0", " ").splitlines() if line.strip()]
    candidates: list[_TotalCandidate] = []

    for label_index, label_line in enumerate(lines):
        label_score = _total_label_score(label_line)
        if not label_score:
            continue

        # PaddleOCR can split a footer into label and amount lines. A small window
        # also handles a currency marker on the following line without scanning items.
        for offset in range(0, 3):
            amount_index = label_index + offset
            if amount_index >= len(lines):
                break
            amount_line = lines[amount_index]
            for match in MONEY_PATTERN.finditer(amount_line):
                if _looks_like_date_or_time_part(amount_line, match.start(), match.end()):
                    continue
                value = _parse_money_match(match)
                if value is None:
                    continue
                score = label_score + (28 - offset * 9) + (6 if _has_currency_hint(amount_line) else 0)
                candidates.append(_TotalCandidate(amount=value, score=score, line_index=amount_index))

    if candidates:
        # A later footer reading wins ties: the final payment line is usually the
        # most reliable OCR result when an image is processed more than once.
        return max(candidates, key=lambda candidate: (candidate.score, candidate.line_index))
    return None


def parse_money_value(text: str) -> float | None:
    """Преобразует денежную сумму из текста чека в число."""

    labeled_total = _find_labeled_total(text)
    if labeled_total is not None:
        return labeled_total.amount

    found = parse_amounts(text)
    return max(found) if found else None


def parse_amounts(text: str) -> tuple[float, ...]:
    """Возвращает все найденные суммы в порядке появления."""

    found: list[float] = []
    for match in MONEY_PATTERN.finditer(text):
        if _looks_like_date_or_time_part(text, match.start(), match.end()):
            continue
        value = _parse_money_match(match)
        if value is not None:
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
    detected_date = _parse_receipt_date(text)
    labeled_total = _find_labeled_total(text)
    detected_amount = labeled_total.amount if labeled_total is not None else parse_money_value(text)
    detected_merchant = lines[0] if lines else None
    category = classify_category(text, known_categories=known_categories, category_usage=category_usage)
    return {
        "date": detected_date,
        "amount": detected_amount,
        "total_confident": labeled_total is not None and labeled_total.score >= 110,
        "merchant": detected_merchant,
        "category": category,
    }


def _load_tesseract() -> Any:
    """Loads pytesseract and verifies that the system Tesseract binary is usable."""

    try:
        import pytesseract

        pytesseract.get_tesseract_version()
    except Exception as exc:  # pragma: no cover - depends on the deployed system package
        raise RuntimeError("Tesseract OCR is unavailable.") from exc
    return pytesseract


def _load_paddle_ocr() -> Any:
    """Loads Paddle only as an optional fallback for non-Railway installations."""

    try:
        from paddleocr import PaddleOCR
    except Exception as exc:  # pragma: no cover - optional native dependency
        raise RuntimeError("PaddleOCR is unavailable.") from exc
    return PaddleOCR


class ReceiptOCR:
    """CPU-friendly receipt OCR using Tesseract with an optional Paddle fallback."""

    TESSERACT_LANGUAGES = "rus+kaz+eng"

    def __init__(self, lang: str = TESSERACT_LANGUAGES, use_gpu: bool = False) -> None:
        self._tesseract_languages = self.TESSERACT_LANGUAGES if lang in {"ru", "rus"} else lang
        self._paddle_lang = "ru"
        self._use_gpu = use_gpu
        self._paddle_engine: Any | None = None

    @staticmethod
    def _collect_paddle_lines(raw_result: Any) -> list[OCRLine]:
        """Converts PaddleOCR's nested result format into stable OCR lines."""

        lines: list[OCRLine] = []
        for group in raw_result or []:
            for bbox, payload in group or []:
                text = str(payload[0]).strip()
                confidence = float(payload[1]) if len(payload) > 1 else 0.0
                if text:
                    lines.append(OCRLine(text=text, confidence=confidence, bbox=bbox))
        return lines

    @staticmethod
    def _collect_tesseract_lines(data: dict[str, list[Any]]) -> list[OCRLine]:
        """Groups pytesseract word-level data into lines with normalized confidence."""

        grouped: dict[tuple[Any, ...], list[tuple[str, float, int, int, int, int]]] = {}
        texts = data.get("text", [])
        for index, raw_text in enumerate(texts):
            text = str(raw_text).strip()
            try:
                confidence = float(data.get("conf", [])[index])
            except (IndexError, TypeError, ValueError):
                confidence = -1.0
            if not text or confidence < 0:
                continue

            def value(name: str, default: int = 0) -> int:
                try:
                    return int(float(data.get(name, [])[index]))
                except (IndexError, TypeError, ValueError):
                    return default

            key = (value("page_num"), value("block_num"), value("par_num"), value("line_num"))
            grouped.setdefault(key, []).append(
                (text, confidence / 100, value("left"), value("top"), value("width"), value("height"))
            )

        lines: list[OCRLine] = []
        for words in grouped.values():
            left = min(word[2] for word in words)
            top = min(word[3] for word in words)
            right = max(word[2] + word[4] for word in words)
            bottom = max(word[3] + word[5] for word in words)
            lines.append(
                OCRLine(
                    text=" ".join(word[0] for word in words),
                    confidence=sum(word[1] for word in words) / len(words),
                    bbox=(left, top, right - left, bottom - top),
                )
            )
        return lines

    @staticmethod
    def _needs_footer_retry(lines: list[OCRLine], text: str) -> bool:
        """Retries only weak or unlabeled footer reads to keep Railway CPU usage bounded."""

        labeled_total = _find_labeled_total(text)
        if labeled_total is None or labeled_total.score < 110:
            return True

        total_indexes = [index for index, line in enumerate(lines) if _total_label_score(line.text)]
        nearby_confidences: list[float] = []
        for index in total_indexes:
            for nearby_line in lines[index : index + 3]:
                if _total_label_score(nearby_line.text) or parse_amounts(nearby_line.text):
                    nearby_confidences.append(nearby_line.confidence)
        return bool(nearby_confidences) and sum(nearby_confidences) / len(nearby_confidences) < 0.72

    @staticmethod
    def _load_image(image_path: Path) -> Any:
        from PIL import Image, ImageEnhance, ImageOps

        with Image.open(image_path) as source:
            image = ImageOps.exif_transpose(source).convert("L")
        image = ImageOps.autocontrast(image)
        return ImageEnhance.Contrast(image).enhance(1.25)

    @staticmethod
    def _footer_image_for_retry(image: Any) -> Any | None:
        """Builds a compact, high-contrast bottom crop for a second OCR attempt."""

        try:
            from PIL import Image, ImageEnhance, ImageOps

            if image.width < 24 or image.height < 48:
                return None
            footer = image.crop((0, int(image.height * 0.52), image.width, image.height))
            scale = min(2.0, 1800 / footer.width)
            if scale > 1:
                footer = footer.resize(
                    (round(footer.width * scale), round(footer.height * scale)),
                    Image.Resampling.LANCZOS,
                )
            return ImageEnhance.Contrast(ImageOps.autocontrast(footer)).enhance(1.8)
        except Exception as exc:  # pragma: no cover - image/backend dependent
            logger.debug("Footer OCR retry skipped: %s", exc)
            return None

    def _read_tesseract_pass(self, tesseract: Any, image: Any, psm: int) -> list[OCRLine]:
        data = tesseract.image_to_data(
            image,
            lang=self._tesseract_languages,
            config=f"--oem 1 --psm {psm}",
            output_type=tesseract.Output.DICT,
        )
        return self._collect_tesseract_lines(data)

    def _read_with_tesseract(self, image_path: Path) -> list[OCRLine]:
        tesseract = _load_tesseract()
        image = self._load_image(image_path)
        lines = self._read_tesseract_pass(tesseract, image, psm=6)
        text = "\n".join(line.text for line in lines)

        if self._needs_footer_retry(lines, text):
            footer = self._footer_image_for_retry(image)
            if footer is not None:
                # PSM 6 keeps receipt rows together; PSM 11 recovers separated
                # left labels and right-aligned total values on low-quality photos.
                lines.extend(self._read_tesseract_pass(tesseract, footer, psm=6))
                lines.extend(self._read_tesseract_pass(tesseract, footer, psm=11))
        return lines

    def _read_with_paddle(self, image_path: Path) -> list[OCRLine]:
        if self._paddle_engine is None:
            PaddleOCR = _load_paddle_ocr()
            self._paddle_engine = PaddleOCR(
                lang=self._paddle_lang,
                use_angle_cls=True,
                use_gpu=self._use_gpu,
                show_log=False,
            )
        return self._collect_paddle_lines(self._paddle_engine.ocr(str(image_path), cls=True))

    def read_image(
        self,
        image_path: Path,
        known_categories: list[str] | None = None,
        category_usage: dict[str, int] | None = None,
    ) -> OCRResult:
        """Запускает OCR по изображению чека."""

        try:
            lines = self._read_with_tesseract(image_path)
        except Exception as tesseract_error:  # pragma: no cover - depends on installed binary
            logger.warning("Tesseract OCR failed: %s", tesseract_error)
            try:
                lines = self._read_with_paddle(image_path)
            except Exception as paddle_error:  # pragma: no cover - optional dependency
                raise RuntimeError("Receipt OCR is unavailable. Receipt amount can be entered manually.") from paddle_error

        text = "\n".join(line.text for line in lines)
        confidences = [line.confidence for line in lines]
        extracted = extract_receipt_fields(text, known_categories=known_categories, category_usage=category_usage)
        return OCRResult(
            text=text,
            lines=tuple(lines),
            confidence=(sum(confidences) / len(confidences)) if confidences else 0.0,
            detected_date=extracted["date"].isoformat() if extracted["date"] else None,
            detected_amount=extracted["amount"],
            total_confident=extracted["total_confident"],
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
    if result.total_confident and result.detected_amount is not None:
        amount_options = (float(result.detected_amount),)
    else:
        amount_options = parse_amounts(result.text)
    if (
        not result.total_confident
        and result.detected_amount is not None
        and all(abs(result.detected_amount - option) > 0.009 for option in amount_options)
    ):
        amount_options = (float(result.detected_amount), *amount_options)
    return ReceiptData(
        receipt_date=date.fromisoformat(result.detected_date) if result.detected_date else date.today(),
        amount=float(result.detected_amount or 0),
        amount_options=amount_options,
        merchant=result.detected_merchant,
        raw_text=result.text,
        confidence=result.confidence,
        total_confident=result.total_confident,
    )
