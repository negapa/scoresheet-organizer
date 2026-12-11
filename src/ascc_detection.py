"""Rectangular ASCC forms: three distinct header rows above 3 x 20 moves.

Keep the entire scan strip containing each sheet. Unlike the legacy notch
profile, the normalized image contains the paper, not just the printed table.
"""
import cv2
import numpy as np

from .detection import DetectedSheet, DetectionResult, isolate_grid_lines


def _ordered_quad(points):
    points = np.asarray(points, np.float32)
    center = points.mean(axis=0)
    points = points[np.argsort(np.arctan2(points[:, 1] - center[1], points[:, 0] - center[0]))]
    return np.roll(points, -int(np.argmin(points.sum(axis=1))), axis=0)


def _header_geometry(image, quad):
    """Find 20 uniform move rows below the differently partitioned header.

    A plain rectangular border or a uniform grid cannot establish orientation.
    Compare vertical separators in the three header rows against the move grid.
    """
    target = np.float32([[0, 0], [599, 0], [599, 799], [0, 799]])
    transform = cv2.getPerspectiveTransform(quad, target)
    table = cv2.warpPerspective(image, transform, (600, 800))
    gray = cv2.cvtColor(table, cv2.COLOR_RGB2GRAY)
    ink = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                cv2.THRESH_BINARY_INV, 35, 15)
    horizontal = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((1, 90), np.uint8))
    projection = (horizontal[:, 15:-15] > 0).mean(axis=1)
    peaks = np.flatnonzero(projection > .45)
    groups = np.split(peaks, np.where(np.diff(peaks) > 3)[0] + 1)
    lines = np.array([np.average(g, weights=projection[g]) for g in groups if len(g)])
    if len(lines) < 21:
        return None
    # The marked header occupies about 16% of the table, followed by 20 rows.
    best = None
    for start in lines[(lines > 85) & (lines < 185)]:
        spacing = (799 - start) / 20
        errors = [np.min(abs(lines - (start + spacing * i))) / spacing for i in range(21)]
        if max(errors) > .22:
            continue
        vertical = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((24, 1), np.uint8))
        body = (vertical[int(start + spacing):730, 12:-12] > 0).mean(axis=0)
        header = (vertical[10:int(start - 8), 12:-12] > 0).mean(axis=0)
        separators = body > .5
        if separators.sum() < 9:
            continue
        difference = float(np.mean(body[separators] - header[separators]))
        # Inverted sheets have normal move columns at the top, so no contrast.
        if difference < .16:
            continue
        score = difference - float(np.mean(errors))
        if best is None or score > best[0]:
            best = (score, float(start / 799))
    return best


def detect_ascc(image, config):
    if not isinstance(image, np.ndarray) or image.dtype != np.uint8 or image.ndim != 3 or image.shape[2] != 3:
        raise ValueError('Expected a uint8 RGB page.')
    if min(image.shape[:2]) < 35:
        raise ValueError('Page image must be at least 35 pixels in each dimension.')
    mask = isolate_grid_lines(image, config)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    silhouette = np.zeros_like(mask)
    cv2.drawContours(silhouette, contours, -1, 255, cv2.FILLED)
    size = max(5, round(min(mask.shape) / 250)) | 1
    silhouette = cv2.morphologyEx(silhouette, cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size)))
    contours, _ = cv2.findContours(silhouette, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    candidates, rejected = [], []
    for contour in contours:
        area = cv2.contourArea(contour)
        if area < max(config.min_area_pixels, image.shape[0] * image.shape[1] * config.min_area_fraction):
            continue
        quad = None
        for epsilon in (.006, .01, .015, .025):
            polygon = cv2.approxPolyDP(contour, epsilon * cv2.arcLength(contour, True), True).reshape(-1, 2)
            if len(polygon) == 4 and cv2.isContourConvex(polygon):
                quad = _ordered_quad(polygon)
                break
        best = None
        if quad is not None:
            for turn in range(4):
                oriented = np.roll(quad, -turn, axis=0)
                width = np.linalg.norm(oriented[1] - oriented[0])
                height = np.linalg.norm(oriented[3] - oriented[0])
                if not .65 < width / height < 1.02:
                    continue
                geometry = _header_geometry(image, oriented)
                if geometry and (best is None or geometry[0] > best[0]):
                    best = (*geometry, oriented)
        if best is None:
            rejected.append(dict(bbox=list(cv2.boundingRect(contour)), area=area,
                                 reason='No reliable ASCC header and 20-row signature'))
        else:
            candidates.append(dict(contour=contour, score=best[0], grid_start=best[1], table=best[2]))
    if not candidates:
        return DetectionResult([], mask, rejected, ['No ASCC tables detected; review the original page.'])
    # The two sheets occupy adjacent scan strips. Partition only across their
    # short axis, keeping the complete top and bottom of each physical sheet.
    table = candidates[0]['table']
    side = table[1] - table[0]
    axis = 0 if abs(side[0]) > abs(side[1]) else 1
    candidates.sort(key=lambda c: float(c['table'][:, axis].mean()))
    cuts = [0]
    warnings = []
    for left, right in zip(candidates, candidates[1:]):
        edge1, edge2 = left['table'][:, axis].max(), right['table'][:, axis].min()
        if edge2 <= edge1:
            return DetectionResult([], mask, rejected, ['Overlapping table strips; select full sheet regions manually.'])
        cuts.append(round(float((edge1 + edge2) / 2)))
    cuts.append(image.shape[1 if axis == 0 else 0])
    target = np.float32([[0, 0], [999, 0], [999, 1399], [0, 1399]])
    sheets = []
    for index, candidate in enumerate(candidates, 1):
        x0, y0 = (cuts[index - 1], 0) if axis == 0 else (0, cuts[index - 1])
        x1, y1 = (cuts[index], image.shape[0]) if axis == 0 else (image.shape[1], cuts[index])
        table = candidate['table']
        angle = np.degrees(np.arctan2(*(table[1] - table[0])[::-1]))
        correction = int(-round(float(angle) / 90) * 90) % 360
        corners = np.float32([[x0, y0], [x1 - 1, y0], [x1 - 1, y1 - 1], [x0, y1 - 1]])
        corners = np.roll(corners, -(correction // 90), axis=0)
        transform = cv2.getPerspectiveTransform(corners, target)
        crop = np.rot90(image[y0:y1, x0:x1], k=-(correction // 90)).copy()
        normalized = cv2.warpPerspective(image, transform, (1000, 1400), flags=cv2.INTER_CUBIC)
        normalized_table = cv2.perspectiveTransform(table[None], transform)[0]
        # All space above the table, across the entire sheet width; exclude the
        # table itself even on a slightly tilted scan.
        board_bottom = max(1, int(np.floor(normalized_table[:2, 1].min())))
        sheet = DetectedSheet(index, candidate['contour'], table, corners, transform,
            normalized, correction, candidate['score'], crop, (x0, y0, x1, y1), config.padding_pct)
        sheet.table_corners = table
        sheet.normalized_table = normalized_table
        sheet.board_bbox = [0, 0, 1000, board_bottom]
        sheet.grid_start_fraction = candidate['grid_start']
        sheets.append(sheet)
    if rejected:
        warnings.append(f'{len(rejected)} large region(s) failed the ASCC table check; review inventory.')
    return DetectionResult(sheets, mask, rejected, warnings)


def measure_ascc_rows(sheet):
    """Measure writing in the table's 60 moves, excluding its header and gutters."""
    from .fullness import measure_rows
    # Map the confirmed ASCC move grid onto the legacy measurement coordinates;
    # header and paper margins never enter the move-density analysis.
    top = sheet.grid_start_fraction
    quad = sheet.normalized_table.copy()
    quad[0] += (quad[3] - quad[0]) * top
    quad[1] += (quad[2] - quad[1]) * top
    target = np.float32([[0, 310], [999, 310], [999, 1325], [0, 1325]])
    transform = cv2.getPerspectiveTransform(quad, target)
    aligned = cv2.warpPerspective(sheet.normalized, transform, (1000, 1400),
        borderMode=cv2.BORDER_CONSTANT, borderValue=(255, 255, 255))
    measurement = measure_rows(aligned)
    # Persist row boxes in the full normalized sheet, for review annotations.
    inverse = np.linalg.inv(transform)
    for row in measurement['rows']:
        x0, y0, x1, y1 = row['bbox']
        points = cv2.perspectiveTransform(np.float32([[[x0,y0],[x1,y0],[x1,y1],[x0,y1]]]), inverse)[0]
        lo, hi = points.min(axis=0), points.max(axis=0)
        row['bbox'] = [max(0, int(lo[0])), max(0, int(lo[1])), min(1000, int(hi[0])), min(1400, int(hi[1]))]
    measurement['format'] = 'ascc'
    return measurement
