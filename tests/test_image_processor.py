from __future__ import annotations

from PIL import Image, ImageDraw

from core.image_processor import (
    _detect_from_side_lines,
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
