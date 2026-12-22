"""The board number read from each sheet's board-number cell, and how it compares with the board the app expects.

The reading never changes a board number by itself. It is shown next to the expected number, and a sheet whose
reading is unsure, missing or different from the expected number goes to the review until the person confirms the
board. Readings are kept in board_readings.json in the run folder and read again only when a sheet's crop or
board-number area changes, or when the reader itself changes.
"""
import hashlib
import json
import threading
from pathlib import Path

import cv2
import numpy as np

from .board_reader import board
from .board_reader.board_cell import printed_marks

CACHE = 'board_readings.json'
READER_VERSION = 2   # change this when the cleaning of a cell changes, so old readings are made again
BIG_AREA = (500, 120)   # px: a board area this wide or high is not a box (the number is written somewhere above the
                        # table, as on the Russian federation form): it is not read, because reading such areas
                        # failed on held-out ASCC PDFs (board_reader.find_spot). Such sheets get no reading.
NEEDS_REVIEW = frozenset({'differs', 'unsure', 'unread'})
_model_ids = {}
_lock = threading.Lock()


def model_id():
    """Readings depend on the network file and on the cleaning code."""
    path = board.MODEL
    if path not in _model_ids:
        _model_ids[path] = f"{READER_VERSION}:{hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]}"
    return _model_ids[path]


def board_cell(model, sheet):
    """The board-number cell of a sheet in RGB, exactly as the board-number view shows it, or None."""
    canonical = model.sheet_image(sheet, cache_key=json.dumps([sheet['id'], sheet.get('corners'), sheet.get('edited')]))
    x0, y0, x1, y1 = (int(v) for v in sheet['board_bbox'])
    cell = canonical[max(0, y0):y1, max(0, x0):x1]
    if cell.size == 0:
        return None
    if cell.mean() > 250 and cell.std() < 3:
        from .filled_headers import recover_blank_board_cell
        box = recover_blank_board_cell(canonical, sheet['board_bbox']) if sheet.get('form_format') == 'rcf' else None
        if box is None:
            return None
        x0, y0, x1, y1 = box
        cell = canonical[y0:y1, x0:x1]
    return cell


def fingerprint(sheet):
    return hashlib.sha256(json.dumps([sheet.get('corners'), sheet.get('edited'), sheet.get('board_bbox'),
                                      sheet.get('normalized')], default=str).encode()).hexdigest()[:16]


def _group(model, sheet):
    """Sheets whose cells share their printed marks: same PDF and same sheet type."""
    page = model.pages[sheet['page']]
    return f"{page.get('source_pdf')}|{page.get('preset_id') or sheet.get('form_format')}"


def _load(path):
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if data.get('model') == model_id() else {'model': model_id(), 'sheets': {}}
    except (OSError, ValueError):
        return {'model': model_id(), 'sheets': {}}


def readings(model):
    """{sheet id: BoardReading} for every real sheet of the run; new or changed sheets are read now."""
    path = Path(model.directory) / CACHE
    with _lock:
        data = _load(path)
    stored = data['sheets']
    sheets = [s for s in model.state['sheets'].values() if not s.get('empty') and s.get('board_bbox')]
    missing = {s['id'] for s in sheets if stored.get(s['id'], {}).get('key') != fingerprint(s)}
    lost = set()
    if missing:
        groups = {}
        for sheet in sheets:
            groups.setdefault(_group(model, sheet), []).append(sheet)
        cells = {}
        for name in dict.fromkeys(_group(model, s) for s in sheets if s['id'] in missing):
            for sheet in groups[name]:
                try:
                    cell = board_cell(model, sheet)
                except OSError:      # the scanned PDF was moved or deleted: read it once it is back
                    lost.add(sheet['id'])
                    continue
                cells[sheet['id']] = None if cell is None else cv2.cvtColor(cell, cv2.COLOR_RGB2GRAY).astype(np.float32)
            grays = [cells[s['id']] for s in groups[name] if cells.get(s['id']) is not None]
            if grays and (grays[0].shape[1] >= BIG_AREA[0] or grays[0].shape[0] >= BIG_AREA[1]):
                lost.update(s['id'] for s in groups[name])   # not a box: nothing is read (see BIG_AREA)
                continue
            marks = printed_marks(grays)
            for sheet in groups[name]:
                if sheet['id'] in missing and sheet['id'] not in lost:
                    gray = cells[sheet['id']]
                    found = board.read_board(gray, marks) if gray is not None else board.BoardReading('', None, 0.0)
                    stored[sheet['id']] = {'key': fingerprint(sheet), 'text': found.text, 'value': found.value,
                                           'confidence': found.confidence}
        with _lock:
            pending = path.with_name(CACHE + '.tmp')
            pending.write_text(json.dumps(data, indent=1), encoding='utf-8')
            pending.replace(path)
    return {s['id']: board.BoardReading(stored[s['id']]['text'], stored[s['id']]['value'], stored[s['id']]['confidence'])
            for s in sheets if s['id'] in stored and s['id'] not in lost}


def check(reading, expected, confirmed=False):
    """How the reading compares with the board the app expects for the sheet.

    confirmed    the person confirmed the board number: nothing to check
    no_expected  the app expects no board here yet (no pairings), so the reading is only shown
    agrees       the reader is sure and read the expected number
    differs      the reader is sure and read another number
    unsure       the reader found a number but is not sure of it
    unread       no number was found in the cell (empty, cut off, or not digits)
    """
    if confirmed:
        return 'confirmed'
    if expected is None:
        return 'no_expected'
    if reading is None or reading.value is None:
        return 'unread'
    if not reading.sure:
        return 'unsure'
    return 'agrees' if reading.value == expected else 'differs'


def add_readings(model, overview):
    """Put the reading and its check next to each sheet's expected board in a board overview (see board_guess)."""
    found = readings(model)
    entries = overview.setdefault('sheets', {})
    for identity, reading in found.items():
        sheet = model.state['sheets'][identity]
        entry = entries.setdefault(identity, {
            'board': None, 'status': None,
            'confirmed': sheet.get('board_pin') is not None and sheet.get('board_pin_source') == 'confirmed'})
        entry['reading'] = reading.public()
        entry['check'] = check(reading, entry.get('board'), entry.get('confirmed', False))
    return overview
