"""Preset wizard logic: turn a few drawn rectangles on one sample page into a sheet preset.

Everything here is pure image/geometry code (no web, no Qt). The sample is always the
upright image the user chose; all drawn points are pixels on that image.
"""
import cv2
import numpy as np

from .detection import DetectionConfig, isolate_grid_lines
from .rcf_detection import RCFProfile, UNIT, template_score, detect_rcf, _ordered_quad
from .presets.models import preset_from_dict
from .presets.validate import validate_preset

TEMPLATE_PAD = 0.35          # search box = drawn emblem box grown by this fraction on each side
MIN_TEMPLATE_PX = 12


def rotate(image, quarter_turns_clockwise):
    return np.ascontiguousarray(np.rot90(image, k=-(quarter_turns_clockwise % 4)))


def _homography(quad):
    return cv2.getPerspectiveTransform(UNIT, np.float32(quad))


def to_table_units(quad, points):
    """Image pixels -> table units (0..1 across the table, outside the table is <0 or >1)."""
    inverse = np.linalg.inv(_homography(quad))
    pts = np.float32(points).reshape(-1, 1, 2)
    return cv2.perspectiveTransform(pts, inverse).reshape(-1, 2)


def find_table_quads(image):
    """Candidate table rectangles on a page: the connected line network's outline, ordered TL,TR,BR,BL."""
    scale = min(1., 1800 / max(image.shape[:2]))
    work = cv2.resize(image, None, fx=scale, fy=scale) if scale < 1 else image
    mask = isolate_grid_lines(work, DetectionConfig())
    ry, rx = max(1, round(mask.shape[0] * .01)), max(1, round(mask.shape[1] * .01))
    mask[:ry, :] = 0; mask[-ry:, :] = 0; mask[:, :rx] = 0; mask[:, -rx:] = 0
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    silhouette = np.zeros_like(mask)
    for contour in contours:
        cv2.drawContours(silhouette, [cv2.convexHull(contour)], -1, 255, cv2.FILLED)
    silhouette = cv2.morphologyEx(silhouette, cv2.MORPH_OPEN, np.ones((15, 15), np.uint8))
    contours, _ = cv2.findContours(silhouette, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    quads = []
    for contour in contours:
        if cv2.contourArea(contour) < work.shape[0] * work.shape[1] * .025:
            continue
        quads.append((_ordered_quad(cv2.boxPoints(cv2.minAreaRect(contour))) / scale).tolist())
    return sorted(quads, key=lambda q: (round(q[0][1] / 50), q[0][0]))


def analyze_table(image, quad):
    """Guess the move grid inside a table: rows, header lines, blocks, where the first move row starts."""
    view = cv2.warpPerspective(image, cv2.getPerspectiveTransform(np.float32(quad), np.float32([[0, 0], [599, 0], [599, 799], [0, 799]])), (600, 800))
    gray = cv2.cvtColor(view, cv2.COLOR_RGB2GRAY)
    ink = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 35, 15)
    horizontal = np.zeros_like(ink)
    for angle in (-3, -1.5, 0, 1.5, 3):
        rise = round(np.tan(np.deg2rad(angle)) * 64)
        kernel = np.zeros((abs(rise) + 1, 65), np.uint8)
        cv2.line(kernel, (0, max(0, -rise)), (64, max(0, rise)), 1, 1)
        horizontal |= cv2.morphologyEx(ink, cv2.MORPH_OPEN, kernel)
    horizontal = cv2.dilate(horizontal, np.ones((7, 1), np.uint8))
    projection = (horizontal[:, 12:-12] > 0).mean(axis=1)
    peaks = np.flatnonzero(projection > .5)
    groups = np.split(peaks, np.where(np.diff(peaks) > 3)[0] + 1) if len(peaks) else []
    lines = np.array([float(np.average(g, weights=projection[g])) for g in groups if len(g)])
    result = {'h_lines': (lines / 799).round(4).tolist(), 'rows': None, 'start_fraction': None,
              'header_separators': None, 'blocks': None, 'confidence': 0.0}
    best = None
    for start in lines[(lines > 25) & (lines < 300)]:
        for rows in range(10, 61):
            spacing = (799 - start) / rows
            if spacing < 8:
                break
            hits = sum(np.min(abs(lines - (start + spacing * i))) / spacing < .3 for i in range(rows + 1))
            quality = hits / (rows + 1)
            # Prefer the finest regular spacing that is fully supported: 10 rows also "fit" a 20-row table.
            if quality >= .92 and (best is None or rows > best[0] or (rows == best[0] and quality > best[2])):
                best = (rows, float(start), quality)
    if best:
        rows, start, quality = best
        result.update(rows=rows, start_fraction=round(start / 799, 4), confidence=round(quality, 2),
                      header_separators=int(((lines > 15) & (lines < start - 12)).sum()))
        vertical = cv2.dilate(cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((20, 1), np.uint8)), np.ones((1, 13), np.uint8))
        body = (vertical[int(start + (799 - start) / rows):740, :] > 0).mean(axis=0)
        mask = (body > .45).astype(np.uint8)
        count = int(cv2.connectedComponents(mask[None, :])[0] - 1) if mask.any() else 0
        # blocks x 3 columns need 3 x blocks + 1 vertical lines; a missing outer border leaves 3 x blocks.
        if count >= 3 and count % 3 in (0, 1):
            result['blocks'] = count // 3
    return result


def build_preset(spec, sample):
    """spec (all pixels are on the upright sample image):
        id, name, table[4][2], paper[4][2], rows, blocks, header_separators, start_fraction,
        template_box [x0,y0,x1,y1] | None, board_box [x0,y0,x1,y1], board_location, aspect?
    Returns (preset_dict, {asset_name: png_bytes}).
    """
    table = np.float32(spec['table'])
    units = to_table_units(table, spec['paper'])
    rows, blocks = int(spec['rows']), int(spec['blocks'])
    width_px, height_px = np.linalg.norm(table[1] - table[0]), np.linalg.norm(table[3] - table[0])
    aspect = float(width_px / height_px)
    params = {'vertical_padding_pct': 9.0, 'horizontal_padding_pct': 3.0,
              'move_start_fraction': round(float(spec['start_fraction']), 4),
              'header_separators': int(spec['header_separators']),
              'header_window': [round(max(0.02, spec['start_fraction'] - .03), 4), round(min(0.44, spec['start_fraction'] + .06), 4)],
              # Forms whose column-title row repeats the move columns' lines (No/White/Black) cannot be told apart from the
              # rows by line contrast; the regular row spacing is the evidence there.
              'header_contrast': 0.12 if int(spec['header_separators']) > 0 else -1.0,
              'aspect': [round(max(.4, aspect * .7), 3), round(min(2.5, aspect * 1.3), 3)],   # one sample is not the whole range of scans
              'paper_bounds': units.round(5).tolist()}
    assets, orientation = {}, {'method': 'header_layout', 'min_score': .62, 'tie_margin': .08}
    if spec.get('template_box'):
        x0, y0, x1, y1 = (int(round(v)) for v in spec['template_box'])
        if min(x1 - x0, y1 - y0) < MIN_TEMPLATE_PX:
            raise ValueError('The emblem rectangle is too small; draw it larger.')
        crop = sample[max(0, y0):y1, max(0, x0):x1]
        assets['template.png'] = cv2.imencode('.png', cv2.cvtColor(crop, cv2.COLOR_RGB2BGR))[1].tobytes()
        corners = to_table_units(table, [[x0, y0], [x1, y0], [x1, y1], [x0, y1]])
        lo, hi = corners.min(axis=0), corners.max(axis=0)
        pad = (hi - lo) * TEMPLATE_PAD
        search = [float(lo[0] - pad[0]), float(lo[1] - pad[1]), float(hi[0] + pad[0]), float(hi[1] + pad[1])]
        hsv = cv2.cvtColor(crop, cv2.COLOR_RGB2HSV)
        hue, sat, val = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
        red = float((((hue < 15) | (hue > 165)) & (sat > 70) & (val > 45)).mean())
        blue = float(((hue > 85) & (hue < 125) & (sat > 60) & (val > 60)).mean())
        colorful = red >= .02 and blue >= .02      # only when both colours are really there (as on the RCF knight)
        orientation = {'method': 'template', 'min_score': .5 if not colorful else .62, 'tie_margin': .08,
                       'templates': [{'asset': 'template.png', 'color_hint': 'red_blue' if colorful else 'any',
                                      'search_box': [round(v, 4) for v in search],
                                      'width_px': round(float(hi[0] - lo[0]) * 599, 2),
                                      'height_px': round(float(hi[1] - lo[1]) * 799, 2),
                                      'page_width_fraction': round((x1 - x0) / float(np.linalg.norm(np.float32(spec['paper'][1]) - np.float32(spec['paper'][0]))), 4)}]}
    # Board number box -> table units -> (header) canonical sheet coordinates.
    board_box = spec.get('board_box')
    if board_box is None:   # not drawn yet (early wizard steps): a nominal box that the later step replaces
        board_box = [table[0][0], table[0][1] - 0.15 * height_px, table[0][0] + 0.3 * width_px, table[0][1] - 0.05 * height_px]
    bx0, by0, bx1, by1 = board_box
    bcorners = to_table_units(table, [[bx0, by0], [bx1, by0], [bx1, by1], [bx0, by1]])
    blo, bhi = bcorners.min(axis=0), bcorners.max(axis=0)
    location = spec.get('board_location', 'header_region')
    if location == 'table_cell':
        box = [float(np.clip(v, 0, 1)) for v in (blo[0], blo[1], bhi[0], bhi[1])]
    else:
        profile = RCFProfile(paper_override=tuple(map(tuple, params['paper_bounds'])))
        t = profile.normalized_table
        canon = np.array([profile.width, profile.height], np.float32)
        lo = (t[0] + (t[2] - t[0]) * blo) / canon
        hi = (t[0] + (t[2] - t[0]) * bhi) / canon
        box = [float(np.clip(v, 0, 1)) for v in (lo[0], lo[1], hi[0], hi[1])]
    if box[2] - box[0] < 0.005 or box[3] - box[1] < 0.003:
        raise ValueError('The board number box is outside the sheet or too small. Draw it around where the number is written.')
    board = {'location': location, 'box': [round(v, 5) for v in box], 'ink': 'handwritten_digits', 'expected_range': [1, 999]}
    if location == 'table_cell':
        board['cell'] = {'description': 'drawn by hand'}
    data = {'schema_version': 1, 'id': spec['id'], 'name': spec['name'], 'engine': 'table', 'revision': 1, 'builtin': False,
            'page': {'sheets_per_page': int(spec.get('sheets_per_page', 2)), 'arrangement': spec.get('arrangement', 'side_by_side')},
            'canonical': {'width': 1000, 'height': 1400},
            'grid': {'total_moves': rows * blocks, 'continuation_first_move': rows * blocks + 1,
                     'blocks': [{'first_move': 1 + i * rows, 'rows': rows} for i in range(blocks)]},
            'orientation': orientation, 'board_number': board, 'engine_params': params,
            'match_signature': {}, 'notes': spec.get('notes', '')}
    return data, assets


def draft_preset(data, assets, directory):
    """Write assets into `directory` and return a loaded Preset, or raise ValueError listing problems."""
    from pathlib import Path
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    for name, blob in assets.items():
        (directory / name).write_bytes(blob)
    errors = validate_preset(data, directory)
    if errors:
        raise ValueError('; '.join(errors))
    return preset_from_dict(data, directory)


def orientation_scores(image, quad, preset_profile):
    """Template score for each way the table could be turned. The upright one should win clearly."""
    if preset_profile.template is None:
        return None
    quad = np.float32(quad)
    scores = []
    for turn in range(4):
        scores.append(round(template_score(image, np.roll(quad, -turn, axis=0).copy(), preset_profile.template), 3))
    return scores


def run_detection_on_pages(images, profile, grid):
    """Run production detection on sample pages; one record per sheet plus misses."""
    from .rcf_fullness import measure_rcf_rows
    out = []
    for number, image in images:
        try:
            result = detect_rcf(image, profile)
        except (ValueError, cv2.error) as exc:
            out.append({'page': number, 'error': str(exc), 'sheets': []})
            continue
        sheets = []
        for s in result.sheets:
            m = measure_rcf_rows(s.normalized, s.normalized_table, s.grid_start_fraction, header_verified=s.header_verified, grid_spec=grid)
            x0, y0, x1, y1 = s.board_bbox
            sheets.append({'rotation': int(s.rotation_clockwise), 'signal': s.orientation_signal, 'header_verified': bool(s.header_verified),
                           'status': m['status'], 'filled': len(m['filled_moves']), 'total_moves': m['total_moves'],
                           'looks_full': bool(m['looks_full']), 'normalized': s.normalized, 'board': s.normalized[y0:y1, x0:x1]})
        out.append({'page': number, 'sheets': sheets, 'candidates_rejected': len(result.rejected), 'warnings': result.warnings})
    return out


def combine_board_finds(cell, spot):
    """Put the printed-box finder and the written-number finder together (see board_reader.find_cell, find_spot).

    Both found the same place: it is sure. They point at different places: not sure, the printed box is shown.
    Only one found something: its answer stands, but a place found only from written numbers is never called sure
    (on held-out ASCC PDFs it found the wrong place in 3 of 3). Returns the find with 'method' and 'agree', or None.
    """
    from .board_reader.find_spot import same_place
    if cell and spot and same_place(cell['box'], spot['box']):
        return {**cell, 'sure': True, 'method': 'both', 'agree': True, 'spot_values': spot['values']}
    if cell and spot and spot['sure'] and (cell['sure'] or spot['score'] >= cell['score']):
        if cell['sure']:
            return {**cell, 'sure': False, 'method': 'box', 'agree': False, 'spot_values': spot['values']}
        return {**spot, 'sure': False, 'method': 'written', 'agree': False}
    if cell and (cell['sure'] or not spot or cell['score'] >= spot['score']):
        return {**cell, 'method': 'box', 'agree': None}
    if spot:
        return {**spot, 'sure': False, 'method': 'written', 'agree': None}
    return None


def find_board_box(images, profile, spec):
    """Find the board-number box by itself on the sheets of some pages.

    Two finders run: one reads every printed box above the moves (board_reader.find_cell), the other reads every
    handwritten number there, box or no box (board_reader.find_spot). See combine_board_finds. Returns
    {'found': False, 'sheets': n} when nothing fits; otherwise the answer with the box in pixels of the upright sample
    image (as a drawn box) and where it is (header or table).
    """
    from .board_reader.find_cell import MIN_SHEETS, find_board_cell
    from .board_reader.find_spot import find_board_spot
    grays = []
    for _, image in images:
        try:
            result = detect_rcf(image, profile)
        except (ValueError, cv2.error):
            continue
        grays.extend(cv2.cvtColor(s.normalized, cv2.COLOR_RGB2GRAY) for s in result.sheets)
    table = np.float32(profile.normalized_table)
    first_row = float(table[0][1] + (table[3][1] - table[0][1]) * float(spec['start_fraction']))
    found = None
    if len(grays) >= MIN_SHEETS:
        found = combine_board_finds(find_board_cell(grays, first_row), find_board_spot(grays, first_row))
    if found is None:
        return {'found': False, 'sheets': len(grays)}
    x0, y0, x1, y1 = found['box']
    units = (np.float32([[x0, y0], [x1, y1]]) - table[0]) / (table[2] - table[0])     # canonical sheet -> table units
    corners = cv2.perspectiveTransform(units.reshape(-1, 1, 2), _homography(spec['table'])).reshape(-1, 2)
    inside = bool(units.min() >= -0.01 and units.max() <= 1.01)
    found.pop('boxes', None)
    return {**found, 'found': True, 'location': 'table_cell' if inside else 'header_region',
            'box': [float(min(corners[:, 0])), float(min(corners[:, 1])), float(max(corners[:, 0])), float(max(corners[:, 1]))]}
