"""Confidence and reasons for the automatic page-level decisions.

A sheet's confidence is how far its row-ink densities sit from the filled/empty
threshold: 1.0 when every row is clearly one or the other, near 0 when a row is
borderline. A rule's confidence is the lowest confidence among the sheets it relied on.
"""

AUTO_MIN_CONFIDENCE = 0.25   # below this an automatic rule is not applied; the sheet goes to review
NEARLY_FULL_MISSING = 3   # a sheet with at most this many unmarked rows, ending at the last rows, may continue
MARGIN_FOR_FULL_CONFIDENCE = 1.0  # a row whose density differs from the threshold by 100% of it is certain


def continuation_review_reason(fullness):
    """Only a sheet filled down to the last row can continue on another sheet.
    A grid that could not be measured says nothing about fullness, so it is not flagged here."""
    if fullness.get('status') != 'measured' or fullness.get('low_quality'):
        return None
    total = fullness.get('total_moves', 60)
    filled = fullness.get('filled_moves') or [0]
    # The last row must be marked, and the sheet nearly full: one stray mark in row 60 of a half-empty sheet is not a full sheet.
    if total in filled and len(set(filled)) >= total - NEARLY_FULL_MISSING:
        return 'The last row is filled. Check whether this game continues on another sheet.'
    return None

RULE_TEXT = {
    'paired_page_move_gap': 'One sheet is full through the last move and its partner on the same page ends earlier, '
                            'so the shorter sheet continues the full one.',
    'equal_page_moves': 'Both sheets on the page end at the same move before the last, so neither continues.',
    'three_nonfull_pages': 'This page and the previous page both have only short sheets, so this page is its own board.',
}


def sheet_confidence(fullness):
    """0..1. Unmeasured sheets are 0; measurements without row densities are trusted (1.0)."""
    if not fullness or fullness.get('status') not in {'measured', 'human_reviewed'} or fullness.get('low_quality'):
        return 0.0
    if fullness.get('status') == 'human_reviewed':
        return 1.0
    threshold = fullness.get('density_threshold')
    rows = fullness.get('rows') or []
    if not threshold or not rows:
        return 1.0
    margin = min(abs(r['density'] - threshold) / threshold for r in rows)
    return round(min(1.0, margin / MARGIN_FOR_FULL_CONFIDENCE), 3)


def rule_confidence(report_sheets, keys):
    """Lowest sheet confidence among report sheets whose (source, page, sheet_index) is in `keys`."""
    values = [sheet_confidence(s.get('fullness')) for s in report_sheets
              if (s['source_index'], s['page_number'], s.get('sheet_index')) in keys]
    return min(values) if values else 0.0


def page_keys(report_sheets, source, pages):
    return {(s['source_index'], s['page_number'], s.get('sheet_index')) for s in report_sheets
            if s['source_index'] == source and s['page_number'] in pages}


def describe(rule, confidence):
    return {'rule': rule, 'confidence': confidence, 'reasons': [RULE_TEXT[rule]]}


def summarize(sheets, threshold=0.9):
    """Counts for the review header: how many sheets were decided automatically and how surely."""
    auto = [s for s in sheets if s.get('automatic_rule')]
    sure = [s for s in auto if s.get('automatic_confidence', 0) >= threshold]
    return {'automatic': len(auto), 'confident': len(sure), 'less_certain': len(auto) - len(sure),
            'by_rule': {rule: sum(1 for s in auto if s['automatic_rule'] == rule) for rule in RULE_TEXT}}
