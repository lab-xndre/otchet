"""Предобработка изображений чеков перед OCR."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

logger = logging.getLogger(__name__)
MIN_AUTOCROP_CONFIDENCE = 0.68
MIN_RECEIPT_AREA_RATIO = 0.16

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
    ocr_path: Path | None
    width: int
    height: int
    rotated_degrees: int = 0
    detected_receipt: bool = False
    crop_applied: bool = False
    crop_confidence: float = 0.0
    crop_strategy: str | None = None


@dataclass(frozen=True)
class _ReceiptDetection:
    bounds: tuple[int, int, int, int]
    quadrilateral: tuple[tuple[float, float], ...] | None = None
    confidence: float = 0.0
    strategy: str = "unknown"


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


def _detection_polygon(detection: _ReceiptDetection) -> Any:
    """Return a convex four-point polygon for overlap and safety checks."""

    if detection.quadrilateral is not None:
        return np.asarray(detection.quadrilateral, dtype="float32").reshape(4, 2)
    x, y, width, height = detection.bounds
    return np.asarray(
        [
            [x, y],
            [x + width, y],
            [x + width, y + height],
            [x, y + height],
        ],
        dtype="float32",
    )


def _square_bounds(contour: Any) -> tuple[float, float, float] | None:
    """Return center and side length for a plausible QR finder square."""

    x, y, width, height = cv2.boundingRect(contour)
    if min(width, height) < 5:
        return None
    aspect_ratio = width / max(1.0, float(height))
    if not 0.68 <= aspect_ratio <= 1.47:
        return None
    contour_area = abs(float(cv2.contourArea(contour)))
    if contour_area / max(1.0, float(width * height)) < 0.42:
        return None
    return (
        x + width / 2.0,
        y + height / 2.0,
        (width + height) / 2.0,
    )


def _centered_square_child(
    contours: list[Any],
    hierarchy: Any,
    parent_index: int,
    parent_bounds: tuple[float, float, float],
) -> int | None:
    """Find the largest centered square directly nested in a contour."""

    parent_x, parent_y, parent_side = parent_bounds
    child_index = int(hierarchy[parent_index][2])
    best: tuple[float, int] | None = None
    while child_index >= 0:
        child_bounds = _square_bounds(contours[child_index])
        if child_bounds is not None:
            child_x, child_y, child_side = child_bounds
            center_offset = float(
                np.hypot(child_x - parent_x, child_y - parent_y)
            )
            relative_side = child_side / max(1.0, parent_side)
            if (
                center_offset <= parent_side * 0.16
                and 0.18 <= relative_side <= 0.88
                and (best is None or child_side > best[0])
            ):
                best = (child_side, child_index)
        child_index = int(hierarchy[child_index][0])
    return best[1] if best is not None else None


def _finder_pattern_candidates(binary: Any) -> list[tuple[float, float, float, int]]:
    """Detect nested black/white/black square structures of QR finders."""

    contours, raw_hierarchy = cv2.findContours(
        binary,
        cv2.RETR_TREE,
        cv2.CHAIN_APPROX_SIMPLE,
    )
    if raw_hierarchy is None:
        return []
    hierarchy = raw_hierarchy[0]
    image_height, image_width = binary.shape[:2]
    shortest_side = min(image_width, image_height)
    candidates: list[tuple[float, float, float, int]] = []

    for index, contour in enumerate(contours):
        bounds = _square_bounds(contour)
        if bounds is None:
            continue
        center_x, center_y, side = bounds
        if not shortest_side * 0.012 <= side <= shortest_side * 0.48:
            continue

        depth = 1
        current_index = index
        current_bounds = bounds
        while depth < 6:
            child_index = _centered_square_child(
                contours,
                hierarchy,
                current_index,
                current_bounds,
            )
            if child_index is None:
                break
            child_bounds = _square_bounds(contours[child_index])
            if child_bounds is None:
                break
            current_index = child_index
            current_bounds = child_bounds
            depth += 1
        if depth >= 3:
            candidates.append((center_x, center_y, side, depth))

    # Threshold variants can produce the same finder several times. Keep the
    # strongest/largest representative around each center.
    candidates.sort(key=lambda item: (item[3], item[2]), reverse=True)
    unique: list[tuple[float, float, float, int]] = []
    for candidate in candidates:
        center_x, center_y, side, _depth = candidate
        if any(
            np.hypot(center_x - other[0], center_y - other[1])
            <= max(side, other[2]) * 0.36
            for other in unique
        ):
            continue
        unique.append(candidate)
    return unique


def _qr_polygon_from_finders(
    finders: tuple[
        tuple[float, float, float, int],
        tuple[float, float, float, int],
        tuple[float, float, float, int],
    ],
    image_shape: tuple[int, int],
) -> tuple[float, Any] | None:
    """Estimate a QR footprint from three finder-pattern centers."""

    points = [np.asarray(finder[:2], dtype="float32") for finder in finders]
    pair_distances = {
        (0, 1): float(np.linalg.norm(points[0] - points[1])),
        (0, 2): float(np.linalg.norm(points[0] - points[2])),
        (1, 2): float(np.linalg.norm(points[1] - points[2])),
    }
    diagonal_pair = max(pair_distances, key=pair_distances.get)
    right_index = next(index for index in range(3) if index not in diagonal_pair)
    leg_indexes = list(diagonal_pair)
    origin = points[right_index]
    first_vector = points[leg_indexes[0]] - origin
    second_vector = points[leg_indexes[1]] - origin
    first_length = float(np.linalg.norm(first_vector))
    second_length = float(np.linalg.norm(second_vector))
    if min(first_length, second_length) < 8:
        return None

    length_balance = min(first_length, second_length) / max(
        first_length,
        second_length,
    )
    cosine = abs(
        float(np.dot(first_vector, second_vector))
        / max(1.0, first_length * second_length)
    )
    diagonal = pair_distances[diagonal_pair]
    expected_diagonal = float(np.hypot(first_length, second_length))
    diagonal_fit = min(diagonal, expected_diagonal) / max(
        diagonal,
        expected_diagonal,
        1.0,
    )
    finder_sides = [finder[2] for finder in finders]
    size_balance = min(finder_sides) / max(finder_sides)
    if (
        length_balance < 0.62
        or cosine > 0.34
        or diagonal_fit < 0.78
        or size_balance < 0.48
    ):
        return None

    first_unit = first_vector / first_length
    second_unit = second_vector / second_length
    half_finder = float(np.median(finder_sides)) / 2.0
    first_center = points[leg_indexes[0]]
    second_center = points[leg_indexes[1]]
    polygon = np.asarray(
        [
            origin - half_finder * first_unit - half_finder * second_unit,
            first_center + half_finder * first_unit - half_finder * second_unit,
            first_center
            + second_center
            - origin
            + half_finder * first_unit
            + half_finder * second_unit,
            second_center - half_finder * first_unit + half_finder * second_unit,
        ],
        dtype="float32",
    )
    image_height, image_width = image_shape
    polygon[:, 0] = np.clip(polygon[:, 0], 0, max(0, image_width - 1))
    polygon[:, 1] = np.clip(polygon[:, 1], 0, max(0, image_height - 1))
    polygon = cv2.convexHull(polygon).reshape(-1, 2)
    if abs(float(cv2.contourArea(polygon))) < image_width * image_height * 0.004:
        return None
    score = (
        length_balance
        + diagonal_fit
        + size_balance
        + (1.0 - cosine)
        + sum(finder[3] for finder in finders) * 0.03
    )
    return score, polygon


def _detect_qr_from_finder_patterns(rgb: Any) -> list[Any]:
    """Fallback QR localization that does not require successful decoding."""

    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    blur = cv2.GaussianBlur(gray, (3, 3), 0)
    _, otsu = cv2.threshold(
        blur,
        0,
        255,
        cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU,
    )
    shortest_side = min(gray.shape[:2])
    block_size = max(21, (shortest_side // 10) | 1)
    block_size = min(block_size, 91)
    adaptive = cv2.adaptiveThreshold(
        blur,
        255,
        cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY_INV,
        block_size,
        5,
    )

    finders: list[tuple[float, float, float, int]] = []
    for binary in (otsu, adaptive):
        finders.extend(_finder_pattern_candidates(binary))
    finders.sort(key=lambda item: (item[3], item[2]), reverse=True)
    unique: list[tuple[float, float, float, int]] = []
    for finder in finders:
        if any(
            np.hypot(finder[0] - other[0], finder[1] - other[1])
            <= max(finder[2], other[2]) * 0.38
            for other in unique
        ):
            continue
        unique.append(finder)
        if len(unique) == 18:
            break

    candidates = [
        candidate
        for finder_group in combinations(unique, 3)
        if (
            candidate := _qr_polygon_from_finders(
                finder_group,
                gray.shape[:2],
            )
        )
        is not None
    ]
    if not candidates:
        return []
    return [max(candidates, key=lambda item: item[0])[1]]


def _detect_qr_polygons(rgb: Any) -> list[Any]:
    """Detect QR footprints without requiring successful QR decoding."""

    if cv2 is None or np is None:
        return []
    try:
        # Finder-pattern geometry is the primary signal. OpenCV's bare
        # ``detect`` methods can mistake repeated receipt text and table rules
        # for a huge QR, so their polygons are accepted only after decoding.
        polygons = _detect_qr_from_finder_patterns(rgb)
        if polygons:
            return [
                cv2.convexHull(polygon).reshape(-1, 2)
                for polygon in polygons
            ]

        bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        detector = cv2.QRCodeDetector()
        try:
            decoded, decoded_info, points, _ = detector.detectAndDecodeMulti(bgr)
        except Exception:
            decoded, decoded_info, points = False, (), None
        if decoded and points is not None:
            for payload, polygon in zip(
                decoded_info,
                np.asarray(points, dtype="float32").reshape(-1, 4, 2),
                strict=False,
            ):
                if str(payload).strip():
                    polygons.append(polygon)
        if not polygons:
            payload, points, _ = detector.detectAndDecode(bgr)
            if str(payload).strip() and points is not None:
                polygons.append(
                    np.asarray(points, dtype="float32").reshape(4, 2)
                )
        return [cv2.convexHull(polygon).reshape(-1, 2) for polygon in polygons]
    except Exception as exc:
        logger.debug("QR safety detection skipped: %s", exc)
        return []


def _qr_dominates_detection(
    detection: _ReceiptDetection,
    qr_polygons: list[Any],
) -> bool:
    """Reject a crop when most of the proposed receipt is actually one QR."""

    if cv2 is None or np is None or not qr_polygons:
        return False
    candidate = cv2.convexHull(_detection_polygon(detection)).reshape(-1, 2)
    candidate_area = abs(float(cv2.contourArea(candidate)))
    if candidate_area <= 1:
        return True

    for qr_polygon in qr_polygons:
        qr = cv2.convexHull(np.asarray(qr_polygon, dtype="float32")).reshape(-1, 2)
        qr_area = abs(float(cv2.contourArea(qr)))
        if qr_area <= 1:
            continue
        try:
            intersection, _ = cv2.intersectConvexConvex(candidate, qr)
        except Exception:
            continue
        candidate_coverage = float(intersection) / candidate_area
        qr_coverage = float(intersection) / qr_area
        # A real paper receipt may contain a QR, but the QR must not be the
        # majority of the proposed paper area. The second condition catches a
        # slightly oversized square around the QR quiet zone.
        if candidate_coverage >= 0.45:
            return True
        if candidate_area <= qr_area * 1.8 and qr_coverage >= 0.72:
            return True
    return False


def _geometric_confidence(
    detection: _ReceiptDetection,
    image_shape: tuple[int, int],
    strategy: str,
) -> float:
    """Normalize geometric evidence to a stable 0..1 acceptance diagnostic."""

    height, width = image_shape
    polygon = _detection_polygon(detection)
    area = abs(float(cv2.contourArea(polygon)))
    x, y, bounds_width, bounds_height = cv2.boundingRect(polygon.astype("int32"))
    bounds_area = max(1.0, float(bounds_width * bounds_height))
    coverage = min(1.0, area / max(1.0, width * height * 0.35))
    rectangularity = min(1.0, area / bounds_area)

    ordered = np.asarray(_order_points(polygon), dtype="float32")
    top = float(np.linalg.norm(ordered[1] - ordered[0]))
    bottom = float(np.linalg.norm(ordered[2] - ordered[3]))
    left = float(np.linalg.norm(ordered[3] - ordered[0]))
    right = float(np.linalg.norm(ordered[2] - ordered[1]))
    width_balance = min(top, bottom) / max(top, bottom, 1.0)
    height_balance = min(left, right) / max(left, right, 1.0)
    opposite_balance = (width_balance + height_balance) / 2
    strategy_bonus = 0.06 if strategy == "contour" else 0.0
    confidence = (
        0.12
        + 0.34 * coverage
        + 0.28 * rectangularity
        + 0.20 * opposite_balance
        + strategy_bonus
    )
    return max(0.0, min(1.0, confidence))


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
    # A very small inner rectangle is more likely to be a QR, logo, table, or
    # text block than the whole paper. It is safer to keep the full photo and
    # ask the user than to irreversibly discard most of the receipt.
    if not MIN_RECEIPT_AREA_RATIO <= area <= 0.90:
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
        confidence=detection.confidence,
        strategy=detection.strategy,
    )


def _try_detect_receipt(image: Image.Image) -> _ReceiptDetection | None:
    """Find a receipt, rejecting candidates dominated by a QR footprint."""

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
        qr_polygons = _detect_qr_polygons(rgb)
    except Exception as exc:
        logger.debug("Receipt detection skipped: %s", exc)
        return None

    viable: list[_ReceiptDetection] = []
    for strategy, candidate in (
        ("contour", contour_candidate),
        ("side_lines", side_line_candidate),
    ):
        if candidate is None:
            continue
        _, raw_detection = candidate
        if _qr_dominates_detection(raw_detection, qr_polygons):
            logger.info("Rejected %s crop candidate because a QR dominates it", strategy)
            continue
        confidence = _geometric_confidence(
            raw_detection,
            (gray.shape[0], gray.shape[1]),
            strategy,
        )
        if confidence < MIN_AUTOCROP_CONFIDENCE:
            logger.info(
                "Rejected %s crop candidate with confidence %.3f",
                strategy,
                confidence,
            )
            continue
        viable.append(
            _ReceiptDetection(
                bounds=raw_detection.bounds,
                quadrilateral=raw_detection.quadrilateral,
                confidence=confidence,
                strategy=strategy,
            )
        )

    if not viable:
        return None
    detection = max(
        viable,
        key=lambda candidate: (
            candidate.confidence,
            1 if candidate.strategy == "contour" else 0,
        ),
    )
    return _scale_detection(detection, 1.0 / scale) if scale < 1.0 else detection


def _expand_quadrilateral(
    points: tuple[tuple[float, float], ...],
    image_size: tuple[int, int],
    factor: float = 1.035,
) -> tuple[tuple[float, float], ...]:
    """Add a small safety margin so weak paper edges do not cut off content."""

    width, height = image_size
    polygon = np.asarray(points, dtype="float32").reshape(4, 2)
    center = polygon.mean(axis=0)
    expanded = center + (polygon - center) * factor
    expanded[:, 0] = np.clip(expanded[:, 0], 0, max(0, width - 1))
    expanded[:, 1] = np.clip(expanded[:, 1], 0, max(0, height - 1))
    return _order_points(expanded)


def _warp_perspective(image: Image.Image, points: tuple[tuple[float, float], ...]) -> Image.Image | None:
    """Выравнивает чек по четырём найденным углам."""

    if cv2 is None or np is None:
        return None

    points = _expand_quadrilateral(points, image.size)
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
    # Side trimming is deliberately capped at 2%. A wider automatic trim can
    # remove a weakly printed column or the paper edge itself.
    left = _leading_background_band(side_values, side_threshold, max(4, width * 2 // 100))
    right = _leading_background_band(side_values[::-1], side_threshold, max(4, width * 2 // 100))

    if not any((top, left, right)):
        return image
    return image.crop((left, top, width - right, height))


def _fallback_crop(image: Image.Image) -> Image.Image:
    """Keep the full photo when no paper boundary is trustworthy."""

    return image


def _warp_and_crop(image: Image.Image, detection: _ReceiptDetection | None) -> Image.Image:
    """Выравнивает чек по углам или безопасно обрезает по границам."""

    if detection is None:
        return _fallback_crop(image)

    if detection.quadrilateral is not None:
        warped = _warp_perspective(image, detection.quadrilateral)
        if warped is not None:
            return _trim_warped_background(warped)

    x, y, w, h = detection.bounds
    padding_x = max(2, round(w * 0.02))
    padding_y = max(2, round(h * 0.02))
    left = max(0, x - padding_x)
    top = max(0, y - padding_y)
    right = min(image.width, x + w + padding_x)
    bottom = min(image.height, y + h + padding_y)
    return image.crop((left, top, right, bottom))


def _image_is_qr_dominant(image: Image.Image) -> bool:
    """Final guard against producing a report image that is mostly one QR."""

    if cv2 is None or np is None or image.width < 32 or image.height < 32:
        return False
    rgb = np.asarray(image.convert("RGB"))
    image_area = float(image.width * image.height)
    for polygon in _detect_qr_polygons(rgb):
        qr_area = abs(float(cv2.contourArea(np.asarray(polygon, dtype="float32"))))
        if qr_area / image_area >= 0.42:
            return True
    return False


def _rotate_clockwise_for_report(image: Image.Image) -> tuple[Image.Image, int]:
    """Поворачивает чек на 90 градусов вправо для вставки в отчет."""

    return image.rotate(-90, expand=True), 90


def _rotate_for_report(
    image: Image.Image,
    clockwise_degrees: int,
) -> tuple[Image.Image, int]:
    """Apply one absolute report rotation from the immutable source."""

    normalized = clockwise_degrees % 360
    if normalized not in {0, 90, 180, 270}:
        raise ValueError("Report rotation must be 0, 90, 180, or 270 degrees")
    if normalized == 0:
        return image, 0
    return image.rotate(-normalized, expand=True), normalized


def process_receipt_image(
    input_path: Path,
    output_path: Path | None = None,
    *,
    crop_mode: str = "auto_crop",
    ocr_output_path: Path | None = None,
    report_rotation_degrees: int = 90,
) -> ProcessedImage:
    """Prepare a receipt exactly once for the report.

    ``auto_crop`` is intended for an ordinary phone photo. ``pre_scanned``
    deliberately skips all boundary detection and cropping: scanned/electronic
    receipts are only rotated clockwise for the report.
    """

    if crop_mode not in {"auto_crop", "pre_scanned"}:
        raise ValueError(f"Unknown receipt image crop mode: {crop_mode}")

    source = Path(input_path)
    target = Path(output_path) if output_path else source.with_name(f"{source.stem}_processed.jpg")
    target.parent.mkdir(parents=True, exist_ok=True)

    original_image = _load_pil_image(source)
    receipt_detection = _try_detect_receipt(original_image) if crop_mode == "auto_crop" else None
    crop_applied = False
    if receipt_detection is not None:
        candidate_image = _warp_and_crop(original_image, receipt_detection)
        if _image_is_qr_dominant(candidate_image):
            logger.info("Rejected final crop because the result is dominated by a QR: %s", source)
            receipt_detection = None
            image = original_image
        else:
            image = candidate_image
            crop_applied = True
    else:
        image = original_image
    ocr_target = Path(ocr_output_path) if ocr_output_path is not None else None
    if ocr_target is not None:
        ocr_target.parent.mkdir(parents=True, exist_ok=True)
        # OCR receives the upright, lossless intermediate. It no longer needs
        # to reverse the report rotation or read a second-generation JPEG.
        image.save(ocr_target, format="PNG", compress_level=2)
    image, rotated_degrees = _rotate_for_report(image, report_rotation_degrees)

    image.save(target, format="JPEG", quality=92, optimize=True)
    logger.info("Изображение чека обработано: %s -> %s", source, target)
    return ProcessedImage(
        original_path=source,
        processed_path=target,
        ocr_path=ocr_target,
        width=image.width,
        height=image.height,
        rotated_degrees=rotated_degrees,
        # A pre-scanned image is intentionally trusted as-is; asking the user
        # to prove a paper boundary would defeat the selected no-crop mode.
        detected_receipt=(crop_mode == "pre_scanned" or receipt_detection is not None),
        crop_applied=crop_applied,
        crop_confidence=receipt_detection.confidence if receipt_detection is not None else 0.0,
        crop_strategy=receipt_detection.strategy if receipt_detection is not None else None,
    )
