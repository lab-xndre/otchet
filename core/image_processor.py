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


def _contour_masks(gray: Any) -> list[Any]:
    """Build several masks because a paper edge may be weak or shadowed."""

    height, width = gray.shape[:2]
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    close_size = max(3, int(round(min(width, height) * 0.009)) | 1)
    close_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (close_size, close_size))
    masks: list[Any] = []

    for low, high in ((20, 70), (40, 120), (60, 180)):
        edges = cv2.Canny(blur, low, high)
        masks.append(cv2.morphologyEx(edges, cv2.MORPH_CLOSE, close_kernel, iterations=2))

    _, otsu = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    masks.append(cv2.morphologyEx(otsu, cv2.MORPH_CLOSE, close_kernel, iterations=2))

    shortest_side = min(width, height)
    if shortest_side >= 31:
        block_size = max(31, (shortest_side // 12) | 1)
        block_size = min(block_size, shortest_side if shortest_side % 2 else shortest_side - 1)
        adaptive = cv2.adaptiveThreshold(
            blur,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY,
            block_size,
            -3,
        )
        masks.append(cv2.morphologyEx(adaptive, cv2.MORPH_CLOSE, close_kernel, iterations=2))
    return masks


def _score_quadrilateral(points: Any, image_shape: tuple[int, int]) -> float | None:
    """Reject background contours and score a plausible receipt outline."""

    height, width = image_shape
    polygon = np.asarray(points, dtype="float32").reshape(4, 2)
    area = abs(cv2.contourArea(polygon)) / float(width * height)
    if not 0.07 <= area <= 0.90:
        return None

    ordered = np.asarray(_order_points(polygon), dtype="float32")
    top = np.linalg.norm(ordered[1] - ordered[0])
    bottom = np.linalg.norm(ordered[2] - ordered[3])
    left = np.linalg.norm(ordered[3] - ordered[0])
    right = np.linalg.norm(ordered[2] - ordered[1])
    shortest = min(top, bottom, left, right)
    longest = max(top, bottom, left, right)
    if shortest < 20 or longest / shortest > 9:
        return None

    x, y, w, h = cv2.boundingRect(polygon.astype("int32"))
    bounds_area = (w * h) / float(width * height)
    if bounds_area > 0.97 or w < width * 0.15 or h < height * 0.15:
        return None
    # A candidate spanning almost the entire width while starting near the
    # opposite edge is usually the photographed table, not the paper.
    min_x = polygon[:, 0].min()
    max_x = polygon[:, 0].max()
    if min_x < width * 0.04 or max_x > width * 0.98:
        return None
    if min_x < width * 0.25 and max_x > width * 0.97:
        return None

    return area * 2.0 + min(bounds_area, 0.75) + min(shortest / longest, 0.7)


def _detect_from_contours(gray: Any) -> tuple[float, _ReceiptDetection] | None:
    """Find quadrilaterals across edge, Otsu, and adaptive-threshold masks."""

    height, width = gray.shape[:2]
    best: tuple[float, _ReceiptDetection] | None = None
    for mask in _contour_masks(gray):
        contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            if cv2.contourArea(contour) < width * height * 0.035:
                continue
            perimeter = cv2.arcLength(contour, True)
            if perimeter <= 0:
                continue
            for epsilon_factor in (0.015, 0.025, 0.035, 0.05):
                approx = cv2.approxPolyDP(contour, epsilon_factor * perimeter, True)
                if len(approx) != 4 or not cv2.isContourConvex(approx):
                    continue
                score = _score_quadrilateral(approx, (height, width))
                if score is None:
                    continue
                x, y, w, h = cv2.boundingRect(approx)
                detection = _ReceiptDetection(
                    bounds=(x, y, w, h),
                    quadrilateral=_order_points(approx),
                )
                if best is None or score > best[0]:
                    best = (score, detection)
                break
    return best


def _vertical_line_candidates(edges: Any) -> list[tuple[float, float, float, float, float]]:
    """Return distinct long, nearly vertical lines from an edge image."""

    height, width = edges.shape[:2]
    lines = cv2.HoughLinesP(
        edges,
        1,
        np.pi / 180,
        threshold=max(45, int(width * 0.07)),
        minLineLength=max(50, int(height * 0.34)),
        maxLineGap=max(20, int(height * 0.05)),
    )
    if lines is None:
        return []

    candidates: list[tuple[float, float, float, float, float]] = []
    for x1, y1, x2, y2 in lines[:, 0]:
        dx, dy = float(x2 - x1), float(y2 - y1)
        length = float(np.hypot(dx, dy))
        if length < height * 0.34 or abs(dx) / length > 0.32:
            continue
        if y1 > y2:
            x1, y1, x2, y2 = x2, y2, x1, y1
        candidates.append((float(x1), float(y1), float(x2), float(y2), length))

    candidates.sort(key=lambda line: line[4], reverse=True)
    unique: list[tuple[float, float, float, float, float]] = []
    x_tolerance = max(8, width * 0.015)
    for line in candidates:
        midpoint = (line[0] + line[2]) / 2
        if any(abs(midpoint - (other[0] + other[2]) / 2) < x_tolerance for other in unique):
            continue
        unique.append(line)
        if len(unique) == 18:
            break
    return unique


def _x_on_line(line: tuple[float, float, float, float, float], y: float) -> float:
    x1, y1, x2, y2, _ = line
    if y2 == y1:
        return x1
    return x1 + (y - y1) * (x2 - x1) / (y2 - y1)


def _detect_from_side_lines(gray: Any) -> tuple[float, _ReceiptDetection] | None:
    """Build a trapezoid from side edges when top and bottom are faint."""

    height, width = gray.shape[:2]
    edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 15, 55)
    lines = _vertical_line_candidates(edges)
    best: tuple[float, _ReceiptDetection] | None = None

    for index, first in enumerate(lines):
        for second in lines[index + 1 :]:
            first_x = (first[0] + first[2]) / 2
            second_x = (second[0] + second[2]) / 2
            left, right = (first, second) if first_x < second_x else (second, first)
            overlap_top = max(left[1], right[1])
            overlap_bottom = min(left[3], right[3])
            overlap = overlap_bottom - overlap_top
            left_span = left[3] - left[1]
            right_span = right[3] - right[1]
            if overlap < height * 0.42:
                continue

            # One paper edge can be hidden by glare near the footer.  Let a
            # well-observed opposite side extend it, but only for a line that
            # still covers at least half of the photo.
            if min(left_span, right_span) >= height * 0.48 and max(left_span, right_span) >= height * 0.72:
                top = min(left[1], right[1])
                bottom = max(left[3], right[3])
            else:
                top = overlap_top
                bottom = overlap_bottom

            middle_y = (top + bottom) / 2
            receipt_width = _x_on_line(right, middle_y) - _x_on_line(left, middle_y)
            if not width * 0.20 <= receipt_width <= width * 0.94:
                continue

            # The physical edge often fades before the paper ends; a modest
            # extension avoids losing a receipt footer to an early line ending.
            extension = min(height * 0.055, max(height * 0.02, overlap * 0.05))
            top = max(0.0, top - extension)
            bottom = min(float(height - 1), bottom + extension)
            points = np.asarray(
                [
                    [_x_on_line(left, top), top],
                    [_x_on_line(right, top), top],
                    [_x_on_line(right, bottom), bottom],
                    [_x_on_line(left, bottom), bottom],
                ],
                dtype="float32",
            )
            score = _score_quadrilateral(points, (height, width))
            if score is None:
                continue

            score += 1.2 + overlap / height + min(left[4], right[4]) / height
            left_slope = (left[2] - left[0]) / (left[3] - left[1])
            right_slope = (right[2] - right[0]) / (right[3] - right[1])
            score -= 7.0 * abs(left_slope - right_slope)
            x, y, w, h = cv2.boundingRect(points.astype("int32"))
            detection = _ReceiptDetection(
                bounds=(x, y, w, h),
                quadrilateral=_order_points(points),
            )
            if best is None or score > best[0]:
                best = (score, detection)
    return best


def _scale_detection(detection: _ReceiptDetection, factor: float) -> _ReceiptDetection:
    x, y, w, h = detection.bounds
    points = detection.quadrilateral
    return _ReceiptDetection(
        bounds=(round(x * factor), round(y * factor), round(w * factor), round(h * factor)),
        quadrilateral=(
            tuple((point[0] * factor, point[1] * factor) for point in points)
            if points is not None
            else None
        ),
    )


def _try_detect_receipt(image: Image.Image) -> _ReceiptDetection | None:
    """Find a receipt with independent contour and side-line strategies."""

    if cv2 is None or np is None:
        return None

    try:
        rgb = np.asarray(image)
        scale = min(1.0, 1600.0 / max(image.width, image.height))
        if scale < 1.0:
            rgb = cv2.resize(rgb, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        contour_candidate = _detect_from_contours(gray)
        side_line_candidate = _detect_from_side_lines(gray)
    except Exception as exc:
        logger.debug("Receipt detection skipped: %s", exc)
        return None

    if contour_candidate is not None:
        _, detection = contour_candidate
    elif side_line_candidate is not None:
        _, detection = side_line_candidate
    else:
        return None
    return _scale_detection(detection, 1.0 / scale) if scale < 1.0 else detection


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


def _leading_background_band(values: Any, threshold: float, max_trim: int) -> int:
    """Measure one continuous dark band at an image edge."""

    trim = 0
    for value in values[:max_trim]:
        if value >= threshold:
            break
        trim += 1

    # Do not react to a tiny lighting fluctuation at the edge.  The detected
    # band itself is safe to remove because it is continuous and external.
    minimum_band = max(3, max_trim // 3)
    return trim if trim >= minimum_band else 0


def _trim_warped_background(image: Image.Image) -> Image.Image:
    """Safely remove dark table strips from the top and vertical edges only."""

    if cv2 is None or np is None or image.width < 80 or image.height < 80:
        return image

    gray = np.asarray(ImageOps.grayscale(image))
    height, width = gray.shape
    top_reference = np.percentile(
        gray[height // 12 : height * 3 // 10, width // 7 : width * 6 // 7],
        65,
    )
    side_reference = np.percentile(
        gray[height // 9 : height * 7 // 8, width // 4 : width * 3 // 4],
        65,
    )
    top_values = np.percentile(gray[:, width // 7 : width * 6 // 7], 65, axis=1)
    side_values = np.percentile(gray[height // 9 : height * 7 // 8, :], 65, axis=0)

    top_threshold = top_reference - max(16, top_reference * 0.18)
    side_threshold = side_reference - max(16, side_reference * 0.18)
    top = _leading_background_band(top_values, top_threshold, max(4, height // 10))
    left = _leading_background_band(side_values, side_threshold, max(4, width * 6 // 100))
    right = _leading_background_band(side_values[::-1], side_threshold, max(4, width * 6 // 100))

    if not any((top, left, right)):
        return image
    return image.crop((left, top, width - right, height))


def _fallback_crop(image: Image.Image) -> Image.Image:
    """Trim a small, safe frame when no paper boundary is trustworthy."""

    if image.width < 80 or image.height < 80:
        return image
    horizontal = max(1, round(image.width * 0.025))
    vertical = max(1, round(image.height * 0.015))
    return image.crop(
        (horizontal, vertical, image.width - horizontal, image.height - vertical)
    )


def _warp_and_crop(image: Image.Image, detection: _ReceiptDetection | None) -> Image.Image:
    """Выравнивает чек по углам или безопасно обрезает по границам."""

    if detection is None:
        return _fallback_crop(image)

    if detection.quadrilateral is not None:
        warped = _warp_perspective(image, detection.quadrilateral)
        if warped is not None:
            return _trim_warped_background(warped)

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
    if cv2 is not None and np is not None:
        pixels = np.asarray(gray)
        denoised = cv2.fastNlMeansDenoising(
            pixels,
            None,
            h=4,
            templateWindowSize=7,
            searchWindowSize=21,
        )
        # Correct slow illumination changes from shadows without losing the
        # small dark glyphs that OCR and Word need to stay legible.
        sigma = max(15, min(80, min(image.width, image.height) // 18))
        background = cv2.GaussianBlur(denoised, (0, 0), sigmaX=sigma, sigmaY=sigma)
        corrected = cv2.divide(denoised, background, scale=225)
        gray = Image.fromarray(
            cv2.createCLAHE(clipLimit=1.8, tileGridSize=(8, 8)).apply(corrected)
        )

    gray = ImageOps.autocontrast(gray)
    gray = ImageEnhance.Contrast(gray).enhance(1.55)
    gray = ImageEnhance.Sharpness(gray).enhance(1.25)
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
