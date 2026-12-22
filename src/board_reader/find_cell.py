"""Find the board-number cell of a new sheet type by itself, from several sheets of one PDF.

Every printed box above the first row of moves is a candidate. The board reader reads each box on every sheet
(after taking away what the sheets share, as for the board numbers themselves). The board cell is the box whose
readings look like board numbers:

- the reader is sure of a number from 1 to 999 on many sheets;
- the number is not the same on most sheets (that is the round, or a result);
- from one sheet to the next it stays the same or changes a little, all up or all down (sheets are scanned in board
  order or in the opposite order, two sheets per game).

The rule (MIN_SCORE, LEAD) was chosen on WACC 2026 PDFs of O2000 R3 and W2000 R2/R3 only. The wizard always shows
the box it found; the person checks it and can draw another one.
"""
import cv2
import numpy as np

from . import board
from .board_cell import printed_marks

MIN_SCORE = 0.25      # the best box must score at least this ...
LEAD = 1.5            # ... and this many times the next best box, or the finder says it is not sure
GROW = 4              # px added around a found box: sheets of one PDF are not all cut at the same place
MOST_COMMON = 0.6     # a number on more than this share of the sheets is not a board number
MIN_SHEETS = 6        # fewer sheets than this give too little to compare


def line_mask(gray):
    """The printed lines of a sheet (1000 x 1400): long horizontal and vertical strokes."""
    ink = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 31, 12)
    horizontal = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((1, 25), np.uint8))
    vertical = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((15, 1), np.uint8))
    return cv2.dilate(horizontal | vertical, np.ones((3, 3), np.uint8))


def printed_boxes(gray, first_row):
    """Closed printed boxes of a fitting size that end above `first_row` (the first row of moves), as x0,y0,x1,y1."""
    lines = line_mask(gray)
    count, _, stats, _ = cv2.connectedComponentsWithStats((lines == 0).astype(np.uint8), connectivity=4)
    height, width = lines.shape
    boxes = []
    for x, y, w, h, area in stats[1:count]:
        if x == 0 or y == 0 or x + w >= width or y + h >= height:
            continue                      # open to the edge of the sheet: not a closed box
        if not (25 <= w <= 450 and 18 <= h <= 160) or area < 0.7 * w * h:
            continue                      # too small or large for a handwritten number, or not a rectangle
        if y + h > first_row + 5:
            continue                      # a box of the move rows
        boxes.append((int(x), int(y), int(x + w), int(y + h)))
    return boxes


def read_box(grays, box):
    x0, y0, x1, y1 = box
    crops = [g[max(0, y0 - GROW):y1 + GROW, max(0, x0 - GROW):x1 + GROW].astype(np.float32) for g in grays]
    marks = printed_marks(crops)
    return [board.read_board(c, marks) for c in crops]


def score(found):
    """How much the readings of one box look like board numbers (0 = not at all), and the sure numbers."""
    values = [r.value for r in found if r.sure and r.value is not None and 1 <= r.value <= 999]
    if len(values) < 2:
        return 0.0, values
    common = max(values.count(v) for v in set(values)) / len(values)
    if common > MOST_COMMON:
        return 0.0, values
    pairs = list(zip(values, values[1:]))
    # Sheets are scanned in board order, or in the opposite order: either way the numbers change by small steps.
    steps = max(float(np.mean([0 <= b - a <= 3 for a, b in pairs])), float(np.mean([0 <= a - b <= 3 for a, b in pairs])))
    return len(values) / len(found) * (0.5 * steps + 0.5 * (1 - common)), values


def find_board_cell(grays, first_row):
    """grays: the sheets (1000 x 1400, uint8), in PDF order, the sample sheet first; first_row: y of the first move row.

    Returns {box, score, sure, values, sheets, boxes} with the box grown by GROW, or None when nothing fits.
    """
    if len(grays) < MIN_SHEETS:
        return None
    boxes = printed_boxes(grays[0], first_row)
    ranked = sorted(((score(read_box(grays, b)), b) for b in boxes), key=lambda r: -r[0][0])
    if not ranked or ranked[0][0][0] <= 0:
        return None
    (best, values), (x0, y0, x1, y1) = ranked[0]
    second = ranked[1][0][0] if len(ranked) > 1 else 0.0
    height, width = grays[0].shape
    return {'box': [max(0, x0 - GROW), max(0, y0 - GROW), min(width, x1 + GROW), min(height, y1 + GROW)],
            'score': round(best, 3), 'sure': bool(best >= MIN_SCORE and best >= LEAD * second),
            'values': values, 'sheets': len(grays), 'boxes': len(boxes)}
