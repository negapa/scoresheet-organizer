"""Validated manual sheet geometry, using the detector's normalization format."""

import cv2
import numpy as np


def warp_region(rgb, corners, slack=0.0):
    """slack: how far outside the page (as a fraction of its size) corners may lie. Hand-drawn regions use 0; the
    detector's own sheet outlines often overshoot a full-page scan's edge a little, so they pass slack=.2."""
    points = np.asarray(corners, dtype=np.float32)
    if points.shape != (4, 2) or not np.isfinite(points).all():
        raise ValueError('Select four sheet corners in TL, TR, BR, BL order.')
    height, width = rgb.shape[:2]
    slack_x, slack_y = slack * width, slack * height
    if ((points[:, 0] < -slack_x).any() or (points[:, 0] >= width + slack_x).any()
            or (points[:, 1] < -slack_y).any() or (points[:, 1] >= height + slack_y).any()):
        raise ValueError('Sheet boundaries must stay inside the page.')
    if not cv2.isContourConvex(points) or cv2.contourArea(points, oriented=True) < 100:
        raise ValueError('Sheet corners must form a clockwise, nonempty rectangle or quadrilateral.')
    target = np.array([[0, 0], [999, 0], [999, 1399], [0, 1399]], np.float32)
    transform = cv2.getPerspectiveTransform(points, target)
    return cv2.warpPerspective(rgb, transform, (1000, 1400), flags=cv2.INTER_CUBIC,
                               borderMode=cv2.BORDER_CONSTANT, borderValue=(255, 255, 255))


def board_box(box):
    if not isinstance(box, (list, tuple)) or len(box) != 4 or any(type(x) is not int for x in box):
        raise ValueError('Draw the board-number area on the normalized sheet.')
    x0, y0, x1, y1 = box
    if not (0 <= x0 < x1 <= 1000 and 0 <= y0 < y1 <= 1400):
        raise ValueError('Board-number area must be inside the normalized sheet.')
    return box


def trim_warp_padding(image, source_shape, corners):
    """Remove only canvas outside the scan, never white pixels in the scan.

    Detector envelopes may reach far past a scan's edge. A separately warped
    coverage mask distinguishes that artificial canvas from real paper margins.
    Canonical images used for measurements are left unchanged by callers.
    """
    height, width = image.shape[:2]
    target = np.float32([[0,0],[width-1,0],[width-1,height-1],[0,height-1]])
    transform = cv2.getPerspectiveTransform(np.float32(corners), target)
    source_height, source_width = (int(np.ceil(v)) for v in source_shape[:2])
    coverage = cv2.warpPerspective(np.ones((source_height, source_width), np.uint8), transform,
                                   (width, height), flags=cv2.INTER_NEAREST,
                                   borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    points = cv2.findNonZero(coverage)
    if points is None:
        return image
    x, y, w, h = cv2.boundingRect(points)
    return image[y:y+h, x:x+w]


def needs_quality_review(sheet):
    value = sheet.get('fullness', {})
    if value.get('status') == 'human_reviewed':
        return False
    if sheet.get('form_format') == 'rcf' and not sheet.get('placeholder'):
        # Table-style sheets: only a poor scan needs a person. A grid that could not be measured is treated as an ordinary
        # partial sheet; the possible continuations, missed sheets and single sheets are what the person is asked about,
        # and the boards-found-versus-expected counts show if something went wrong.
        return bool(value.get('low_quality')) or sheet.get('quality') == 'low_quality'
    return not sheet.get('placeholder') and (value.get('status') == 'grid_uncertain'
                                            or value.get('low_quality', False)
                                            or bool(sheet.get('review_reasons'))
                                            or (sheet.get('quality') == 'low_quality' and value.get('status') != 'human_reviewed'))


def overlap_fraction(first, second):
    a, b = (np.asarray(points, dtype=np.float32) for points in (first, second))
    area, _ = cv2.intersectConvexConvex(a, b)
    return area / max(1, min(abs(cv2.contourArea(a)), abs(cv2.contourArea(b))))


def reading_order(regions):
    """Group overlapping vertical centers into rows, then sort each row left to right."""
    def bounds(region):
        points = np.asarray(region['corners'])
        return points.min(axis=0), points.max(axis=0)
    remaining = sorted(regions, key=lambda r: float(bounds(r)[0][1]))
    result = []
    while remaining:
        first = remaining[0]
        lo, hi = bounds(first)
        center = (lo[1] + hi[1]) / 2
        row = [r for r in remaining if bounds(r)[0][1] <= center <= bounds(r)[1][1]]
        result.extend(sorted(row, key=lambda r: float(bounds(r)[0][0])))
        ids = {id(r) for r in row}
        remaining = [r for r in remaining if id(r) not in ids]
    return result
