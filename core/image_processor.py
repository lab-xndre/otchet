"""Предобработка изображений чеков перед OCR."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageEnhance, ImageFilter, ImageOps

logger = logging.getLogger(__name__)

try:  # pragma: no cover - зависит от окружения
    import cv2
    import numpy as np
except Exception:  # pragma: no cover - fallback без OpenCV
    cv2 = None
    np = None


@dataclass(frozen=True)
class ProcessedImage:
    """Результат обработки изображения чека."""

    original_path: Path
    processed_path: Path
    width: int
    height: int
    rotated_degrees: int = 0
    detected_receipt: bool = False


def _load_pil_image(path: Path) -> Image.Image:
    """Загружает изображение с учётом EXIF-ориентации."""

    image = Image.open(path)
    return ImageOps.exif_transpose(image).convert("RGB")


def _try_detect_receipt_bounds(image: Image.Image) -> tuple[int, int, int, int] | None:
    """Пытается найти крупный контур, похожий на чек."""

    if cv2 is None or np is None:
        return None

    try:
        rgb = cv2.cvtColor(np.array(image), cv2.COLOR_RGB2BGR)
        gray = cv2.cvtColor(rgb, cv2.COLOR_BGR2GRAY)
        blur = cv2.GaussianBlur(gray, (5, 5), 0)
        edges = cv2.Canny(blur, 50, 150)
        contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    except Exception as exc:
        logger.debug("Receipt bounds detection skipped: %s", exc)
        return None

    best: tuple[int, int, int, int] | None = None
    best_area = 0.0
    image_area = image.width * image.height
    for contour in contours:
        area = cv2.contourArea(contour)
        if area < image_area * 0.1 or area <= best_area:
            continue
        x, y, w, h = cv2.boundingRect(contour)
        if w <= 0 or h <= 0:
            continue
        best = (x, y, w, h)
        best_area = area
    return best


def _warp_and_crop(image: Image.Image, bounds: tuple[int, int, int, int] | None) -> Image.Image:
    """Обрезает изображение по найденным границам чека или возвращает исходное."""

    if bounds is None:
        return image
    x, y, w, h = bounds
    return image.crop((x, y, x + w, y + h))


def _rotate_to_portrait(image: Image.Image) -> tuple[Image.Image, int]:
    """Поворачивает изображение в портретную ориентацию, если оно лежит боком."""

    if image.width > image.height:
        return image.rotate(90, expand=True), 90
    return image, 0


def _enhance_receipt(image: Image.Image) -> Image.Image:
    """Усиливает контраст и читабельность текста."""

    gray = ImageOps.grayscale(image)
    gray = ImageOps.autocontrast(gray)
    gray = ImageEnhance.Contrast(gray).enhance(1.6)
    gray = ImageEnhance.Sharpness(gray).enhance(1.3)
    return gray.filter(ImageFilter.MedianFilter(size=3))


def process_receipt_image(
    input_path: Path,
    output_path: Path | None = None,
) -> ProcessedImage:
    """Предобрабатывает чек для OCR и сохраняет результат на диск."""

    source = Path(input_path)
    target = Path(output_path) if output_path else source.with_name(f"{source.stem}_processed.jpg")
    target.parent.mkdir(parents=True, exist_ok=True)

    image = _load_pil_image(source)
    receipt_bounds = _try_detect_receipt_bounds(image)
    image = _warp_and_crop(image, receipt_bounds)
    image, rotated_degrees = _rotate_to_portrait(image)
    image = _enhance_receipt(image)

    image.save(target, format="JPEG", quality=92, optimize=True)
    logger.info("Изображение чека обработано: %s -> %s", source, target)
    return ProcessedImage(
        original_path=source,
        processed_path=target,
        width=image.width,
        height=image.height,
        rotated_degrees=rotated_degrees,
        detected_receipt=receipt_bounds is not None,
    )
