from __future__ import annotations

from PIL import Image, ImageDraw

from core.image_processor import (
    _ReceiptDetection,
    _detect_from_side_lines,
    _detect_qr_from_finder_patterns,
    _detect_qr_polygons,
    _expand_quadrilateral,
    _image_is_qr_dominant,
    _qr_dominates_detection,
    _trim_warped_background,
    cv2,
    np,
    process_receipt_image,
)


def test_process_receipt_image_warps_detected_quadrilateral(tmp_path):
    if cv2 is None or np is None:
        return

    source = tmp_path / "skewed_receipt.jpg"
    target = tmp_path / "processed_receipt.jpg"

    image = Image.new("RGB", (420, 520), (24, 24, 24))
    draw = ImageDraw.Draw(image)
    receipt = [(140, 40), (330, 85), (370, 455), (70, 410)]
    draw.polygon(receipt, fill=(245, 245, 245))
    draw.line([(165, 130), (305, 155)], fill=(30, 30, 30), width=5)
    draw.line([(145, 245), (330, 270)], fill=(30, 30, 30), width=5)
    draw.line([(130, 350), (340, 375)], fill=(30, 30, 30), width=5)
    image.save(source)

    result = process_receipt_image(source, target)

    assert result.detected_receipt is True
    assert result.width > result.height
    assert result.rotated_degrees == 90

    processed = Image.open(target).convert("L")
    margin = 12
    corners = [
        processed.getpixel((margin, margin)),
        processed.getpixel((processed.width - margin - 1, margin)),
        processed.getpixel((margin, processed.height - margin - 1)),
        processed.getpixel((processed.width - margin - 1, processed.height - margin - 1)),
    ]
    assert min(corners) > 180


def test_process_receipt_image_detects_low_contrast_receipt(tmp_path):
    if cv2 is None or np is None:
        return

    source = tmp_path / "low_contrast_receipt.jpg"
    target = tmp_path / "low_contrast_processed.jpg"
    image = Image.new("RGB", (600, 800), (92, 92, 92))
    draw = ImageDraw.Draw(image)

    for y in range(0, image.height, 18):
        draw.line([(0, y), (image.width, y + 20)], fill=(78, 78, 78), width=2)

    receipt = [(155, 45), (450, 70), (505, 735), (100, 705)]
    draw.polygon(receipt, fill=(162, 162, 162))
    draw.line([receipt[0], receipt[1]], fill=(128, 128, 128), width=2)
    draw.line([receipt[1], receipt[2]], fill=(128, 128, 128), width=2)
    draw.line([receipt[2], receipt[3]], fill=(128, 128, 128), width=2)
    draw.line([receipt[3], receipt[0]], fill=(128, 128, 128), width=2)
    for y in range(150, 650, 95):
        draw.line([(155, y), (420, y + 18)], fill=(42, 42, 42), width=6)
    image.save(source)

    result = process_receipt_image(source, target)

    assert result.detected_receipt is True
    assert result.width > result.height
    assert result.rotated_degrees == 90
    assert result.height < image.width * 0.9
    assert result.width > image.height * 0.65


def test_side_line_strategy_recovers_receipt_when_horizontal_edges_are_missing():
    if cv2 is None or np is None:
        return

    image = Image.new("L", (500, 720), 100)
    draw = ImageDraw.Draw(image)
    draw.line([(110, 30), (110, 690)], fill=15, width=4)
    draw.line([(390, 30), (390, 690)], fill=15, width=4)

    candidate = _detect_from_side_lines(np.asarray(image))

    assert candidate is not None
    _, detection = candidate
    assert detection.quadrilateral is not None
    assert detection.bounds[2] > 250
    assert detection.bounds[3] > 650


def test_warp_background_trim_removes_top_and_side_strips_but_keeps_footer():
    image = Image.new("L", (200, 400), 220)
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 199, 23), fill=70)
    draw.rectangle((0, 0, 11, 399), fill=70)
    draw.rectangle((188, 0, 199, 399), fill=70)
    draw.rectangle((0, 382, 199, 399), fill=70)

    trimmed = _trim_warped_background(image)

    assert trimmed.width < image.width
    assert trimmed.width >= image.width - 8
    assert trimmed.height < image.height
    assert trimmed.getpixel((trimmed.width // 2, 3)) > 200
    assert trimmed.getpixel((trimmed.width // 2, trimmed.height - 1)) < 100


def test_process_receipt_image_keeps_full_photo_when_no_boundary_is_found(tmp_path):
    source = tmp_path / "flat_photo.jpg"
    target = tmp_path / "flat_photo_processed.jpg"
    Image.new("RGB", (400, 600), (40, 120, 200)).save(source, quality=100)

    result = process_receipt_image(source, target)

    assert result.detected_receipt is False
    assert (result.width, result.height) == (600, 400)
    assert result.rotated_degrees == 90

    processed = Image.open(target).convert("RGB")
    red, green, blue = processed.getpixel((processed.width // 2, processed.height // 2))
    assert blue > green > red


def test_small_inner_rectangle_is_not_treated_as_the_whole_receipt(tmp_path):
    if cv2 is None or np is None:
        return

    source = tmp_path / "small_inner_block.jpg"
    target = tmp_path / "small_inner_block_processed.jpg"
    image = Image.new("RGB", (700, 900), (55, 55, 55))
    draw = ImageDraw.Draw(image)
    draw.rectangle((245, 280, 455, 610), fill=(245, 245, 245))
    for y in range(320, 590, 45):
        draw.line((265, y, 435, y), fill=(25, 25, 25), width=5)
    image.save(source)

    result = process_receipt_image(source, target)

    assert result.detected_receipt is False
    assert result.crop_applied is False
    assert (result.width, result.height) == (900, 700)


def test_process_receipt_image_pre_scanned_only_rotates_and_skips_boundary_gate(tmp_path):
    source = tmp_path / "pre_scanned.png"
    target = tmp_path / "pre_scanned_processed.jpg"
    image = Image.new("RGB", (400, 600), (40, 120, 200))
    image.save(source)

    result = process_receipt_image(source, target, crop_mode="pre_scanned")

    assert result.detected_receipt is True
    assert (result.width, result.height) == (600, 400)
    assert result.rotated_degrees == 90


def test_process_receipt_image_writes_upright_lossless_ocr_intermediate(tmp_path):
    source = tmp_path / "scan.png"
    report_target = tmp_path / "scan_report.jpg"
    ocr_target = tmp_path / "scan_ocr.png"
    image = Image.new("RGB", (120, 200), "white")
    ImageDraw.Draw(image).rectangle((10, 150, 110, 190), fill="black")
    image.save(source)

    result = process_receipt_image(
        source,
        report_target,
        crop_mode="pre_scanned",
        ocr_output_path=ocr_target,
    )

    assert result.ocr_path == ocr_target
    with Image.open(ocr_target) as ocr_image:
        assert ocr_image.size == (120, 200)
    with Image.open(report_target) as report_image:
        assert report_image.size == (200, 120)


def test_report_rotation_is_absolute_and_rebuilt_from_original(tmp_path):
    source = tmp_path / "source.png"
    target = tmp_path / "preview.jpg"
    Image.new("RGB", (120, 200), "white").save(source)

    first = process_receipt_image(
        source,
        target,
        crop_mode="pre_scanned",
        report_rotation_degrees=180,
    )
    second = process_receipt_image(
        source,
        target,
        crop_mode="pre_scanned",
        report_rotation_degrees=90,
    )

    assert (first.width, first.height, first.rotated_degrees) == (120, 200, 180)
    assert (second.width, second.height, second.rotated_degrees) == (200, 120, 90)


def test_qr_footprint_is_never_accepted_as_receipt_crop(tmp_path):
    if cv2 is None or np is None or not hasattr(cv2, "QRCodeEncoder_create"):
        return

    qr = cv2.QRCodeEncoder_create().encode("https://example.test/electronic-receipt/25")
    qr = cv2.resize(qr, (320, 320), interpolation=cv2.INTER_NEAREST)
    canvas = np.full((700, 500, 3), 238, dtype=np.uint8)
    canvas[190:510, 90:410] = np.repeat(qr[:, :, None], 3, axis=2)
    image = Image.fromarray(canvas)
    source = tmp_path / "electronic_qr.png"
    target = tmp_path / "electronic_qr_processed.jpg"
    image.save(source)

    qr_polygons = _detect_qr_polygons(np.asarray(image))
    assert qr_polygons
    qr_points = qr_polygons[0]
    x, y, width, height = cv2.boundingRect(qr_points.astype("int32"))
    candidate = _ReceiptDetection(
        bounds=(x, y, width, height),
        quadrilateral=tuple((float(px), float(py)) for px, py in qr_points),
    )
    assert _qr_dominates_detection(candidate, qr_polygons)

    result = process_receipt_image(source, target)

    assert result.detected_receipt is False
    assert result.crop_applied is False
    assert (result.width, result.height) == (700, 500)


def test_dense_qr_with_damaged_payload_is_found_from_finder_patterns():
    if cv2 is None or np is None or not hasattr(cv2, "QRCodeEncoder_create"):
        return

    qr = cv2.QRCodeEncoder_create().encode(
        "https://example.test/electronic-receipt/" + "dense-data-" * 40
    )
    qr = cv2.resize(qr, (360, 360), interpolation=cv2.INTER_NEAREST)
    rgb = np.repeat(qr[:, :, None], 3, axis=2)
    # Simulate an electronic-payment logo and enough payload damage to make
    # decoding unreliable while preserving the three structural finders.
    rgb[135:225, 135:225] = (245, 245, 245)
    rgb[158:202, 158:202] = (185, 45, 45)
    image = Image.fromarray(rgb)

    finder_polygons = _detect_qr_from_finder_patterns(np.asarray(image))

    assert finder_polygons
    assert _image_is_qr_dominant(image) is True


def test_receipt_text_grid_is_not_mistaken_for_dominant_qr():
    if cv2 is None or np is None:
        return

    image = Image.new("RGB", (760, 520), "white")
    draw = ImageDraw.Draw(image)
    for row in range(14):
        y = 35 + row * 31
        draw.rectangle((45, y, 230 + row % 3 * 25, y + 8), fill="black")
        draw.rectangle((470, y, 690, y + 8), fill="black")
    draw.rectangle((30, 20, 730, 500), outline=(150, 150, 150), width=3)

    assert _detect_qr_from_finder_patterns(np.asarray(image)) == []
    assert _image_is_qr_dominant(image) is False


def test_crop_quadrilateral_expands_outward_to_preserve_weak_edges():
    points = ((100.0, 80.0), (300.0, 80.0), (300.0, 420.0), (100.0, 420.0))

    expanded = _expand_quadrilateral(points, (400, 500))

    assert expanded[0][0] < points[0][0]
    assert expanded[0][1] < points[0][1]
    assert expanded[2][0] > points[2][0]
    assert expanded[2][1] > points[2][1]


def test_process_receipt_image_preserves_color_without_visual_filters(tmp_path):
    if cv2 is None or np is None:
        return

    source = tmp_path / "colored_receipt.jpg"
    target = tmp_path / "colored_receipt_processed.jpg"
    image = Image.new("RGB", (500, 700), (25, 25, 25))
    draw = ImageDraw.Draw(image)
    receipt = [(120, 40), (410, 55), (430, 650), (90, 635)]
    draw.polygon(receipt, fill=(245, 235, 205))
    draw.rectangle((180, 180, 330, 270), fill=(190, 75, 45))
    image.save(source, quality=100)

    result = process_receipt_image(source, target)

    assert result.detected_receipt is True
    processed = Image.open(target).convert("RGB")
    assert any(
        red > green * 1.5 and red > blue * 1.5
        for red, green, blue in processed.getdata()
    )
