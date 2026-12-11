"""Move-row ink measurements, never move OCR or automatic game decisions."""

import argparse
from copy import deepcopy
import json
from pathlib import Path

import cv2
import numpy as np


NEARLY_EMPTY_MAX_MOVE = 5  # a sheet whose last written move is this or lower is nearly empty


def measure_rows(rgb):
    """Measure the confirmed 3-column × 20-row form at normalized resolution.

    Thick grid-top/bottom anchors are found within form-specific search bands.
    Weak anchors abstain. Densities are heuristics, not confidence scores.
    """
    if rgb.shape != (1400, 1000, 3) or rgb.dtype != np.uint8:
        raise ValueError('Expected a 1000 × 1400 uint8 RGB normalized sheet.')
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    # Assessed on each normalized sheet, never on a multi-sheet page average.
    focus = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    ink = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                               cv2.THRESH_BINARY_INV, 41, 15)
    ink[gray > 210] = 0
    horizontal = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((1, 80), np.uint8))
    projection = (horizontal > 0).mean(axis=1)

    def anchor(lo, hi):
        peak = lo + int(np.argmax(projection[lo:hi]))
        band = np.arange(max(lo, peak - 5), min(hi, peak + 6))
        weights = projection[band]
        return int(round(float(np.average(band, weights=weights)))) if weights.sum() else peak, float(projection[peak])

    top, top_strength = anchor(280, 340)
    bottom, bottom_strength = anchor(1290, 1360)
    result = {'status': 'measured', 'focus_variance': round(focus, 3),
              'low_quality': focus < 35, 'grid_top': top, 'grid_bottom': bottom,
              'anchor_strengths': [top_strength, bottom_strength],
              'density_threshold': 0.012, 'rows': [], 'looks_full': False,
              'looks_nearly_empty': False, 'filled_moves': []}
    if min(top_strength, bottom_strength) < 0.25:
        result['status'] = 'grid_uncertain'
        return result
    vertical = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((55, 1), np.uint8))
    lines = cv2.dilate(cv2.bitwise_or(horizontal, vertical), np.ones((3, 3), np.uint8))
    writing = cv2.bitwise_and(ink, cv2.bitwise_not(lines))
    # Suppress isolated scan specks, while retaining small handwriting components.
    count, labels, stats, _ = cv2.connectedComponentsWithStats(writing, 8)
    keep = np.zeros(count, dtype=np.uint8)
    for i in range(1, count):
        if stats[i, cv2.CC_STAT_AREA] >= 8 and stats[i, cv2.CC_STAT_HEIGHT] >= 3:
            keep[i] = 1
    writing = keep[labels]
    edges = np.linspace(top, bottom, 21)
    for column in range(3):
        # Number gutters excluded; generous margins avoid residual slanted borders.
        x0 = round(column * 1000 / 3 + 50)
        x1 = round((column + 1) * 1000 / 3 - 8)
        for row in range(20):
            y0, y1 = round(edges[row] + 7), round(edges[row + 1] - 7)
            density = float(writing[y0:y1, x0:x1].mean())
            move = column * 20 + row + 1
            filled = density >= result['density_threshold']
            result['rows'].append({'move': move, 'bbox': [x0, y0, x1, y1],
                                   'density': round(density, 6), 'filled': filled})
            if filled:
                result['filled_moves'].append(move)
    # A mark in the last row alone is insufficient: all sixty rows need writing.
    result['looks_full'] = len(result['filled_moves']) == 60
    result['missing_moves'] = [move for move in range(1,61) if move not in result['filled_moves']]
    result['measurement_version'] = 2
    result['looks_nearly_empty'] = all(move <= NEARLY_EMPTY_MAX_MOVE for move in result['filled_moves'])
    return result


def total_moves_of(measurement):
    """Moves on a full sheet for this measurement; older results are 60-move sheets."""
    return measurement.get('total_moves', 60)


def adjacent_in_review(report, left, right):
    if left['source_index'] != right['source_index']:
        return False
    start, end = left['page_number'], right['page_number']
    excluded = {p['page_number'] for p in report['pages']
                if p['source_index'] == left['source_index'] and p.get('excluded_non_game')}
    return end >= start and all(n in excluded for n in range(start + 1, end))


def paired_page_continuations(sheets):
    """Return full-sheet identities supported by their shorter page partner."""
    pages = {}
    for sheet in sheets:
        pages.setdefault((sheet['source_index'], sheet['page_number']), []).append(sheet)
    result = set()
    for pair in pages.values():
        if len(pair) != 2:
            continue
        measurements = [s.get('fullness', {}) for s in pair]
        if any(s.get('placeholder') or s.get('quality') == 'low_quality' or
               m.get('status') not in {'measured', 'human_reviewed'} or m.get('low_quality') or
               not m.get('filled_moves') or 'Header layout uncertain' in s.get('review_reasons', [])
               for s, m in zip(pair, measurements)):
            continue
        for index in (0, 1):
            full, shorter = measurements[index], measurements[1-index]
            total = total_moves_of(full)
            if set(range(1,total+1)) <= set(full['filled_moves']) and max(shorter['filled_moves']) < total:
                result.add((pair[index]['source_index'], pair[index]['page_number'], pair[index]['sheet_index']))
    return result


def paired_page_continuation_links(sheets):
    """Link the shorter sheet to the full sheet beside it on the same page."""
    full = paired_page_continuations(sheets)
    return {(s['source_index'], s['page_number'], s['sheet_index']): parent
            for parent in full for s in sheets
            if (s['source_index'], s['page_number']) == parent[:2]
            and s['sheet_index'] != parent[2]}


def equal_move_page_sheets(sheets):
    """Matching non-final move counts settle markings, without guessing ownership."""
    pages = {}
    for sheet in sheets:
        pages.setdefault((sheet['source_index'], sheet['page_number']), []).append(sheet)
    result = set()
    for pair in pages.values():
        if len(pair) != 2:
            continue
        values = [s.get('fullness', {}) for s in pair]
        if any(s.get('placeholder') or s.get('quality') == 'low_quality' or
               v.get('status') not in {'measured', 'human_reviewed'} or v.get('low_quality') or
               not v.get('filled_moves') for s, v in zip(pair, values)):
            continue
        last = [max(v['filled_moves']) for v in values]
        # Nearly empty pairs are confirmed by the user, never settled silently.
        if last[0] == last[1] and NEARLY_EMPTY_MAX_MOVE < last[0] < total_moves_of(values[0]):
            result.update((s['source_index'], s['page_number'], s['sheet_index']) for s in pair)
    return result


def surrounded_nonfull_page_sheets(sheets):
    """A reliably short two-sheet page right after another one stands alone.

    The previous page has no full sheet to continue from, and this page has no
    full sheet to continue onto the next, so the next page does not matter.
    """
    pages = {}
    for sheet in sheets:
        pages.setdefault((sheet['source_index'], sheet['page_number']), []).append(sheet)
    short_pages = set()
    for key, pair in pages.items():
        if len(pair) != 2:
            continue
        if all(not s.get('placeholder') and s.get('quality') != 'low_quality' and
               s.get('fullness', {}).get('status') in {'measured', 'human_reviewed'} and
               not s['fullness'].get('low_quality') and s['fullness'].get('filled_moves') and
               max(s['fullness']['filled_moves']) < total_moves_of(s['fullness']) for s in pair):
            short_pages.add(key)
    return {(source, page, s['sheet_index']) for source, page in short_pages
            if (source, page-1) in short_pages
            for s in pages[source, page]}


def review_prompts(report):
    """Apply sequence context without merging pages or assigning absence/boards."""
    sheets = report['sheets']
    automatic = paired_page_continuations(sheets) | equal_move_page_sheets(sheets)
    prompts = []
    pages_with_gaps = {(p['source_index'], p['page_number']) for p in report['pages'] if p['warnings']}
    incomplete = report['status'] in {'running', 'cancelled', 'failed'} or bool(report['errors'])
    for i, sheet in enumerate(sheets):
        if sheet.get('placeholder'):
            continue
        value = sheet['fullness']
        if value.get('analysis_pending'):
            continue
        previous = sheets[i - 1] if i and sheets[i - 1]['source_index'] == sheet['source_index'] else None
        following = sheets[i + 1] if i + 1 < len(sheets) and sheets[i + 1]['source_index'] == sheet['source_index'] else None
        common = {'sequence': sheet['sequence'], 'confirmed': False}
        if value['status'] not in {'measured', 'human_reviewed'} or (value.get('low_quality') and value['status'] != 'human_reviewed'):
            prompts.append({**common, 'kind': 'grid_uncertain'})
        elif value['looks_full'] or (sheet.get('quality') == 'low_quality' and following is not None):
            if (sheet['source_index'], sheet['page_number'], sheet.get('sheet_index')) in automatic:
                continue
            # Page review explicitly reserves independent board slots here.
            if following and following.get('placeholder') and following.get('quality') == 'low_quality':
                continue
            # Never present a distant detected sheet across a missed page as its neighbor.
            adjacent = (following is not None and adjacent_in_review(report, sheet, following)
                        and (sheet['source_index'], sheet['page_number']) not in pages_with_gaps
                        and (following['source_index'], following['page_number']) not in pages_with_gaps)
            prompts.append({**common, 'kind': 'possible_continuation',
                            'next_sequence': following['sequence'] if adjacent else None,
                            'context': 'compare_next_sheet' if adjacent else 'source_end' if following is None else 'missing_or_uncertain_neighbor'})
        elif value['looks_nearly_empty']:
            # Unmerged single-sheet candidates only. A preceding full/uncertain sheet
            # may belong to the same game; defer absence until continuation review.
            uncertain_previous = previous and (previous['fullness']['looks_full'] or previous['fullness']['status'] != 'measured')
            gap = (sheet['source_index'], sheet['page_number']) in pages_with_gaps
            if previous:
                gap |= ((previous['source_index'], previous['page_number']) in pages_with_gaps
                        or sheet['page_number'] - previous['page_number'] > 1)
            kind = 'nearly_empty_deferred' if incomplete or gap or uncertain_previous else 'possible_absence_or_early_end'
            prompts.append({**common, 'kind': kind})
    return prompts


def annotated(rgb, measurement):
    output = rgb.copy()
    for row in measurement['rows']:
        x0, y0, x1, y1 = row['bbox']
        color = (220, 60, 20) if row['filled'] else (0, 150, 180)
        cv2.rectangle(output, (x0, y0), (x1, y1), color, 2)
    return output


def analyze_run(run, output):
    """Review existing real crops without re-rendering or altering Step 2 files."""
    run, output = Path(run), Path(output)
    report = deepcopy(json.loads((run / 'run.json').read_text(encoding='utf-8')))
    output.mkdir(parents=True, exist_ok=False)
    for sheet in report['sheets']:
        if sheet.get('placeholder'):
            continue
        path = (run / sheet['normalized']).resolve()
        if not path.is_relative_to(run.resolve()):
            raise ValueError('Normalized image path is outside the detection run.')
        bgr = cv2.imread(str(path))
        if bgr is None:
            raise ValueError(f'Cannot read {path}')
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        if sheet.get('form_format') == 'rcf':
            from .rcf_fullness import measure_rcf_rows
            from .presets import preset_for_format
            sheet['fullness'] = measure_rcf_rows(rgb, sheet['normalized_table'], sheet['grid_start_fraction'], header_verified=sheet.get('header_verified', False),
                                                 grid_spec=preset_for_format(sheet.get('preset_id') or 'rcf').grid)
        else:
            sheet['fullness'] = measure_rows(rgb)
    report['fullness_analysis_pending'] = False
    if any(s.get('form_format') == 'rcf' for s in report['sheets']):
        from dataclasses import asdict
        from .rcf_fullness import RCFFullnessConfig
        report['rcf_fullness_config'] = asdict(RCFFullnessConfig())
    report['fullness_prompts'] = review_prompts(report)
    report['detection_status'] = report['status']
    if report['status'] == 'complete' and report['fullness_prompts']:
        report['status'] = 'needs_review'
    report['stage'] = 3
    flagged = {p['sequence'] for p in report['fullness_prompts']}
    for sheet in report['sheets']:
        if sheet.get('placeholder'):
            continue
        if sheet['sequence'] in flagged or sheet['sequence'] == 1:
            bgr = cv2.imread(str(run / sheet['normalized']))
            preview = annotated(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB), sheet['fullness'])
            cv2.imwrite(str(output / f"sheet_{sheet['sequence']:04d}.png"), cv2.cvtColor(preview, cv2.COLOR_RGB2BGR))
    (output / 'fullness.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = analyze_run(args.run, args.output)
    from collections import Counter
    print(json.dumps({'sheets': len(report['sheets']), 'prompts': dict(Counter(p['kind'] for p in report['fullness_prompts']))}, indent=2))


if __name__ == '__main__':
    main()
