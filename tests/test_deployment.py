"""Проверки OCR-зависимостей Railway."""

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_railpack_installs_tesseract_and_kazakh_language_data() -> None:
    """The Railway runtime image contains the Tesseract binary and required languages."""

    config = json.loads((ROOT / "railpack.json").read_text(encoding="utf-8"))

    assert config["deploy"]["aptPackages"] == [
        "tesseract-ocr",
        "tesseract-ocr-rus",
        "tesseract-ocr-kaz",
    ]


def test_ocr_requirements_use_pytesseract_without_paddle_runtime() -> None:
    """Railway avoids PaddlePaddle's native library while retaining the OCR adapter."""

    requirements = (ROOT / "requirements-ocr.txt").read_text(encoding="utf-8").lower()

    assert "pytesseract" in requirements
    assert "paddle" not in requirements
