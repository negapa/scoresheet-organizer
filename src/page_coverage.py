"""How much of each page the detected sheets cover.

A page whose detected sheets fill less than half of it probably has another sheet the detector missed,
so it should be looked at (a full-size sheet, or two half-page sheets, cover well over half).
"""
from pathlib import Path

LOW_COVERAGE = 0.5


def polygon_area(points):
    n = len(points)
    return abs(sum(points[i][0] * points[(i + 1) % n][1] - points[(i + 1) % n][0] * points[i][1] for i in range(n))) / 2


def page_pixel_sizes(pages, dpi):
    """{page_key: (width, height)} in pixels at `dpi`, read from the PDFs without rendering. Unreadable pages are left out."""
    import pymupdf
    sizes, open_docs = {}, {}
    try:
        for key, page in pages.items():
            if page.get('empty_page'):
                continue
            source = page.get('source_pdf')
            try:
                if source not in open_docs:
                    open_docs[source] = pymupdf.open(source) if Path(str(source)).is_file() else None
                doc = open_docs[source]
                if doc is None:
                    continue
                rect = doc.load_page(page['page_number'] - 1).rect
            except Exception:
                continue
            sizes[key] = (rect.width * dpi / 72, rect.height * dpi / 72)
    finally:
        for doc in open_docs.values():
            if doc is not None:
                doc.close()
    return sizes


def page_coverage(sheets_by_page, sizes):
    """{page_key: fraction of the page covered by its detected sheets} for pages that have at least one sheet."""
    result = {}
    for key, sheets in sheets_by_page.items():
        corners = [s['corners'] for s in sheets if s.get('corners') and not s.get('empty')]
        if corners and key in sizes:
            width, height = sizes[key]
            result[key] = round(min(1.0, sum(polygon_area(c) for c in corners) / (width * height)), 3)
    return result


UNCOVERED_INK = 0.02     # fraction of the page that is dark outside every detected sheet before we suspect a missed sheet


def uncovered_ink(page, polygons, dpi, width_px=500):
    """Fraction of the page that is dark outside all detected sheets (scanner edges excluded).

    A page whose sheets cover under half of it is only suspicious if the rest is not blank: a small sheet on a large
    empty scan is fine, a second sheet's lines and handwriting are not.
    """
    import cv2
    import numpy as np
    import pymupdf
    with pymupdf.open(page['source_pdf']) as doc:
        sheet = doc.load_page(page['page_number'] - 1)
        zoom = width_px / sheet.rect.width
        pix = sheet.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        full_width = sheet.rect.width * dpi / 72
    gray = cv2.cvtColor(np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3), cv2.COLOR_RGB2GRAY)
    scale = width_px / full_width
    covered = np.zeros(gray.shape, np.uint8)
    for polygon in polygons:
        cv2.fillPoly(covered, [np.round(np.asarray(polygon, np.float64) * scale).astype(np.int32)], 255)
    covered = cv2.dilate(covered, np.ones((15, 15), np.uint8))
    keep = covered == 0
    edge = max(2, int(min(gray.shape) * .04))
    keep[:edge], keep[-edge:], keep[:, :edge], keep[:, -edge:] = False, False, False, False
    return float(((gray < 140) & keep).sum() / gray.size)


class PageCheckCache:
    """Page sizes and uncovered-ink readings kept beside a run so reopening it does not read every PDF again.

    An entry is tied to the PDF it came from (modified time and size) and, for ink, to the sheet outlines it was measured
    against, so a replaced PDF or an edited sheet is measured again."""
    NAME = 'page_checks_v1.json'

    def __init__(self, directory):
        import json
        self.path = Path(directory) / self.NAME
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            data = {}
        self.data = data if isinstance(data, dict) else {}
        self.sizes = self.data.setdefault('sizes', {})
        self.ink = self.data.setdefault('ink', {})
        self.changed = False

    @staticmethod
    def _source_signature(page):
        try:
            stat = Path(str(page.get('source_pdf'))).stat()
        except OSError:
            return None
        return [stat.st_mtime_ns, stat.st_size, page.get('page_number')]

    def page_sizes(self, pages, dpi):
        sizes, missing = {}, {}
        for key, page in pages.items():
            if page.get('empty_page'):
                continue
            signature = self._source_signature(page)
            entry = self.sizes.get(key)
            if signature is not None and isinstance(entry, dict) and entry.get('sig') == signature + [dpi]:
                sizes[key] = tuple(entry['size'])
            elif signature is not None:
                missing[key] = page
        if missing:
            for key, size in page_pixel_sizes(missing, dpi).items():
                sizes[key] = size
                self.sizes[key] = dict(sig=self._source_signature(missing[key]) + [dpi], size=list(size))
                self.changed = True
        return sizes

    def uncovered(self, key, page, polygons, dpi, measure):
        """The cached reading for this page, or measure(...) when the PDF or the sheet outlines changed."""
        signature = self._source_signature(page)
        outline = [[round(float(v)) for point in polygon for v in point] for polygon in polygons]
        wanted = None if signature is None else signature + [dpi, outline]
        entry = self.ink.get(key)
        if wanted is not None and isinstance(entry, dict) and entry.get('sig') == wanted:
            return entry['value']
        value = measure()
        if wanted is not None:
            self.ink[key] = dict(sig=wanted, value=value)
            self.changed = True
        return value

    def save(self):
        if not self.changed:
            return
        import json
        try:
            temporary = self.path.with_suffix('.tmp')
            temporary.write_text(json.dumps(self.data), encoding='utf-8')
            temporary.replace(self.path)
        except OSError:
            pass     # a read-only run folder just recomputes next time
