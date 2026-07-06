"""Предобработка изображений чеков перед OCR."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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


@dataclass(frozen=True)
class _ReceiptDetection:
    bounds: tuple[int, int, int, int]
    quadrilateral: tuple[tuple[float, float], ...] | None = None


def _load_pil_image(path: Path) -> Image.Image:
    """Загружает изображение с учётом EXIF-ориентации."""

    image = Image.open(path)
    return ImageOps.exif_transpose(image).convert("RGB")


def _order_points(points: Any) -> tuple[tuple[float, float], ...]:
    """Возвращает точки в порядке: левый верх, правый верх, правый низ, левый низ."""

    pts = np.asarray(points, dtype="float32").reshape(4, 2)
    sums = pts.sum(axis=1)
    diffs = np.diff(pts, axis=1).reshape(4)

    ordered = np.zeros((4, 2), dtype="float32")
    ordered[0] = pts[np.argmin(sums)]
    ordered[2] = pts[np.argmax(sums)]
    ordered[1] = pts[np.argmin(diffs)]
    ordered[3] = pts[np.argmax(diffs)]
    return tuple((float(x), float(y)) for x, y in ordered)


def _try_detect_receipt(image: Image.Image) -> _ReceiptDetection | None:
    """Пытается найти крупный контур, похожий на чек."""

    if cv2 is None or np is None:
        return None

    try:
        rgb = cv2.cvtColor(np.array(image), cv2.COLOR_RGB2BGR)
        gray = cv2.cvtColor(rgb, cv2.COLOR_BGR2GRAY)
        blur = cv2.GaussianBlur(gray, (5, 5), 0)
        edges = cv2.Canny(blur, 50, 150)
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
        edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, kernel)
        contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    except Exception as exc:
        logger.debug("Receipt detection skipped: %s", exc)
        return None

    best_detection: _ReceiptDetection | None = None
    best_area = 0.0
    image_area = image.width * image.height
    for contour in contours:
        area = cv2.contourArea(contour)
        if area < image_area * 0.1 or area <= best_area:
            continue
        x, y, w, h = cv2.boundingRect(contour)
        if w <= 0 or h <= 0:
            continue

        quadrilateral = None
        perimeter = cv2.arcLength(contour, True)
        for epsilon_factor in (0.02, 0.03, 0.04, 0.05):
            approx = cv2.approxPolyDP(contour, epsilon_factor * perimeter, True)
            if len(approx) == 4 and cv2.isContourConvex(approx):
                quadrilateral = _order_points(approx)
                break

        best_detection = _ReceiptDetection(bounds=(x, y, w, h), quadrilateral=quadrilateral)
        best_area = area
    return best_detection


def _warp_perspective(image: Image.Image, points: tuple[tuple[float, float], ...]) -> Image.Image | None:
    """Выравнивает чек по четырём найденным углам."""

    if cv2 is None or np is None:
        return None

    tl, tr, br, bl = (np.asarray(point, dtype="float32") for point in points)
    width_top = np.linalg.norm(tr - tl)
    width_bottom = np.linalg.norm(br - bl)
    height_right = np.linalg.norm(br - tr)
    height_left = np.linalg.norm(bl - tl)
    max_width = max(int(round(width_top)), int(round(width_bottom)), 1)
    max_height = max(int(round(height_right)), int(round(height_left)), 1)
    if max_width < 16 or max_height < 16:
        return None

    source = np.asarray(points, dtype="float32")
    target = np.asarray(
        [
            [0, 0],
            [max_width - 1, 0],
            [max_width - 1, max_height - 1],
            [0, max_height - 1],
        ],
        dtype="float32",
    )
    try:
        matrix = cv2.getPerspectiveTransform(source, target)
        warped = cv2.warpPerspective(np.array(image), matrix, (max_width, max_height))
    except Exception as exc:
        logger.debug("Receipt perspective transform skipped: %s", exc)
        return None
    return Image.fromarray(warped).convert("RGB")


def _warp_and_crop(image: Image.Image, detection: _ReceiptDetection | None) -> Image.Image:
    """Выравнивает чек по углам или безопасно обрезает по границам."""

    if detection is None:
        return image

    if detection.quadrilateral is not None:
        warped = _warp_perspective(image, detection.quadrilateral)
        if warped is not None:
            return warped

    x, y, w, h = detection.bounds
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
    receipt_detection = _try_detect_receipt(image)
    image = _warp_and_crop(image, receipt_detection)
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
        detected_receipt=receipt_detection is not None,
    )
