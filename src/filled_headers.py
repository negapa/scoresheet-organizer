"""Geometric anchors from WACC's three solid Black column-title cells."""
from itertools import combinations

import cv2
import numpy as np


def filled_header_tables(image, *, _strong_open=False):
    """Propose both possible upright tables for each aligned, evenly spaced trio.

    The right edge of the third cell is the table's right edge; one repeated
    block contains No., White and Black. The body/grid check chooses which side
    of the band is down. No logo or closed outer table contour is needed here.
    """
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    threshold, _ = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    # A white scanner margin can make Otsu split tinted paper from white,
    # instead of separating dark print from paper. Keep only genuinely dark ink.
    threshold = min(threshold, float(np.percentile(gray, 75)) * .72)
    dark = np.uint8(gray <= threshold) * 255
    size = max(5, round(min(gray.shape) * .005)) | 1
    if _strong_open:
        size = round(size * 1.4) | 1
    kernel = np.ones((size, size), np.uint8)
    # Remove thin attached grid lines before filling the small white letters;
    # closing first can join a dark cell to handwriting in the row above it.
    solid = cv2.morphologyEx(dark, cv2.MORPH_OPEN, kernel)
    solid = cv2.morphologyEx(solid, cv2.MORPH_CLOSE, kernel)
    contours, _ = cv2.findContours(solid, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cells = []
    for contour in contours:
        rectangle = cv2.minAreaRect(contour)
        width, height = sorted(rectangle[1], reverse=True)
        if not (height >= 4 and 2.4 < width / height < 12 and
                min(gray.shape) * .035 < width < min(gray.shape) * .4 and
                cv2.contourArea(contour) > width * height * .65):
            continue
        box = cv2.boxPoints(rectangle)
        edges = np.roll(box, -1, axis=0) - box
        axis = edges[np.argmax(np.linalg.norm(edges, axis=1))] / width
        cells.append(dict(center=np.float32(rectangle[0]), width=width, height=height, axis=axis))
    # Bound work on unrelated documents with many dark text blocks.
    cells = sorted(cells, key=lambda c: -c['width'] * c['height'])[:80]
    proposals = []
    for group in combinations(cells, 3):
        widths = np.array([c['width'] for c in group])
        heights = np.array([c['height'] for c in group])
        if widths.max() / widths.min() > 1.45 or heights.max() / heights.min() > 1.65:
            continue
        axis = group[0]['axis']
        if any(abs(float(np.dot(axis, c['axis']))) < .97 for c in group):
            continue
        ordered = sorted(group, key=lambda c: float(np.dot(c['center'], axis)))
        first, middle, last = [c['center'] for c in ordered]
        direction = last - first
        distance = float(np.linalg.norm(direction))
        if distance < 1:
            continue
        direction /= distance
        spacing = distance / 2
        if not 1.6 < spacing / float(widths.mean()) < 3.5:
            continue
        if np.linalg.norm(middle - (first + last) / 2) > max(4, float(heights.mean()) * .5):
            continue
        if abs(float(np.dot(axis, direction))) < .98:
            continue
        for sign in (1, -1):
            right = direction * sign
            down = np.float32([-right[1], right[0]])
            edge_cell = ordered[-1] if sign == 1 else ordered[0]
            top_right = edge_cell['center'] + right * edge_cell['width'] / 2 - down * edge_cell['height'] / 2
            table_width = 3 * spacing
            top_left = top_right - right * table_width
            # Include the entire body in the search; repeated rows refine its
            # bottom rather than assuming an exact row height from a blurred cell.
            depth = table_width * 1.4
            table = np.float32([top_left, top_right, top_right + down * depth, top_left + down * depth])
            if not any(np.max(abs(table - old)) < 8 for old in proposals):
                proposals.append(table)
    if not proposals and not _strong_open:
        return filled_header_tables(image, _strong_open=True)
    return proposals


def _horizontal_rules(gray, min_length, max_tilt_degrees=6):
    """Near-horizontal ruled lines as (y at the window centre, covered x-range), tolerant of a tilted scan.

    Contrast is stretched first (CLAHE) so faint printed rules stand out, then thin dark strokes are traced
    with a Hough transform instead of a strictly horizontal kernel, which a slightly rotated page defeats."""
    enhanced = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(4, 4)).apply(gray)
    ink = cv2.adaptiveThreshold(enhanced, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 31, 8)
    # The round logos and heavy lettering are thick dark shapes whose edges look like long lines; a printed rule is thin.
    size = max(7, round(min(gray.shape) * .06)) | 1
    blobs = cv2.morphologyEx(np.uint8(gray < min(110, np.percentile(gray, 30))) * 255, cv2.MORPH_OPEN, np.ones((size, size), np.uint8))
    ink[cv2.dilate(blobs, np.ones((size, size), np.uint8)) > 0] = 0
    found = cv2.HoughLinesP(ink, 1, np.pi / 720, threshold=max(20, int(min_length * .5)),
                            minLineLength=int(min_length), maxLineGap=max(4, int(min_length * .25)))
    centre = gray.shape[1] / 2
    rules = []
    for x_a, y_a, x_b, y_b in (found[:, 0] if found is not None else []):
        if x_a == x_b:
            continue
        slope = (y_b - y_a) / (x_b - x_a)
        if abs(slope) > np.tan(np.radians(max_tilt_degrees)):
            continue
        rules.append((float(y_a + slope * (centre - x_a)), min(x_a, x_b), max(x_a, x_b)))
    rules.sort()
    merged = []
    for y, x_lo, x_hi in rules:
        if merged and y - merged[-1][0] <= 6:     # strokes of one rule: keep the span they cover together
            _, lo, hi, count = merged[-1]
            merged[-1] = ((merged[-1][0] * count + y) / (count + 1), min(lo, x_lo), max(hi, x_hi), count + 1)
        else:
            merged.append((y, x_lo, x_hi, 1))
    return merged


# Where the printed TABLE NO. cell sits, in table widths measured from the top of the Black column-title band
# (calibrated on sheets whose cell was found by its ruled lines; the form is printed the same way every time).
CELL_TOP_ABOVE_BAND = .1667
CELL_BOTTOM_ABOVE_BAND = .1062
CELL_LEFT, CELL_RIGHT = .85, 1.0047


def band_table(image):
    """The move table as the three Black column-title cells show it on this very image (None if they are not there).

    The pipeline's nominal table is the same for every sheet, so it cannot say where a sheet that was cropped
    slightly off actually has its header."""
    height, width = image.shape[:2]
    nominal = width * .892
    for table in filled_header_tables(image):
        span = float(table[1, 0] - table[0, 0])
        if (abs(float(table[1, 1] - table[0, 1])) <= span * .06 and table[2, 1] > table[0, 1]
                and .6 * nominal < span < 1.3 * nominal):
            return table
    return None


def locate_board_cell(image, table=None):
    """The TABLE NO. cell, from the Black band measured on this image, then snapped to the printed rules around it.

    The rule lines are traced with a tilt-tolerant, contrast-stretched search; when they cannot be seen the
    band-relative position is used as it is. None when the band itself cannot be found."""
    table = band_table(image) if table is None else table
    if table is None:
        return None
    left = float(table[0, 0])
    span = float(table[1, 0] - table[0, 0])
    top = float((table[0, 1] + table[1, 1]) / 2)
    x0, x1 = left + span * CELL_LEFT, left + span * CELL_RIGHT
    y0, y1 = top - span * CELL_TOP_ABOVE_BAND, top - span * CELL_BOTTOM_ABOVE_BAND
    # Snap each edge to a ruled line within a small distance of where it should be.
    wx0, wx1 = max(0, round(x0 - span * .05)), min(image.shape[1], round(x1 + span * .05))
    wy0, wy1 = max(0, round(y0 - span * .03)), min(image.shape[0], round(y1 + span * .03))
    if wx1 - wx0 > 60 and wy1 - wy0 > 20:
        rules = [r for r in _horizontal_rules(cv2.cvtColor(image[wy0:wy1, wx0:wx1], cv2.COLOR_RGB2GRAY), span * .08)
                 if r[2] - r[1] >= span * .09]
        near_top = [wy0 + r[0] for r in rules if abs(wy0 + r[0] - y0) <= span * .02]
        near_bottom = [wy0 + r[0] for r in rules if abs(wy0 + r[0] - y1) <= span * .02]
        if near_top and near_bottom:
            y0 = min(near_top, key=lambda v: abs(v - y0))
            y1 = min(near_bottom, key=lambda v: abs(v - y1))
    box = [max(0, round(x0)), max(0, round(y0) + 1), min(image.shape[1], round(x1)), min(image.shape[0], round(y1))]
    return box if box[2] - box[0] >= 20 and box[3] - box[1] >= 15 else None


def board_cell_above_header(image, table, default, *, search_from_grid=False):
    """Topmost ruled field above the rightmost Black cell, in upright pixels."""
    left, top = table[0]
    right = table[1, 0]
    width = right - left
    x0, x1 = max(0, round(float(left))), min(image.shape[1], round(float(right)))
    y0 = max(0, round(float(top - width * .35))) if search_from_grid else max(0, default[1] - round(image.shape[0] * .07))
    y1 = min(image.shape[0], round(float(top)) - 4)
    if x1 - x0 < 50 or y1 - y0 < 20:
        return default
    gray = cv2.cvtColor(image[y0:y1, x0:x1], cv2.COLOR_RGB2GRAY)
    ink = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 35, 3 if search_from_grid else 15)
    if search_from_grid:
        ink = cv2.dilate(ink, np.ones((3,1), np.uint8))
    lines = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((1, max(25, round(width * (.08 if search_from_grid else .25)))), np.uint8))
    lines = cv2.dilate(lines, np.ones((11 if search_from_grid else 7, 1), np.uint8))
    peaks = np.flatnonzero((lines > 0).mean(axis=1) > (.5 if search_from_grid else .65))
    if not len(peaks):
        return default
    groups = np.split(peaks, np.where(np.diff(peaks) > 2)[0] + 1)
    positions = [y0 + float(g.mean()) for g in groups]
    for upper, lower in zip(positions, positions[1:]):
        position_ok = search_from_grid or abs(upper - default[1]) <= image.shape[0] * .03
        max_height = min(image.shape[0] * .09, width * .085) if search_from_grid else image.shape[0] * .09
        if position_ok and 15 <= lower - upper <= max_height:
            # The fields can be wider than the Black column; keep their usual
            # left boundary while anchoring the right edge to the detected table.
            box = [max(0, round(float(left + width * .846))), round(upper) + 1,
                   min(image.shape[1], round(float(right))), round(lower)]
            if box[2] - box[0] >= 20:
                return box
    return default


def recover_blank_board_cell(image, default):
    """Relocate old, blank board crops using the actual black header band."""
    height, width = image.shape[:2]
    tables = filled_header_tables(image)
    if not tables:
        # Large artificial white borders can dominate the threshold on older
        # crops; brighten the tinted paper to separate it from the solid cells.
        tables = filled_header_tables(cv2.convertScaleAbs(image, alpha=1.5))
    if not tables:
        # Old normalization could squash the cells so flat that they no longer
        # have the expected printed-cell aspect ratio. Search a stretched copy.
        stretched = cv2.resize(image, (width, height * 2))
        tables = [table * np.float32([1,.5]) for table in filled_header_tables(stretched)]
    for table in tables:
        left, right = table[:2]
        if not (0 <= left[0] < right[0] <= width and 0 <= min(left[1],right[1]) < height * .8):
            continue
        box = board_cell_above_header(image, table, default, search_from_grid=True)
        x0,y0,x1,y1 = box
        crop = image[y0:y1,x0:x1]
        if crop.size and (crop < 220).mean() > .01 and crop.std() > 3:
            return box
    return None
