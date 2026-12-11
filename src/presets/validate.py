"""Semantic validation. Returns a list of human-readable problems (empty = valid)."""
import re
from .models import ENGINES, SCHEMA_VERSION

ID = re.compile(r'^[a-z0-9][a-z0-9-]{1,40}$')
METHODS = ('template', 'header_layout', 'table_asymmetry', 'text_anchor', 'manual_only')


def _box_ok(box):
    return (isinstance(box, (list, tuple)) and len(box) == 4 and all(isinstance(v, (int, float)) for v in box)
            and 0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1)


def validate_preset(data, directory=None):
    errors = []
    if not isinstance(data, dict):
        return ['Preset must be a JSON object.']
    if data.get('schema_version') != SCHEMA_VERSION:
        errors.append(f'Unsupported schema_version (need {SCHEMA_VERSION}).')
    if not ID.match(str(data.get('id', ''))):
        errors.append('id must be 2-41 characters: lowercase letters, digits, hyphens.')
    if not str(data.get('name', '')).strip():
        errors.append('name is required.')
    if data.get('engine') not in ENGINES:
        errors.append(f'engine must be one of {ENGINES}.')
    if not isinstance(data.get('revision'), int) or data['revision'] < 1:
        errors.append('revision must be a positive integer.')
    size = data.get('canonical') or {}
    if not all(isinstance(size.get(k), int) and size[k] >= 100 for k in ('width', 'height')):
        errors.append('canonical width/height must be integers >= 100.')
    grid = data.get('grid') or {}
    blocks = grid.get('blocks')
    if not isinstance(blocks, list) or not 1 <= len(blocks) <= 6:
        errors.append('grid.blocks must list 1 to 6 blocks.')
    else:
        rows = {b.get('rows') for b in blocks}
        if len(rows) != 1 or not all(isinstance(r, int) and 10 <= r <= 60 for r in rows):
            errors.append('every block needs the same number of rows, between 10 and 60.')
        else:
            per_block = next(iter(rows))
            for i, b in enumerate(blocks):
                if b.get('first_move') != 1 + i * per_block:
                    errors.append(f'block {i + 1} must start at move {1 + i * per_block}.')
            total = len(blocks) * per_block
            if grid.get('total_moves', total) != total:
                errors.append(f"grid.total_moves is {grid['total_moves']} but blocks give {total}.")
            if grid.get('continuation_first_move', total + 1) != total + 1:
                errors.append(f'continuation_first_move must be {total + 1}.')
    board = data.get('board_number') or {}
    if board.get('location') not in ('table_cell', 'header_region'):
        errors.append('board_number.location must be table_cell or header_region.')
    if not _box_ok(board.get('box')):
        errors.append('board_number.box must be [x0,y0,x1,y1] inside 0..1.')
    if board.get('location') == 'table_cell' and not isinstance(board.get('cell'), dict):
        errors.append('board_number.cell is required when the number is inside the table.')
    rng = board.get('expected_range', [1, 999])
    if not (isinstance(rng, list) and len(rng) == 2 and 1 <= rng[0] <= rng[1]):
        errors.append('board_number.expected_range must be [low, high].')
    orient = data.get('orientation') or {}
    if orient.get('method') not in METHODS:
        errors.append(f'orientation.method must be one of {METHODS}.')
    if orient.get('method') == 'template':
        templates = orient.get('templates') or []
        if not templates:
            errors.append('orientation.method=template needs at least one template.')
        for t in templates:
            if directory is not None and not (directory / str(t.get('asset', ''))).is_file():
                errors.append(f"orientation template file missing: {t.get('asset')}")
    if not 0 < orient.get('min_score', 0.5) < 1:
        errors.append('orientation.min_score must be between 0 and 1.')
    return errors
