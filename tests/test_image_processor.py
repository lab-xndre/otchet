from __future__ import annotations

from PIL import Image, ImageDraw

from core.image_processor import cv2, np, process_receipt_image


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
    assert result.height > result.width

    processed = Image.open(target).convert("L")
    margin = 12
    corners = [
        processed.getpixel((margin, margin)),
        processed.getpixel((processed.width - margin - 1, margin)),
        processed.getpixel((margin, processed.height - margin - 1)),
        processed.getpixel((processed.width - margin - 1, processed.height - margin - 1)),
    ]
    assert min(corners) > 180
