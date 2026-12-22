"""Find where the board number is written when it has no printed box, from several sheets of one PDF.

Everything handwritten above the first row of moves is split into words (pieces of ink close together on one line;
a dash or a wide gap ends a word, so in "G7-38" the "38" is a word of its own). The board reader reads each word.
People write the board number in different places, so the sure numbers are not matched by place: one number is
chosen on each sheet so that the chosen numbers stay the same or go up a little from sheet to sheet. The round and
the date are the same on neighbouring sheets, and the time or a result does not go up in small steps. The same
score as for printed boxes (find_cell.score) decides.

The wizard runs this next to find_cell: when both point at the same place that place is sure, when only one finds
something it is shown, and when they disagree the finder says it is not sure.
"""
import cv2
import numpy as np

from . import board
from .board_cell import handwriting, printed_marks
from .find_cell import LEAD, MIN_SCORE, MIN_SHEETS, score

GAP = 0.45            # pieces closer than this many ink heights belong to one word
DASH = 0.35           # a flat piece lower than this share of its neighbours' height is a dash: it ends a word
GROW = 12             # px around the place found: handwriting moves from sheet to sheet
MIN_HEIGHT, MIN_INK = 18, 60   # smaller words are left-overs of printed lines or dots, not a written number
LARGEST = 4           # per sheet only the numbers with the most ink are kept: a board number is written big
BAND = 60             # px: the numbers of one chain are written at about the same height on the sheet


def words(ink):
    """Boxes (x0, y0, x1, y1) of the handwritten words in an ink mask, and the pieces of each."""
    count, labels, stats, _ = cv2.connectedComponentsWithStats(ink.astype(np.uint8), connectivity=8)
    pieces = [(i, *stats[i][:4]) for i in range(1, count) if stats[i][4] >= 6]
    pieces.sort(key=lambda p: p[1])
    groups = []
    for index, x, y, w, h in pieces:
        for group in groups:
            gx0, gy0, gx1, gy1 = group['box']
            height = gy1 - gy0
            overlap = min(gy1, y + h) - max(gy0, y)
            if overlap > 0.3 * min(height, h) and x - gx1 < GAP * max(height, h) and h > DASH * height:
                group['box'] = [min(gx0, x), min(gy0, y), max(gx1, x + w), max(gy1, y + h)]
                group['pieces'].append(index)
                break
        else:
            groups.append({'box': [x, y, x + w, y + h], 'pieces': [index]})
    out = []
    for group in groups:
        x0, y0, x1, y1 = group['box']
        if not (12 <= y1 - y0 <= 90 and x1 - x0 <= 260):
            continue                  # specks, dashes, long lines of writing
        if (y1 - y0) < DASH * (x1 - x0) and len(group['pieces']) == 1:
            continue                  # a lone flat stroke: a dash or an underline
        out.append(((x0, y0, x1, y1), np.isin(labels[y0:y1, x0:x1], group['pieces'])))
    return out


def numbers(gray, marks):
    """The sure numbers written on one sheet's header: [(centre x, centre y, box, reading)]."""
    ink = handwriting(gray, marks)
    found = []
    for (x0, y0, x1, y1), part in sorted(words(ink), key=lambda w: -int(w[1].sum()))[:LARGEST * 3]:
        reading = board.read_ink(np.pad(part, 3))
        if y1 - y0 < MIN_HEIGHT or part.sum() < MIN_INK:
            continue
        if reading.sure and 1 <= reading.value <= 999:
            found.append(((x0 + x1) / 2, (y0 + y1) / 2, (x0, y0, x1, y1), reading))
    return found[:LARGEST]


UP, SAME = 1.0, 0.4   # what one step of the chain is worth: going up by 1 to 3, or staying the same (two sheets per board)


def chain(found, banned=frozenset(), direction=1):
    """The best run of numbers, at most one per sheet, that stays the same or goes up a little from sheet to sheet
    (direction 1) or down a little (direction -1).

    found: per sheet a list of (box, reading). Returns ({sheet: index into found[sheet]}, worth)."""
    best = {}                                     # (sheet, index) -> (worth, previous)
    for i, options in enumerate(found):
        for a, (box, here) in enumerate(options):
            if (i, a) in banned:
                continue
            best[(i, a)] = (0.0, None)
            for (j, b), (worth, _) in list(best.items()):
                if j >= i:
                    continue
                step = direction * (here.value - found[j][b][1].value)
                if abs((box[1] + box[3]) - (found[j][b][0][1] + found[j][b][0][3])) / 2 > BAND:
                    continue
                if 0 < step <= 3 * (i - j) or (step == 0 and i - j <= 2):
                    gain = worth + (UP if step else SAME)
                    if gain > best[(i, a)][0]:
                        best[(i, a)] = (gain, (j, b))
    if not best:
        return {}, 0.0
    end = max(best, key=lambda k: best[k][0])
    picked, worth = {}, best[end][0]
    while end is not None:
        picked[end[0]] = end[1]
        end = best[end][1]
    return picked, worth


ZONE_W, ZONE_H, STRIDE = 300, 120, 50   # px: the window that the board number of every sheet must fall in


def find_board_spot(grays, first_row):
    """grays: the sheets (1000 x 1400, uint8) in PDF order; first_row: y of the first move row.

    People write the board number in different places, but within one area. A window (ZONE_W x ZONE_H) slides over
    the header; in each, one sure number per sheet is chosen so that the chosen numbers form the best chain (see
    chain), and the chain is scored like a printed box (find_cell.score). Returns {box, boxes, score, sure, values,
    sheets} or None when no window holds board numbers.
    """
    if len(grays) < MIN_SHEETS:
        return None
    bottom = int(max(40, min(first_row, grays[0].shape[0])))
    headers = [g[:bottom].astype(np.float32) for g in grays]
    marks = printed_marks(headers)
    found = [[(box, reading) for _, _, box, reading in numbers(header, marks)] for header in headers]
    nothing = board.BoardReading('', None, 0.0)
    height, width = grays[0].shape
    results = []
    for y in range(0, max(1, bottom - ZONE_H // 2), STRIDE // 2):
        for x in range(0, max(1, width - ZONE_W // 2), STRIDE):
            inside = [[(box, r) for box, r in options
                       if x <= (box[0] + box[2]) / 2 < x + ZONE_W and y <= (box[1] + box[3]) / 2 < y + ZONE_H]
                      for options in found]
            picked = max((chain(inside, direction=d) for d in (1, -1)), key=lambda c: c[1])[0]
            readings = [inside[s][picked[s]][1] if s in picked else nothing for s in range(len(inside))]
            value, values = score(readings)
            if value > 0:
                boxes = [inside[s][a][0] for s, a in sorted(picked.items())]
                results.append((value, values, boxes, (x, y, x + ZONE_W, y + ZONE_H)))
    if not results:
        return None
    results.sort(key=lambda r: -r[0])
    best, values, boxes, zone = results[0]
    used = {tuple(b) for b in boxes}
    others = [r[0] for r in results[1:] if not used & {tuple(b) for b in r[2]}]
    second = others[0] if others else 0.0
    boxes = np.array(boxes)
    return {'box': [int(max(0, boxes[:, 0].min() - GROW)), int(max(0, boxes[:, 1].min() - GROW)),
                    int(min(width, boxes[:, 2].max() + GROW)), int(min(bottom, boxes[:, 3].max() + GROW))],
            'boxes': [[int(v) for v in b] for b in boxes],
            'score': round(best, 3), 'sure': bool(best >= MIN_SCORE and best >= LEAD * second),
            'values': values, 'sheets': len(grays), 'zone': [int(v) for v in zone],
            'readings': [in_zone(options, zone) for options in found]}


def in_zone(options, zone):
    """The number with the most ink written in the zone on one sheet (options as numbers() gives them), or nothing.

    This does not look at the other sheets, so it can disagree with the expected board."""
    x0, y0, x1, y1 = zone
    for box, reading in options:                  # numbers() lists them with the most ink first
        if x0 <= (box[0] + box[2]) / 2 < x1 and y0 <= (box[1] + box[3]) / 2 < y1:
            return reading
    return board.BoardReading('', None, 0.0)


def same_place(box, spot_box):
    """Does the place found by its numbers lie in the printed box (the centre of one inside the other)?"""
    cx, cy = (spot_box[0] + spot_box[2]) / 2, (spot_box[1] + spot_box[3]) / 2
    return box[0] <= cx <= box[2] and box[1] <= cy <= box[3]
