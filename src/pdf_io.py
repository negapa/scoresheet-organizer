"""Render arbitrary PDFs without assuming category, round, or folder names.

Images are uint8 RGB arrays, not OpenCV's BGR. Page numbers are one-based.
Rendering honors PDF crop boxes and declared page rotation; detecting the
orientation of scanned scoresheets belongs to the detection stage.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator

import numpy as np
import pymupdf


@dataclass(frozen=True)
class RenderedPage:
    source_pdf: Path
    page_number: int
    dpi: int
    image: np.ndarray


def render_pdf(
    pdf_path: str | Path,
    *,
    dpi: int = 300,
    pages: Iterable[int] | None = None,
    password: str | None = None,
) -> Iterator[RenderedPage]:
    """Yield one rendered page at a time, keeping batch memory use bounded.

    ``pages=None`` renders all pages. Explicit pages preserve caller order
    (including repeats); an empty iterable renders nothing. The document is
    closed on exhaustion or when the generator is closed. Validation happens
    when iteration starts. Invalid selections fail before yielding any page.
    """
    if isinstance(dpi, bool) or not isinstance(dpi, int) or dpi <= 0:
        raise ValueError("DPI must be a positive integer.")
    source = Path(pdf_path).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"PDF file not found: {source}")
    with pymupdf.open(source) as document:
        if not document.is_pdf:
            raise ValueError(f"Input is not a PDF: {source}")
        if document.needs_pass and not document.authenticate(password or ""):
            raise ValueError(f"PDF requires a valid password: {source}")
        selected = list(pages) if pages is not None else range(1, len(document) + 1)
        for number in selected:
            if isinstance(number, bool) or not isinstance(number, int):
                raise ValueError("Page numbers must be integers (one-based).")
            if not 1 <= number <= len(document):
                raise ValueError(f"Page {number} is outside 1–{len(document)}: {source}")
        for number in selected:
            pixmap = document[number - 1].get_pixmap(
                dpi=dpi, colorspace=pymupdf.csRGB, alpha=False, annots=True
            )
            # Own the buffer so images remain valid after the document closes.
            pixels = np.frombuffer(pixmap.samples, dtype=np.uint8)
            image = pixels.reshape(pixmap.height, pixmap.width, 3).copy()
            yield RenderedPage(source, number, dpi, image)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path, help="Input PDF, in any folder")
    parser.add_argument("--dpi", type=int, default=300)
    parser.add_argument("--pages", type=int, nargs="+", help="One-based page numbers")
    parser.add_argument("--output", type=Path, required=True, help="Folder for page PNGs")
    args = parser.parse_args(argv)
    try:
        args.output.mkdir(parents=True, exist_ok=True)
        count = 0
        for page in render_pdf(args.pdf, dpi=args.dpi, pages=args.pages):
            destination = args.output / f"{page.source_pdf.stem}_page_{page.page_number:04d}.png"
            height, width, _ = page.image.shape
            pixmap = pymupdf.Pixmap(pymupdf.csRGB, width, height, page.image.tobytes(), False)
            pixmap.set_dpi(page.dpi, page.dpi)
            # Refuse collisions, including PDFs with the same stem.
            with destination.open("xb") as output:
                output.write(pixmap.tobytes("png"))
            print(f"{destination} ({width} x {height}, {page.dpi} DPI)")
            count += 1
        print(f"Rendered {count} page(s).")
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"Error: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
