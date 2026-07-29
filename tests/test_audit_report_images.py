from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pytest
from docx import Document
from PIL import Image

from scripts.audit_report_images import (
    audit_docx,
    iter_document_images,
    parse_issue_args,
)


def _write_image(path: Path, color: tuple[int, int, int], size: tuple[int, int]) -> None:
    Image.new("RGB", size, color).save(path)


def _build_docx(path: Path, images: list[Path]) -> None:
    document = Document()
    table = document.add_table(rows=1, cols=1)
    for image in images:
        cell = table.add_row().cells[0]
        cell.paragraphs[0].add_run().add_picture(str(image))
    document.save(path)


def test_parse_issue_args_groups_repeated_ordinals() -> None:
    assert parse_issue_args(["4=qr_only", "4=lost_context", "31=upside_down"]) == {
        4: ["qr_only", "lost_context"],
        31: ["upside_down"],
    }


@pytest.mark.parametrize("raw_issue", ["4", "x=qr", "0=qr", "3="])
def test_parse_issue_args_rejects_invalid_values(raw_issue: str) -> None:
    with pytest.raises(ValueError):
        parse_issue_args([raw_issue])


def test_iter_document_images_preserves_occurrence_order(tmp_path: Path) -> None:
    first = tmp_path / "first.png"
    second = tmp_path / "second.png"
    report = tmp_path / "report.docx"
    _write_image(first, (255, 0, 0), (80, 120))
    _write_image(second, (0, 0, 255), (120, 80))
    _build_docx(report, [second, first, second])

    images = iter_document_images(report)

    assert [image.ordinal for image in images] == [1, 2, 3]
    assert [Image.open(BytesIO(image.content)).size for image in images] == [
        (120, 80),
        (80, 120),
        (120, 80),
    ]


def test_audit_docx_writes_derived_artifacts_without_modifying_source(
    tmp_path: Path,
) -> None:
    first = tmp_path / "first.png"
    second = tmp_path / "second.png"
    report = tmp_path / "report.docx"
    _write_image(first, (255, 255, 255), (100, 180))
    _write_image(second, (30, 30, 30), (180, 100))
    _build_docx(report, [first, second])
    original_bytes = report.read_bytes()

    manifest_path = audit_docx(
        report,
        tmp_path / "audit",
        {2: ["upside_down"]},
    )

    assert report.read_bytes() == original_bytes
    assert manifest_path.is_file()
    run_dir = manifest_path.parent
    assert (run_dir / "contact_sheet_all.jpg").is_file()
    assert (run_dir / "contact_sheet_flagged.jpg").is_file()
    assert sorted((run_dir / "images").glob("*")) == [
        run_dir / "images" / "001.png",
        run_dir / "images" / "002.png",
    ]
