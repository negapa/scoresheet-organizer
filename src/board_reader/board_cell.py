"""Turn the board-number cell of a scanned sheet into the handwriting alone, ready for the digit reader.

A board cell holds printed marks (a label such as "TABLE NO.", the cell's own lines, a dotted line) and the number
someone wrote. The printed marks are the same on every sheet of a tournament, the writing is not. So the printed
marks of a PDF are found by lining up all its board cells and keeping the darkness that most of them share
(`printed_marks`). They are taken away from each cell, then what is left of straight ruled lines.
"""
import cv2
import numpy as np

SHIFT = 16         # cells of one PDF are lined up within this many pixels (some crops sit a little off the cell)
SHARE = 0.6        # a printed mark is dark in at least this part of the cells
PRINT_LEVEL = 0.2  # darkness that counts as a printed mark in the shared picture
GROW = 2           # printed marks are cleared this many pixels wider, for small shifts
MIN_CELLS = 6      # fewer cells than this give no reliable shared picture
LINE = 0.5         # a row with ink over half of the cell is a printed line (columns: 0.6)
FAINTEST = 0.15    # ink is at least this much darker than the paper
INK_PART = 0.45    # and at least this part of the darkest ink in the cell


def darkness(gray):
    """0 for paper, 1 for black. The paper brightness is measured around each place, so grey scans work too."""
    gray = np.asarray(gray, np.float32)
    paper = cv2.dilate(gray, np.ones((15, 15), np.uint8))
    paper = cv2.GaussianBlur(paper, (0, 0), 6)
    return np.clip(1 - gray / np.maximum(paper, 1), 0, 1)


def _shift(picture, dy, dx):
    moved = np.zeros_like(picture)
    height, width = picture.shape
    moved[max(dy, 0):height + min(dy, 0), max(dx, 0):width + min(dx, 0)] = \
        picture[max(-dy, 0):height + min(-dy, 0), max(-dx, 0):width + min(-dx, 0)]
    return moved


def best_shift(dark, reference):
    """The move (dy, dx) of `dark` that lies best on top of `reference`, found by correlation."""
    padded = cv2.copyMakeBorder(dark.astype(np.float32), SHIFT, SHIFT, SHIFT, SHIFT, cv2.BORDER_CONSTANT, value=0)
    scores = cv2.matchTemplate(padded, reference.astype(np.float32), cv2.TM_CCORR)
    if not np.isfinite(scores).all() or scores.max() <= 0:
        return 0, 0
    y, x = np.unravel_index(int(np.argmax(scores)), scores.shape)
    # Taking the reference at (y, x) of the padded cell means the cell must move by (SHIFT - y, SHIFT - x).
    return SHIFT - int(y), SHIFT - int(x)


def _resize(picture, shape):
    return cv2.resize(picture, (int(shape[1]), int(shape[0])), interpolation=cv2.INTER_AREA)


def printed_marks(grays, rounds=2):
    """The darkness that most cells share after lining them up, or None for too few cells."""
    if len(grays) < MIN_CELLS:
        return None
    shape = np.median([g.shape for g in grays], axis=0).astype(int)
    darks = [_resize(darkness(g), shape) for g in grays]
    moves = [(0, 0)] * len(darks)
    for _ in range(rounds):
        stack = np.array([_shift(d, *m) for d, m in zip(darks, moves)])
        reference = np.percentile(stack, 100 * (1 - SHARE), axis=0)
        moves = [best_shift(d, reference) for d in darks]
    stack = np.array([_shift(d, *m) for d, m in zip(darks, moves)])
    return np.percentile(stack, 100 * (1 - SHARE), axis=0).astype(np.float32)


def remove_printed(dark, marks):
    """Line the cell up with the printed marks and clear the ink under them."""
    if marks is None:
        return dark
    marks = _resize(marks, dark.shape)
    dy, dx = best_shift(dark, marks)
    mask = (_shift(marks, -dy, -dx) > PRINT_LEVEL).astype(np.uint8)
    mask = cv2.dilate(mask, np.ones((2 * GROW + 1, 2 * GROW + 1), np.uint8)) > 0
    cleared = dark.copy()
    cleared[mask] = 0
    return cleared


def _bands(amount, limit):
    places = np.flatnonzero(amount > limit)
    if not len(places):
        return []
    groups = np.split(places, np.flatnonzero(np.diff(places) > 1) + 1)
    return [(group[0], group[-1]) for group in groups]


def remove_lines(ink, share=LINE):
    """Clear long rows of ink (printed rules), but keep the pixels where a stroke crosses them."""
    ink = ink.copy()
    height, width = ink.shape
    for first, last in _bands(ink.sum(axis=1), share * width):
        first, last = max(first - 1, 0), min(last + 1, height - 1)
        above = ink[max(first - 2, 0):first].any(axis=0) if first > 0 else np.zeros(width, bool)
        below = ink[last + 1:last + 3].any(axis=0) if last < height - 1 else np.zeros(width, bool)
        crossing = np.convolve(above & below, np.ones(3), "same") > 0
        ink[first:last + 1, ~crossing] = False
    return ink


def drop_remnants(ink):
    """Remove what is left of printed lines: flat thin pieces, tall thin pieces at the sides, specks."""
    height, width = ink.shape
    count, labels, stats, _ = cv2.connectedComponentsWithStats(ink.astype(np.uint8), connectivity=8)
    keep = np.zeros(count, bool)
    for i in range(1, count):
        x, y, w, h, area = stats[i]
        flat = h <= max(3, 0.1 * height) and w >= 2.5 * h
        side = w <= max(3, 0.04 * width) and h >= 0.45 * height and (x < 0.12 * width or x + w > 0.88 * width)
        touches = x == 0 or y == 0 or x + w == width or y + h == height
        solid = w > 8 and h > 8 and area > 0.55 * w * h          # a printed logo or a filled cell, not a pen stroke
        keep[i] = not (flat or side or solid or (touches and min(w, h) <= 4) or area < 4)
    return keep[labels]


def handwriting(gray, marks=None):
    """True where the cell holds handwriting. `gray` is the cell in shades of grey, `marks` from printed_marks."""
    dark = remove_printed(darkness(gray), marks)
    if (dark > 0.08).sum() < 15:
        return np.zeros(dark.shape, bool)
    ink = dark > max(FAINTEST, INK_PART * float(np.percentile(dark, 99.7)))
    ink = remove_lines(ink)
    ink = remove_lines(ink.T, 0.6).T
    return drop_remnants(ink)
