"""Classical grid/notch detection; no board OCR or move transcription.

Run: python -m src.detection INPUT.pdf --pages 1 --debug debug/detection
Coordinates in results refer to the original RGB page. Normalization includes
the complete protrusion and a virtual top-left corner above the main table.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
import hashlib
import json
from pathlib import Path

import cv2
import numpy as np

if __package__ in (None, ""):
    # Support the same direct-script invocation as pdf_io.py (including VS Code).
    from pdf_io import render_pdf
else:
    from .pdf_io import render_pdf


@dataclass(frozen=True)
class DetectionConfig:
    form_format: str = 'notch'
    output_width: int = 1000
    output_height: int = 1400
    padding_pct: float = 5.0
    min_area_fraction: float = 0.015
    min_area_pixels: int = 2500
    line_length_fraction: float = 1 / 45
    approximation_fractions: tuple[float, ...] = (0.002, 0.004, 0.006, 0.01)
    # Directional openings retain printed lines in mildly skewed scans.
    line_angles: tuple[int, ...] = (-6, -3, 0, 3, 6)

    def __post_init__(self):
        if self.form_format not in {'notch', 'ascc'}:
            raise ValueError('Unknown scoresheet format.')
        if not np.isfinite(self.padding_pct) or not 0 <= self.padding_pct <= 100:
            raise ValueError("Padding percentage must be finite and between 0 and 100.")
        if self.output_width < 2 or self.output_height < 2:
            raise ValueError("Output dimensions must be at least 2 pixels.")
        if not 0 < self.min_area_fraction < 1 or self.min_area_pixels <= 0:
            raise ValueError("Area thresholds must be positive; fraction must be below 1.")
        if not 0 < self.line_length_fraction < 1:
            raise ValueError("Line length fraction must be between 0 and 1.")
        if not self.approximation_fractions or any(not 0 < x < 0.1 for x in self.approximation_fractions):
            raise ValueError("Polygon approximation fractions must be between 0 and 0.1.")
        if not self.line_angles:
            raise ValueError("At least one line angle is required.")


@dataclass
class DetectedSheet:
    sheet_index: int
    contour: np.ndarray
    polygon: np.ndarray
    # Canonical TL, TR, BR, BL, expressed in source-page coordinates.
    source_corners: np.ndarray
    transform: np.ndarray
    normalized: np.ndarray
    rotation_clockwise: int
    geometry_score: float  # Shape-fit score, NOT an OCR probability.
    crop: np.ndarray  # Source-resolution crop, with only a lossless quarter-turn.
    crop_bbox: tuple[int, int, int, int]  # Source x0, y0, x1, y1; exclusive end.
    padding_pct: float


@dataclass
class DetectionResult:
    sheets: list[DetectedSheet]
    line_mask: np.ndarray
    rejected: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def isolate_grid_lines(image: np.ndarray, config: DetectionConfig) -> np.ndarray:
    """Adaptive threshold followed by horizontal/vertical line openings."""
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    ink = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                cv2.THRESH_BINARY_INV, 35, 15)
    length = max(15, round(min(gray.shape) * config.line_length_fraction))
    length += 1 - length % 2
    lines = np.zeros_like(gray)
    for angle in config.line_angles:
        rise = round(np.tan(np.deg2rad(angle)) * (length - 1))
        kernel = np.zeros((abs(rise) + 1, length), dtype=np.uint8)
        cv2.line(kernel, (0, max(0, -rise)), (length - 1, max(0, rise)), 1, 1)
        for oriented in (kernel, kernel.T):
            lines |= cv2.morphologyEx(ink, cv2.MORPH_OPEN, oriented)
    # Reconnect tiny scan gaps, without joining adjacent sheets across gutters.
    return cv2.morphologyEx(lines, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))


def _intersection(a: np.ndarray, b: np.ndarray, c: np.ndarray, d: np.ndarray):
    crossing = np.cross(np.cross([*a, 1.0], [*b, 1.0]),
                        np.cross([*c, 1.0], [*d, 1.0]))
    if abs(crossing[2]) < 1e-6:
        return None
    return (crossing[:2] / crossing[2]).astype(np.float32)


def _fit_notch(polygon: np.ndarray):
    """Fit a six/eight-corner stepped rectangle, trying each notch orientation.

    Eight vertices describe the real samples' two-step Date/Board protrusion;
    six allow a single rectangular protrusion. Plain rectangles are rejected.
    Fit in projective coordinates to tolerate skew and perspective, while
    prohibiting reflected warps. No board-cell coordinates are assumed here.
    """
    count = len(polygon)
    if count not in (6, 8):
        return None
    best = None
    for sequence in (polygon, polygon[::-1]):
        for start in range(count):
            p = np.roll(sequence, -start, axis=0).astype(np.float32)
            # Sequence: bump TR, bump TL, stair steps, body TL, BL, BR.
            virtual_tl = _intersection(p[0], p[1], p[-3], p[-2])
            if virtual_tl is None:
                continue
            quad = np.array([virtual_tl, p[0], p[-1], p[-2]], np.float32)
            if not cv2.isContourConvex(quad) or cv2.contourArea(quad, oriented=True) <= 0:
                continue
            width = (np.linalg.norm(quad[1] - quad[0]) + np.linalg.norm(quad[2] - quad[3])) / 2
            height = (np.linalg.norm(quad[3] - quad[0]) + np.linalg.norm(quad[2] - quad[1])) / 2
            if height < 1 or not 0.4 < width / height < 1.05:
                continue
            transform = cv2.getPerspectiveTransform(quad, np.array([[0, 0], [1, 0], [1, 1], [0, 1]], np.float32))
            unit = cv2.perspectiveTransform(p[None], transform)[0]
            if not np.isfinite(unit).all() or unit.min() < -0.035 or unit.max() > 1.035:
                continue
            # Horizontal/vertical staircase; positive steps towards body TL.
            errors = [abs(unit[1, 1]), abs(unit[-3, 0])]
            valid = True
            for i in range(1, count - 4):
                delta = unit[i + 1] - unit[i]
                if i % 2:
                    errors.append(abs(delta[0]))
                    valid &= 0.015 < delta[1] < 0.30
                else:
                    errors.append(abs(delta[1]))
                    valid &= -0.45 < delta[0] < -0.025
            bump_width = 1 - unit[1, 0]
            bump_height = unit[-3, 1]
            valid &= 0.055 < bump_width < 0.40 and 0.04 < bump_height < 0.32
            valid &= 0.40 < unit[-4, 0] < 0.95
            errors.append(abs(unit[-4, 1] - unit[-3, 1]))
            if not valid or max(errors) > 0.035:
                continue
            fill = abs(cv2.contourArea(unit))
            if not 0.65 < fill < 0.985:
                continue
            score = max(0.0, 1.0 - float(np.mean(errors)) / 0.035)
            if best is None or score > best[0]:
                best = (score, quad)
    return best


def _natural_crop(image: np.ndarray, corners: np.ndarray, rotation_clockwise: int,
                  padding_pct: float) -> tuple[np.ndarray, tuple[int, int, int, int]]:
    """Pad the source table bounds, clip to the page, then rotate losslessly.

    Each horizontal margin is padding_pct of the table's bounding width; each
    vertical margin is that percentage of its height. Rotation swaps these
    dimensions naturally. No perspective warp, scaling, or resampling occurs.
    """
    lower = np.floor(corners.min(axis=0)).astype(int)
    upper = np.ceil(corners.max(axis=0)).astype(int) + 1
    margin = np.ceil((upper - lower) * (padding_pct / 100)).astype(int)
    lower = np.maximum(lower - margin, [0, 0])
    upper = np.minimum(upper + margin, [image.shape[1], image.shape[0]])
    x0, y0 = map(int, lower)
    x1, y1 = map(int, upper)
    crop = image[y0:y1, x0:x1]
    crop = np.rot90(crop, k=-(rotation_clockwise // 90)).copy()
    return crop, (x0, y0, x1, y1)


def detect_scoresheets(image: np.ndarray, config: DetectionConfig | None = None) -> DetectionResult:
    """Detect zero or more sheets in a uint8 RGB page; never guess rectangles."""
    config = config or DetectionConfig()
    if config.form_format == 'ascc':
        from .ascc_detection import detect_ascc
        return detect_ascc(image, config)
    if not isinstance(image, np.ndarray) or image.dtype != np.uint8 or image.ndim != 3 or image.shape[2] != 3:
        raise ValueError("Expected a uint8 RGB image of shape (height, width, 3).")
    if min(image.shape[:2]) < 35:
        raise ValueError("Page image must be at least 35 pixels in each dimension.")
    mask = isolate_grid_lines(image, config)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    # A pen stroke can touch a border and survive a directional opening.
    # Opening the filled silhouettes removes thin attached spurs without
    # erasing the table's thin printed borders or its much wider notch.
    silhouette = np.zeros_like(mask)
    cv2.drawContours(silhouette, contours, -1, 255, cv2.FILLED)
    cleanup_size = max(5, round(min(mask.shape) / 250)) | 1
    silhouette = cv2.morphologyEx(silhouette, cv2.MORPH_OPEN,
                                  cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (cleanup_size, cleanup_size)))
    contours, _ = cv2.findContours(silhouette, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    area_floor = max(config.min_area_pixels, image.shape[0] * image.shape[1] * config.min_area_fraction)
    sheets, rejected = [], []
    target = np.array([[0, 0], [config.output_width - 1, 0],
                       [config.output_width - 1, config.output_height - 1],
                       [0, config.output_height - 1]], np.float32)
    for contour in contours:
        area = cv2.contourArea(contour)
        if area < area_floor:
            continue
        best, vertex_counts = None, []
        for epsilon in config.approximation_fractions:
            polygon = cv2.approxPolyDP(contour, epsilon * cv2.arcLength(contour, True), True).reshape(-1, 2)
            vertex_counts.append(len(polygon))
            fit = _fit_notch(polygon)
            if fit is not None and (best is None or fit[0] > best[0]):
                best = (*fit, polygon)
        if best is None:
            rejected.append({"bbox": list(cv2.boundingRect(contour)), "area": area,
                             "vertex_counts": vertex_counts, "reason": "No reliable notch signature"})
            continue
        score, corners, polygon = best
        transform = cv2.getPerspectiveTransform(corners, target)
        normalized = cv2.warpPerspective(image, transform, (config.output_width, config.output_height),
                                         flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT,
                                         borderValue=(255, 255, 255))
        top_edge = corners[1] - corners[0]
        angle = np.degrees(np.arctan2(top_edge[1], top_edge[0]))
        correction = int(-round(float(angle) / 90) * 90) % 360
        crop, crop_bbox = _natural_crop(image, corners, correction, config.padding_pct)
        sheets.append(DetectedSheet(0, contour, polygon, corners, transform, normalized, correction, score,
                                    crop, crop_bbox, config.padding_pct))
    # Reading order in source-page rows, tolerating small vertical scan offsets.
    if sheets:
        row_tolerance = 0.2 * min(cv2.boundingRect(s.contour)[3] for s in sheets)
        remaining = sorted(sheets, key=lambda s: cv2.boundingRect(s.contour)[1])
        sheets = []
        while remaining:
            row_y = cv2.boundingRect(remaining[0].contour)[1]
            row = [s for s in remaining if cv2.boundingRect(s.contour)[1] <= row_y + row_tolerance]
            sheets.extend(sorted(row, key=lambda s: cv2.boundingRect(s.contour)[0]))
            remaining = [s for s in remaining if cv2.boundingRect(s.contour)[1] > row_y + row_tolerance]
    warnings = []
    if not sheets:
        warnings.append("No scoresheets detected; review the original page and line mask.")
    if rejected:
        warnings.append(f"{len(rejected)} large contour(s) failed the notch check; review the debug overlay.")
    for index, sheet in enumerate(sheets, 1):
        sheet.sheet_index = index
        if (sheet.source_corners[:, 0].min() < 0 or sheet.source_corners[:, 1].min() < 0
                or sheet.source_corners[:, 0].max() >= image.shape[1]
                or sheet.source_corners[:, 1].max() >= image.shape[0]):
            warnings.append(f"Sheet {index}: inferred rectangle extends outside the page.")
    return DetectionResult(sheets, mask, rejected, warnings)


def _save_rgb(path: Path, image: np.ndarray):
    success, encoded = cv2.imencode(".png", cv2.cvtColor(image, cv2.COLOR_RGB2BGR))
    if not success:
        raise OSError(f"Could not encode image: {path}")
    path.write_bytes(encoded.tobytes())


def save_debug(image: np.ndarray, result: DetectionResult, directory: str | Path,
               *, source_pdf: str | Path | None = None, page_number: int | None = None,
               config: DetectionConfig | None = None) -> Path:
    """Save original-page overlay, line mask, natural/normalized crops and metadata.

    Uses a fresh directory to avoid overwriting a previous review run. Board
    crops are deliberately deferred until the user approves cell calibration.
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=False)
    overlay = image.copy()
    thickness = max(2, round(min(image.shape[:2]) / 600))
    for candidate in result.rejected:
        x, y, w, h = candidate["bbox"]
        cv2.rectangle(overlay, (x, y), (x + w, y + h), (255, 150, 0), thickness)
        cv2.putText(overlay, "REVIEW", (x, max(20, y - 8)), cv2.FONT_HERSHEY_SIMPLEX,
                    0.7, (255, 150, 0), thickness)
    records = []
    for sheet in result.sheets:
        cv2.drawContours(overlay, [sheet.contour], -1, (0, 180, 0), thickness)
        cv2.polylines(overlay, [np.rint(sheet.source_corners).astype(np.int32)], True, (0, 110, 255), thickness)
        x0, y0, x1, y1 = sheet.crop_bbox
        cv2.rectangle(overlay, (x0, y0), (x1 - 1, y1 - 1), (180, 0, 180), thickness)
        x, y, _, _ = cv2.boundingRect(sheet.contour)
        cv2.putText(overlay, f"Sheet {sheet.sheet_index}: rotate {sheet.rotation_clockwise} CW",
                    (x, max(25, y - 12)), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 110, 255), thickness)
        filename = f"sheet_{sheet.sheet_index:03d}.png"
        normalized_filename = f"sheet_{sheet.sheet_index:03d}_normalized.png"
        _save_rgb(directory / filename, sheet.crop)
        _save_rgb(directory / normalized_filename, sheet.normalized)
        records.append({"sheet_index": sheet.sheet_index, "crop_file": filename,
                        "normalized_file": normalized_filename,
                        "crop_bbox": list(sheet.crop_bbox), "padding_pct": sheet.padding_pct,
                        "rotation_clockwise": sheet.rotation_clockwise,
                        "geometry_score": sheet.geometry_score, "polygon": sheet.polygon.tolist(),
                        "source_corners": sheet.source_corners.tolist(), "transform": sheet.transform.tolist()})
        if hasattr(sheet, 'board_bbox'):
            records[-1].update(board_bbox=sheet.board_bbox,
                table_corners=sheet.table_corners.tolist(),
                normalized_table=sheet.normalized_table.tolist(),
                grid_start_fraction=sheet.grid_start_fraction)
            _save_rgb(directory / f'sheet_{sheet.sheet_index:03d}_board.png',
                      sheet.normalized[:sheet.board_bbox[3]])
    _save_rgb(directory / "overlay.png", overlay)
    success, encoded = cv2.imencode(".png", result.line_mask)
    if not success:
        raise OSError("Could not encode line mask")
    (directory / "lines.png").write_bytes(encoded.tobytes())
    metadata = {"source_pdf": str(source_pdf) if source_pdf is not None else None,
                "page_number": page_number, "config": asdict(config) if config else None,
                "sheets": records, "rejected": result.rejected, "warnings": result.warnings,
                "board_cell": "Entire area above table" if config and config.form_format == 'ascc' else "Pending user-approved calibration"}
    (directory / "detections.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    return directory


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path, nargs="+", help="One or more PDFs in any folder")
    parser.add_argument("--dpi", type=int, default=150)
    parser.add_argument("--pages", nargs="+", type=int, help="Render/detect only these one-based pages (e.g. --pages 17); default: all")
    parser.add_argument("--padding-pct", type=float, default=5.0,
                        help="Natural crop margin on each side as a percentage of table size (default: 5)")
    parser.add_argument("--debug", type=Path, help="Save overlays, line masks, natural/normalized crops and JSON")
    args = parser.parse_args(argv)
    try:
        config = DetectionConfig(padding_pct=args.padding_pct)
    except ValueError as exc:
        parser.error(str(exc))
    if args.debug is None:
        print("Debug output disabled; add --debug FOLDER to save crops and overlays.")
    failures = 0
    for source in args.pdf:
        try:
            selection = ", ".join(map(str, args.pages)) if args.pages is not None else "all"
            print(f"{source}: requested pages {selection} (one-based)")
            processed = 0
            for page in render_pdf(source, dpi=args.dpi, pages=args.pages):
                processed += 1
                result = detect_scoresheets(page.image, config)
                print(f"{source}, page {page.page_number}: {len(result.sheets)} sheet(s)")
                for warning in result.warnings:
                    print(f"  REVIEW: {warning}")
                if args.debug:
                    identity = hashlib.sha256(str(page.source_pdf).encode()).hexdigest()[:10]
                    folder = args.debug / f"{source.stem}_{identity}" / f"page_{page.page_number:04d}"
                    save_debug(page.image, result, folder, source_pdf=page.source_pdf,
                               page_number=page.page_number, config=config)
                    print(f"  Saved crops and overlays: {folder}")
            print(f"{source}: processed {processed} page(s)")
        except (OSError, ValueError, RuntimeError, cv2.error) as exc:
            failures += 1
            print(f"ERROR: {source}: {exc}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
