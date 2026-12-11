"""Guessed board numbers for every sheet, and how many of the expected boards each PDF has.

The guess uses the pairing list's boards in order. A PDF whose first board the person has not confirmed yet is
assumed to start at the pairing list's first board, counting up; that assumption is used for the guess only and
never stored. Confirmed numbers and decisions (continuation, single, board numbers typed in) change the guess.
"""
from pathlib import Path


def sequential_numbers(sheets, numbers):
    """{sheet id: board number} counting through `numbers` in the order of `sheets` (empty placeholders hold their place)."""
    result = {}
    if not numbers:
        return result
    position, step, filled = 0, 1, 0                   # filled: sheets on the current board that are not extra sheets
    index = {n: i for i, n in enumerate(numbers)}
    previous_continues = False
    for sheet in sheets:
        anchor = sheet.get('pdf_board_check')
        pinned = sheet.get('board_pin') if sheet.get('board_pin') is not None else sheet.get('board_override')
        target = None
        if anchor and anchor.get('source') != 'suggested' and anchor.get('board') in index:
            target = index[anchor['board']]
            step = -1 if anchor.get('direction') == 'descending' else 1
        elif pinned in index:
            target = index[pinned]
        if target is not None and not (target == position and filled and not anchor):
            position, filled = target, 0
        single = bool(sheet.get('single_board') or (sheet.get('single') and sheet.get('automatic_single'))) and not sheet.get('empty')   # marked by the person or found by the app
        if not previous_continues:
            if filled >= 2 or (single and filled):
                position, filled = position + step, 0
            filled = 2 if single else filled + 1
        result[sheet['id']] = numbers[position] if 0 <= position < len(numbers) else None
        previous_continues = bool(sheet.get('continuation')) and not sheet.get('empty')
    return result


def board_overview(model, pairings):
    from .pdf_board_order import first_sheets
    model.set_pairings(pairings)
    assumed = []
    try:
        for (scope, _source), sheet in first_sheets(model).items():
            boards = pairings.get(scope)
            if boards and not sheet.get('pdf_board_check'):
                sheet['pdf_board_check'] = {'board': boards[0]['board'], 'direction': 'ascending', 'source': 'suggested'}
                assumed.append(sheet)
        sheets, scopes = {}, []
        for scope, keys in model.groups().items():
            if not model.is_rcf_scope(scope) or not pairings.get(scope):
                continue
            mapping = model.board_map(scope)
            grouping = model.board_group_result(scope)
            sheet_pdf = {}
            for key in keys:
                source = model.pages[key]['source_pdf']
                for sheet in model.sheets_on(key):
                    entry = mapping.get(sheet['id'], {})
                    board = entry.get('board')
                    confirmed = sheet.get('board_pin') is not None and sheet.get('board_pin_source') == 'confirmed'
                    sheets[sheet['id']] = {'board': board, 'confirmed': confirmed, 'status': entry.get('status')}
                    sheet_pdf[sheet['id']] = source
            # The number shown is the plain reading of the pile: two sheets to a board, a sheet marked "continuation" is
            # followed by its extra sheet on the same board, a sheet marked "single" is a board of its own. Numbers the
            # person confirmed (a board number typed in, where a PDF starts) are respected and counting carries on from them.
            numbers = [b['board'] for b in pairings[scope]]
            for sheet_id, number in sequential_numbers(model.ordered_sheets(scope), numbers).items():
                entry = sheets.get(sheet_id)
                if entry is not None and not entry['confirmed']:
                    entry['board'] = number
                    entry['status'] = 'guess'
            by_pdf = {}
            for sheet_id, source in sheet_pdf.items():
                if sheets[sheet_id]['board'] is not None:
                    by_pdf.setdefault(source, set()).add(sheets[sheet_id]['board'])
            expected = len(pairings[scope])
            for source in dict.fromkeys(model.pages[k]['source_pdf'] for k in keys):
                scopes.append({'category': scope[0], 'round': scope[1], 'pdf': Path(source).name, 'source': source,
                               'expected': expected, 'detected': len(by_pdf.get(source, ())), 'grouping': grouping['status']})
        return {'available': True, 'scopes': scopes, 'sheets': sheets}
    finally:
        for sheet in assumed:
            sheet.pop('pdf_board_check', None)
