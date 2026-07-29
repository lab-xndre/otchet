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


@dataclass(frozen=True)
class _AmountCandidate:
    """A plausible receipt amount ranked by nearby payment context."""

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


def _is_negative_payment_status(text: str) -> bool:
    raw = re.sub(r"[^a-z0-9]", "", text.lower())
    normalized = _normalize_label(text)
    english_markers = (
        "unpaid",
        "notpaid",
        "notyetpaid",
        "paymentfailed",
        "paymentdeclined",
        "paymentcancelled",
        "paymentcanceled",
    )
    russian_markers = (
        "неоплачен",
        "оплатанепрошла",
        "платежнепрошел",
        "платёжнепрошёл",
        "платежотклонен",
        "платёжотклонён",
        "оплатаотменена",
    )
    return any(marker in raw for marker in english_markers) or any(
        marker in normalized for marker in russian_markers
    )


def _total_label_score(text: str) -> int:
    """Returns a confidence weight when a line resembles a receipt total label."""

    if _is_negative_payment_status(text):
        return 0
    raw = re.sub(r"[^a-z0-9]", "", text.lower())
    normalized = _normalize_label(text)
    if re.search(r"t[o0]t[a@]l", raw):
        return 140
    if "\u0438\u0442\u043e\u0433" in normalized:
        return 140
    if "\u043a\u043e\u043f\u043b\u0430\u0442" in normalized or "\u043a\u0432\u044b\u0434\u0430\u0447\u0435" in normalized:
        return 135
    if "\u043e\u043f\u043b\u0430\u0447\u0435\u043d" in normalized or "paid" in raw:
        return 130
    if "\u0431\u0430\u043d\u043a\u043e\u0432\u0441\u043a" in normalized and (
        "\u0441\u0447\u0435\u0442" in normalized or "\u0441\u0447\u0451\u0442" in normalized
    ):
        return 125
    if "payment" in raw or "\u043e\u043f\u043b\u0430\u0442" in normalized:
        return 120
    if "\u0441\u0443\u043c\u043c\u0430\u043f\u043b\u0430\u0442\u0435\u0436" in normalized or "amountpaid" in raw:
        return 115
    if "\u0441\u0443\u043c\u043c" in normalized or "\u0432\u0441\u0435\u0433\u043e" in normalized or "amount" in raw:
        return 95
    return 0


def _has_currency_hint(text: str) -> bool:
    return bool(re.search(r"(?:тг|тенге|kzt|₸|руб|р\.|usd|eur)", text, re.IGNORECASE))


def _amount_may_precede_label(text: str) -> bool:
    """Allow amount-above-label layouts only for explicit payment status labels."""

    if _is_negative_payment_status(text):
        return False
    raw = re.sub(r"[^a-z0-9]", "", text.lower())
    normalized = _normalize_label(text)
    return "оплачен" in normalized or "paid" in raw or "paymentcomplete" in raw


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

        # OCR can split a footer into label, currency, and amount lines. Prefer
        # the label and following lines so the final item above ИТОГО is not used.
        label_candidates: list[_TotalCandidate] = []
        for offset in range(0, 3):
            amount_index = label_index + offset
            if amount_index >= len(lines):
                break
            amount_line = lines[amount_index]
            money_matches = list(MONEY_PATTERN.finditer(amount_line))
            equals_index = amount_line.rfind("=")
            if equals_index >= 0:
                money_matches = [match for match in money_matches if match.start() > equals_index]
            for match in money_matches:
                if _looks_like_date_or_time_part(amount_line, match.start(), match.end()):
                    continue
                value = _parse_money_match(match)
                if value is None:
                    continue
                score = label_score + (28 - offset * 12) + (6 if _has_currency_hint(amount_line) else 0)
                label_candidates.append(_TotalCandidate(amount=value, score=score, line_index=amount_index))

        # Some electronic receipts print the amount directly above "Оплачено".
        # Use that layout only when no amount exists on or below the label.
        if not label_candidates and label_index > 0 and _amount_may_precede_label(label_line):
            amount_index = label_index - 1
            amount_line = lines[amount_index]
            money_matches = list(MONEY_PATTERN.finditer(amount_line))
            equals_index = amount_line.rfind("=")
            if equals_index >= 0:
                money_matches = [match for match in money_matches if match.start() > equals_index]
            for match in money_matches:
                if _looks_like_date_or_time_part(amount_line, match.start(), match.end()):
                    continue
                value = _parse_money_match(match)
                if value is not None:
                    label_candidates.append(
                        _TotalCandidate(
                            amount=value,
                            score=label_score + 10 + (6 if _has_currency_hint(amount_line) else 0),
                            line_index=amount_index,
                        )
                    )
        candidates.extend(label_candidates)

    if candidates:
        # A later footer reading wins ties: the final payment line is usually the
        # most reliable OCR result when an image is processed more than once.
        return max(candidates, key=lambda candidate: (candidate.score, candidate.line_index))
    return None


def _meaningful_amount_options(text: str, limit: int = 3) -> tuple[float, ...]:
    """Returns a short, ranked list of amounts suitable for user confirmation."""

    lines = [line.strip() for line in text.replace("\u00a0", " ").splitlines() if line.strip()]
    candidates: list[_AmountCandidate] = []

    for line_index, line in enumerate(lines):
        nearby_label_score = 0
        for label_index in range(max(0, line_index - 1), min(len(lines), line_index + 2)):
            label_score = _total_label_score(lines[label_index])
            if label_score:
                nearby_label_score = max(nearby_label_score, label_score - 12 * abs(line_index - label_index))

        parsed_matches: list[tuple[re.Match[str], float, int]] = []
        for match in MONEY_PATTERN.finditer(line):
            if _looks_like_date_or_time_part(line, match.start(), match.end()):
                continue
            value = _parse_money_match(match)
            if value is None:
                continue
            local_context = line[max(0, match.start() - 8) : min(len(line), match.end() + 8)]
            currency_score = 30 if _has_currency_hint(local_context) else 0
            equals_score = 20 if line[max(0, match.start() - 2) : match.start()].rstrip().endswith("=") else 0
            parsed_matches.append((match, value, currency_score + equals_score))

        equals_index = line.rfind("=")
        if equals_index >= 0:
            parsed_matches = [item for item in parsed_matches if item[0].start() > equals_index]

        if nearby_label_score:
            anchored = [item for item in parsed_matches if item[2] > 0]
            selected_matches = anchored or parsed_matches[-1:]
        else:
            selected_matches = [item for item in parsed_matches if item[2] > 0]

        for _match, value, context_score in selected_matches:
            candidates.append(
                _AmountCandidate(
                    amount=value,
                    score=nearby_label_score + context_score,
                    line_index=line_index,
                )
            )

    ordered: list[float] = []
    for candidate in sorted(candidates, key=lambda item: (item.score, item.line_index), reverse=True):
        if not any(abs(candidate.amount - existing) < 0.009 for existing in ordered):
            ordered.append(candidate.amount)
        if len(ordered) == limit:
            break
    return tuple(ordered)


def parse_money_value(text: str) -> float | None:
    """Преобразует денежную сумму из текста чека в число."""

    labeled_total = _find_labeled_total(text)
    if labeled_total is not None:
        return labeled_total.amount

    options = _meaningful_amount_options(text, limit=1)
    return options[0] if options else None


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
    def _needs_orientation_retry(lines: list[OCRLine]) -> bool:
        """Retry upside-down input only when the cheap first pass is weak."""

        if not lines:
            return True
        text = "\n".join(line.text for line in lines)
        average_confidence = sum(line.confidence for line in lines) / len(lines)
        labeled_total = _find_labeled_total(text)
        if labeled_total is not None and labeled_total.score >= 110:
            return False
        if _parse_receipt_date(text) is not None and average_confidence >= 0.55:
            return False
        return len(lines) < 6 or average_confidence < 0.72

    @staticmethod
    def _load_image(image_path: Path, *, report_oriented: bool = True) -> Any:
        from PIL import Image, ImageEnhance, ImageOps

        with Image.open(image_path) as source:
            image = ImageOps.exif_transpose(source).convert("L")
        if report_oriented:
            # Processed receipts are stored clockwise for Word; restore their
            # reading orientation before OCR when no upright intermediate was
            # supplied.
            image = image.rotate(90, expand=True)
        image = ImageOps.autocontrast(image)
        scale = min(2.5, max(1.0, 1600 / max(image.width, 1)))
        if scale > 1:
            image = image.resize(
                (round(image.width * scale), round(image.height * scale)),
                Image.Resampling.LANCZOS,
            )
        return ImageEnhance.Contrast(image).enhance(1.25)

    @staticmethod
    def _ocr_variants(image: Any) -> tuple[Any, ...]:
        """Build OCR-only variants; report images remain untouched and in color."""

        try:
            import cv2
            import numpy as np
            from PIL import Image

            pixels = np.asarray(image.convert("L"))
            denoised = cv2.fastNlMeansDenoising(
                pixels,
                None,
                h=5,
                templateWindowSize=7,
                searchWindowSize=21,
            )
            clahe = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(8, 8)).apply(denoised)
            block_size = max(31, (min(pixels.shape) // 24) | 1)
            block_size = min(block_size, 101)
            adaptive = cv2.adaptiveThreshold(
                denoised,
                255,
                cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                cv2.THRESH_BINARY,
                block_size,
                13,
            )
            return image, Image.fromarray(clahe), Image.fromarray(adaptive)
        except Exception as exc:  # pragma: no cover - OpenCV/backend dependent
            logger.debug("Additional OCR variants unavailable: %s", exc)
            return (image,)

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
            config=f"--dpi 300 --oem 1 --psm {psm} -c preserve_interword_spaces=1",
            output_type=tesseract.Output.DICT,
        )
        return self._collect_tesseract_lines(data)

    def _read_with_tesseract(
        self,
        image_path: Path,
        *,
        report_oriented: bool = True,
    ) -> list[OCRLine]:
        tesseract = _load_tesseract()
        image = self._load_image(image_path, report_oriented=report_oriented)
        passes: list[list[OCRLine]] = []
        full_passes: list[list[OCRLine]] = []

        def pass_rank(pass_lines: list[OCRLine]) -> tuple[int, int, float, int]:
            text = "\n".join(line.text for line in pass_lines)
            total = _find_labeled_total(text)
            average_confidence = sum(line.confidence for line in pass_lines) / len(pass_lines)
            return (
                total.score if total is not None else 0,
                1 if _parse_receipt_date(text) is not None else 0,
                average_confidence,
                len(pass_lines),
            )

        def add_pass(pass_lines: list[OCRLine]) -> bool:
            if not pass_lines:
                return False
            passes.append(pass_lines)
            text = "\n".join(line.text for line in pass_lines)
            return not self._needs_footer_retry(pass_lines, text)

        # The normal grayscale image is cheap and usually sufficient. Build
        # denoised/binary variants only after the first pass proves uncertain.
        base_lines = self._read_tesseract_pass(tesseract, image, psm=6)
        if base_lines:
            full_passes.append(base_lines)
        if add_pass(base_lines):
            return passes[-1]

        working_image = image
        if self._needs_orientation_retry(base_lines):
            upside_down_candidate = image.rotate(180, expand=True)
            rotated_lines = self._read_tesseract_pass(
                tesseract,
                upside_down_candidate,
                psm=6,
            )
            if rotated_lines:
                full_passes.append(rotated_lines)
            if add_pass(rotated_lines):
                return passes[-1]
            if rotated_lines and (
                not base_lines or pass_rank(rotated_lines) > pass_rank(base_lines)
            ):
                working_image = upside_down_candidate

        variants = self._ocr_variants(working_image)
        for variant in variants[1:]:
            pass_lines = self._read_tesseract_pass(tesseract, variant, psm=6)
            if pass_lines:
                full_passes.append(pass_lines)
            if add_pass(pass_lines):
                return passes[-1]

        # The lower half normally contains ИТОГО/ОПЛАЧЕНО. PSM 11 helps
        # when the label and right-aligned amount are separated by shadows.
        # Bound worst-case CPU usage: after the optional 180° check, retry at
        # most the two strongest enhanced footer variants.
        footer_variants = list(reversed(variants))[:2]
        for index, variant in enumerate(footer_variants):
            footer = self._footer_image_for_retry(variant)
            if footer is None:
                continue
            footer_lines = self._read_tesseract_pass(
                tesseract,
                footer,
                psm=11 if index == 0 else 6,
            )
            if add_pass(footer_lines):
                if not full_passes:
                    return footer_lines
                best_full = max(full_passes, key=pass_rank)
                boundary = OCRLine(text="OCR_SECTION_BOUNDARY", confidence=1.0)
                return [*best_full, boundary, boundary, *footer_lines]

        if not passes:
            return []

        return max(passes, key=pass_rank)

    def _read_with_paddle(
        self,
        image_path: Path,
        *,
        report_oriented: bool = True,
    ) -> list[OCRLine]:
        if self._paddle_engine is None:
            PaddleOCR = _load_paddle_ocr()
            self._paddle_engine = PaddleOCR(
                lang=self._paddle_lang,
                use_angle_cls=True,
                use_gpu=self._use_gpu,
                show_log=False,
            )
        import numpy as np

        upright_image = self._load_image(
            image_path,
            report_oriented=report_oriented,
        ).convert("RGB")
        return self._collect_paddle_lines(
            self._paddle_engine.ocr(np.asarray(upright_image), cls=True)
        )

    def read_image(
        self,
        image_path: Path,
        known_categories: list[str] | None = None,
        category_usage: dict[str, int] | None = None,
        *,
        report_oriented: bool = True,
    ) -> OCRResult:
        """Запускает OCR по изображению чека."""

        try:
            lines = self._read_with_tesseract(
                image_path,
                report_oriented=report_oriented,
            )
        except Exception as tesseract_error:  # pragma: no cover - depends on installed binary
            logger.warning("Tesseract OCR failed: %s", tesseract_error)
            try:
                lines = self._read_with_paddle(
                    image_path,
                    report_oriented=report_oriented,
                )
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
        *,
        report_oriented: bool = True,
    ) -> OCRResult:
        """Алиас для чтения текста с изображения."""

        return self.read_image(
            image_path,
            known_categories=known_categories,
            category_usage=category_usage,
            report_oriented=report_oriented,
        )


def read_and_extract(
    image_path: Path,
    *,
    report_oriented: bool = True,
) -> ReceiptData:
    """Запускает OCR и возвращает дату, сумму, продавца и сырой текст."""

    result = ReceiptOCR().read_image(
        image_path,
        report_oriented=report_oriented,
    )
    if result.total_confident and result.detected_amount is not None:
        amount_options = (float(result.detected_amount),)
    else:
        amount_options = _meaningful_amount_options(result.text)
    if (
        not result.total_confident
        and result.detected_amount is not None
        and all(abs(result.detected_amount - option) > 0.009 for option in amount_options)
    ):
        amount_options = (float(result.detected_amount), *amount_options)
    amount_options = amount_options[:3]
    return ReceiptData(
        receipt_date=date.fromisoformat(result.detected_date) if result.detected_date else date.today(),
        amount=float(result.detected_amount or 0),
        amount_options=amount_options,
        merchant=result.detected_merchant,
        raw_text=result.text,
        confidence=result.confidence,
        total_confident=result.total_confident,
    )
