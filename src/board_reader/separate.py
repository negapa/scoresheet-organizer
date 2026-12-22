"""Find out which ink belongs to which digit.

Some digits are written in two parts, and some neighbours touch each other. A rule cannot decide
that, but the network can: we try all sensible ways to join and cut, and keep the best reading.
"""

import numpy as np

OVERLAP = 0.5  # parts above each other for more than half of their width always belong together
WIDE = 0.8     # a part that is wider than this part of its height may be two digits
GAP = 0.25     # parts with more space than this between them are never joined (1 = the tallest digit)
WIDEST = 1.5   # a digit is never wider than this
CUT, DROP = 1.0, 1.0  # what it costs to cut a part, and to ignore one


def sides(part):
    """Left, top, right and bottom of a part. A part is a list of tables with x, y points."""
    points = np.concatenate(part)
    return (*points.min(axis=0).tolist(), *points.max(axis=0).tolist())


def group_parts(parts):
    """Join parts that are above each other, such as a 5 and its bar. Sorted from left to right."""
    groups = []
    for part in sorted(parts, key=lambda part: sides(part)[0]):
        if groups:
            left, _, right, _ = sides(part)
            group_left, _, group_right, _ = sides(groups[-1])
            shared = min(right, group_right) - max(left, group_left)
            if shared > OVERLAP * max(min(right - left, group_right - group_left), 1):
                groups[-1] = groups[-1] + part
                continue
        groups.append(part)
    return groups


def cut_wide(part, most=3):
    """Cut a wide part where the ink is thin, because two digits may be touching there."""
    left, top, right, bottom = sides(part)
    width = right - left + 1
    if width < WIDE * (bottom - top + 1):
        return [part]
    points = np.concatenate(part)
    amount = np.bincount(points[:, 0].astype(int) - int(left), minlength=int(width))
    smooth = np.convolve(amount, np.ones(3) / 3, "same")
    places = []
    for x in np.argsort(smooth, kind="stable"):
        if 0.2 * width < x < 0.8 * width and all(abs(x - other) > 0.1 * width for other in places):
            places.append(int(x))
        if len(places) == most:
            break
    slices = np.searchsorted(sorted(places), points[:, 0] - left, side="right")
    return [[points[slices == i]] for i in range(len(places) + 1)]


def possible_digits(parts, tallest, most=4):
    """All rows of neighbours (from, up to) that could be one digit."""
    boxes = [sides(part) for part in parts]
    rows = []
    for start in range(len(parts)):
        right = boxes[start][2]
        for end in range(start + 1, min(start + most, len(parts)) + 1):
            left, _, part_right, _ = boxes[end - 1]
            if end > start + 1 and left - right > GAP * tallest:
                break
            right = max(right, part_right)
            if end == start + 1 or right - boxes[start][0] <= WIDEST * tallest:
                rows.append((start, end))
    return rows


def best_way(rows, scores, is_cut):
    """Choose the rows that cover all parts and have the highest total score.

    `is_cut[i]` says if the border between part i and the next one was made by cut_wide.
    This is called dynamic programming: the best way to part 5 uses the best ways to parts 1 to 4.
    """
    count = max(end for _, end in rows)
    best = [(0.0, [])] + [(-np.inf, [])] * count
    for end in range(1, count + 1):
        for (start, stop), score in zip(rows, scores):
            if stop != end:
                continue
            cost = CUT if end < count and is_cut[end - 1] else 0
            total = best[start][0] + score - cost
            if total > best[end][0]:
                best[end] = (total, best[start][1] + [(start, end)])
    return best[count][1]
