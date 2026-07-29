"""Extract and audit receipt images embedded in a Word report.

The source DOCX is opened read-only. Extracted images, contact sheets, and a
privacy-conscious JSON manifest are written below ``storage/report_docx_audit``
unless another output directory is selected. OCR text and financial values are
never written to the manifest.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import posixpath
import sys
from dataclasses import dataclass
from datetime import datetime
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Any, Iterable
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from PIL import Image, ImageDraw, ImageFont, ImageOps

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.image_processor import (  # noqa: E402
    _detect_qr_polygons,
    _image_is_qr_dominant,
    cv2,
    np,
)

A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
EMBED_ATTRIBUTE = f"{{{R_NS}}}embed"
BLIP_TAG = f"{{{A_NS}}}blip"


@dataclass(frozen=True)
class EmbeddedImage:
    ordinal: int
    relationship_id: str
    member_name: str
    original_name: str
    content: bytes


@dataclass(frozen=True)
class ExtractedImage:
    ordinal: int
    relationship_id: str
    member_name: str
    source_name: str
    extracted_path: Path


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("docx", type=Path, help="Word report containing receipt images.")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=PROJECT_ROOT / "storage" / "report_docx_audit",
        help="Parent directory for extracted copies and audit artifacts.",
    )
    parser.add_argument(
        "--issue",
        action="append",
        default=[],
        metavar="N=LABEL",
        help="Attach a review issue to a one-based image ordinal; may be repeated.",
    )
    return parser.parse_args()


def parse_issue_args(raw_issues: Iterable[str]) -> dict[int, list[str]]:
    issues: dict[int, list[str]] = {}
    for raw_issue in raw_issues:
        ordinal_text, separator, label = raw_issue.partition("=")
        if not separator or not ordinal_text.strip().isdigit() or not label.strip():
            raise ValueError(f"Invalid issue {raw_issue!r}; expected N=LABEL.")
        ordinal = int(ordinal_text)
        if ordinal < 1:
            raise ValueError("Issue ordinals must be positive.")
        issues.setdefault(ordinal, []).append(label.strip())
    return issues


def _relationship_targets(archive: ZipFile) -> dict[str, str]:
    relationships = ElementTree.fromstring(
        archive.read("word/_rels/document.xml.rels")
    )
    targets: dict[str, str] = {}
    for relationship in relationships.findall(f"{{{PKG_REL_NS}}}Relationship"):
        if relationship.get("TargetMode") == "External":
            continue
        relationship_id = relationship.get("Id")
        target = relationship.get("Target")
        if relationship_id and target:
            targets[relationship_id] = target
    return targets


def _safe_member_name(target: str) -> str:
    member_name = posixpath.normpath(posixpath.join("word", target))
    pure_name = PurePosixPath(member_name)
    if (
        pure_name.is_absolute()
        or ".." in pure_name.parts
        or not member_name.startswith("word/")
    ):
        raise ValueError(f"Unsafe DOCX relationship target: {target!r}")
    return member_name


def iter_document_images(docx_path: Path) -> list[EmbeddedImage]:
    """Return inline images in their exact document occurrence order."""

    try:
        with ZipFile(docx_path) as archive:
            relationships = _relationship_targets(archive)
            document = ElementTree.fromstring(archive.read("word/document.xml"))
            images: list[EmbeddedImage] = []
            for blip in document.iter(BLIP_TAG):
                relationship_id = blip.get(EMBED_ATTRIBUTE)
                if not relationship_id or relationship_id not in relationships:
                    continue
                member_name = _safe_member_name(relationships[relationship_id])
                content = archive.read(member_name)
                images.append(
                    EmbeddedImage(
                        ordinal=len(images) + 1,
                        relationship_id=relationship_id,
                        member_name=member_name,
                        original_name=PurePosixPath(member_name).name,
                        content=content,
                    )
                )
            return images
    except (BadZipFile, KeyError, ElementTree.ParseError) as exc:
        raise ValueError(f"Invalid or unsupported DOCX: {docx_path}") from exc


def extract_images(
    images: Iterable[EmbeddedImage],
    destination: Path,
) -> list[ExtractedImage]:
    destination.mkdir(parents=True, exist_ok=False)
    extracted: list[ExtractedImage] = []
    for image in images:
        suffix = Path(image.original_name).suffix.casefold() or ".bin"
        target = destination / f"{image.ordinal:03d}{suffix}"
        target.write_bytes(image.content)
        extracted.append(
            ExtractedImage(
                ordinal=image.ordinal,
                relationship_id=image.relationship_id,
                member_name=image.member_name,
                source_name=image.original_name,
                extracted_path=target,
            )
        )
    return extracted


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _qr_area_ratio(image: Image.Image) -> float | None:
    if cv2 is None or np is None:
        return None
    rgb = np.asarray(image.convert("RGB"))
    image_area = max(1.0, float(image.width * image.height))
    ratios = [
        abs(float(cv2.contourArea(np.asarray(polygon, dtype="float32"))))
        / image_area
        for polygon in _detect_qr_polygons(rgb)
    ]
    return max(ratios, default=0.0)


def _edge_ink_ratios(image: Image.Image) -> dict[str, float] | None:
    """Measure dark-pixel pressure at each edge as a clipping diagnostic."""

    if np is None:
        return None
    gray = np.asarray(ImageOps.grayscale(image))
    if gray.size == 0:
        return {"left": 0.0, "right": 0.0, "top": 0.0, "bottom": 0.0}
    threshold = min(190.0, float(np.percentile(gray, 42)))
    ink = gray < threshold
    edge_x = max(2, round(image.width * 0.02))
    edge_y = max(2, round(image.height * 0.02))
    return {
        "left": round(float(ink[:, :edge_x].mean()), 4),
        "right": round(float(ink[:, -edge_x:].mean()), 4),
        "top": round(float(ink[:edge_y, :].mean()), 4),
        "bottom": round(float(ink[-edge_y:, :].mean()), 4),
    }


def image_diagnostics(content: bytes) -> dict[str, Any]:
    with Image.open(BytesIO(content)) as source:
        source_format = source.format
        exif_orientation = source.getexif().get(274)
        image = ImageOps.exif_transpose(source).convert("RGB")
    qr_area_ratio = _qr_area_ratio(image)
    return {
        "format": source_format,
        "width": image.width,
        "height": image.height,
        "aspect_ratio": round(image.width / max(1, image.height), 4),
        "exif_orientation": exif_orientation,
        "sha256": _sha256(content),
        "computer_vision_available": cv2 is not None and np is not None,
        "qr_area_ratio": (
            round(qr_area_ratio, 4)
            if qr_area_ratio is not None
            else None
        ),
        "qr_dominant": (
            _image_is_qr_dominant(image)
            if cv2 is not None and np is not None
            else None
        ),
        "edge_ink": _edge_ink_ratios(image),
    }


def _font(size: int) -> ImageFont.ImageFont:
    candidates = (
        Path("C:/Windows/Fonts/arial.ttf"),
        Path("C:/Windows/Fonts/calibri.ttf"),
    )
    for candidate in candidates:
        if candidate.is_file():
            return ImageFont.truetype(str(candidate), size=size)
    return ImageFont.load_default()


def _thumbnail_panel(
    image_path: Path,
    *,
    width: int,
    height: int,
    label: str,
) -> Image.Image:
    panel = Image.new("RGB", (width, height), "white")
    label_height = 44
    with Image.open(image_path) as source:
        image = ImageOps.exif_transpose(source).convert("RGB")
    image.thumbnail((width - 16, height - label_height - 16), Image.Resampling.LANCZOS)
    x = (width - image.width) // 2
    y = label_height + (height - label_height - image.height) // 2
    panel.paste(image, (x, y))
    draw = ImageDraw.Draw(panel)
    draw.rectangle((0, 0, width - 1, height - 1), outline="#AAB2BD", width=2)
    draw.text((10, 10), label, fill="#17202A", font=_font(20))
    return panel


def build_contact_sheet(
    images: list[ExtractedImage],
    destination: Path,
    *,
    issues: dict[int, list[str]] | None = None,
    columns: int = 4,
    panel_size: tuple[int, int] = (420, 360),
) -> Path:
    issues = issues or {}
    selected = [image for image in images if not issues or image.ordinal in issues]
    if not selected:
        raise ValueError("No images selected for the contact sheet.")
    panel_width, panel_height = panel_size
    rows = (len(selected) + columns - 1) // columns
    sheet = Image.new(
        "RGB",
        (columns * panel_width, rows * panel_height),
        "#EAECEE",
    )
    for index, image in enumerate(selected):
        issue_text = ", ".join(issues.get(image.ordinal, []))
        label = f"#{image.ordinal}" + (f" — {issue_text}" if issue_text else "")
        panel = _thumbnail_panel(
            image.extracted_path,
            width=panel_width,
            height=panel_height,
            label=label,
        )
        sheet.paste(
            panel,
            ((index % columns) * panel_width, (index // columns) * panel_height),
        )
    destination.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(destination, format="JPEG", quality=90, optimize=True)
    return destination


def audit_docx(
    docx_path: Path,
    output_parent: Path,
    issues: dict[int, list[str]],
) -> Path:
    images = iter_document_images(docx_path)
    if not images:
        raise RuntimeError(f"No inline images found in {docx_path}.")
    unknown_ordinals = sorted(set(issues) - {image.ordinal for image in images})
    if unknown_ordinals:
        raise ValueError(f"Issue ordinals outside image range: {unknown_ordinals}")

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_stem = "".join(
        character if character.isalnum() or character in "-_" else "_"
        for character in docx_path.stem
    ).strip("_") or "report"
    run_dir = output_parent / f"{safe_stem}_{timestamp}"
    extracted = extract_images(images, run_dir / "images")

    records: list[dict[str, Any]] = []
    for source, extracted_image in zip(images, extracted, strict=True):
        records.append(
            {
                "ordinal": extracted_image.ordinal,
                "relationship_id": extracted_image.relationship_id,
                "member_name": extracted_image.member_name,
                "source_name": extracted_image.source_name,
                "relative_path": str(
                    extracted_image.extracted_path.relative_to(run_dir)
                ),
                "review_issues": issues.get(source.ordinal, []),
                "diagnostics": image_diagnostics(source.content),
            }
        )

    all_sheet = build_contact_sheet(
        extracted,
        run_dir / "contact_sheet_all.jpg",
    )
    flagged_sheet: Path | None = None
    if issues:
        flagged_sheet = build_contact_sheet(
            extracted,
            run_dir / "contact_sheet_flagged.jpg",
            issues=issues,
            columns=2,
            panel_size=(680, 540),
        )

    manifest = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "source_docx_name": docx_path.name,
        "source_docx_sha256": _sha256(docx_path.read_bytes()),
        "source_docx_modified": False,
        "computer_vision_available": cv2 is not None and np is not None,
        "image_count": len(records),
        "flagged_ordinals": sorted(issues),
        "qr_dominant_ordinals": [
            record["ordinal"]
            for record in records
            if record["diagnostics"]["qr_dominant"] is True
        ],
        "contact_sheet_all": str(all_sheet.relative_to(run_dir)),
        "contact_sheet_flagged": (
            str(flagged_sheet.relative_to(run_dir)) if flagged_sheet else None
        ),
        "records": records,
    }
    manifest_path = run_dir / "audit.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return manifest_path


def main() -> None:
    args = _parse_args()
    docx_path = args.docx.resolve()
    if not docx_path.is_file():
        raise SystemExit(f"DOCX not found: {docx_path}")
    try:
        issues = parse_issue_args(args.issue)
        manifest_path = audit_docx(
            docx_path,
            args.output_dir.resolve(),
            issues,
        )
    except (RuntimeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    print(
        json.dumps(
            {
                "image_count": manifest["image_count"],
                "flagged_ordinals": manifest["flagged_ordinals"],
                "qr_dominant_ordinals": manifest["qr_dominant_ordinals"],
                "manifest": str(manifest_path),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
