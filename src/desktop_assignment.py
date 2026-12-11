"""Positional assignment of the native review's ordered player packets."""
from copy import deepcopy
import hashlib
import json
from .pdf_board_order import packet_rows


def plan_assignment(model, pairings, *, allow_partial=False):
    if getattr(model,'_read_snapshot',None) is None:
        with model.read_snapshot():
            return plan_assignment(model,pairings,allow_partial=allow_partial)
    if hasattr(model,'set_pairings'):model.set_pairings(pairings)
    issues = list(model.blockers())
    scopes = model.groups()
    excluded=getattr(model,'excluded_scopes',lambda:set())()
    checks, assignments, order_checks = [], [], {}
    for scope in sorted((set(scopes) | set(pairings))-excluded):
        category, number = scope
        rcf=scope in scopes and getattr(model,'is_rcf_scope',lambda s:False)(scope)
        packets = (model.assignment_packets(scope) if rcf else model.packets(scope)) if scope in scopes else []
        unresolved={i for i,p in enumerate(packets) if rcf and model.packet_ownership_unresolved(scope,p)}
        weights={i:2 if i in unresolved or p[0].get('single_board') else 1 for i,p in enumerate(packets)}
        slots_found=sum(weights.values())
        empty_slots=[sum(s['empty'] for s in p) if i in unresolved else int(p[0]['empty']) for i,p in enumerate(packets)]
        single_boards=sum(bool(p[0].get('single_board')) for p in packets)
        boards = pairings.get(scope, [])
        expected = len(boards) * 2
        checks.append(dict(category=category, round=number, boards=len(boards),
                           packets=slots_found, expected=expected,
                           empty=sum(empty_slots),
                           physical_packets=slots_found-sum(empty_slots)-single_boards,
                           expected_sheets=max(0, expected-sum(empty_slots)-single_boards)))
        if scope not in pairings:
            issues.append(f'{category} R{number}: missing pairing list')
        elif scope not in scopes:
            issues.append(f'{category} R{number}: pairing list has no selected PDFs')
        elif slots_found != expected:
            issues.append(f'{category} R{number}: player packets found {slots_found} / expected {expected}; '
                          f'pairing boards: {len(boards)}')
        rows, order_issues = packet_rows(model, scope, boards)
        order_checks[scope]=order_issues
        issues.extend(order_issues)
        checks[-1]['board_inventory']=[dict(board=b['board'],player_packets=sum(weights[i] for i,row in rows.items() if row['board']==b['board']),
            sheets=sum(len(packets[i]) for i,row in rows.items() if row['board']==b['board']),
            continuations=sum(max(0,len(packets[i])-(2 if i in unresolved else 1)) for i,row in rows.items() if row['board']==b['board'])) for b in boards]
        slots = {}
        for index, packet in enumerate(packets):
            if index not in rows:
                continue
            pairing = rows[index]
            slots[pairing['board']] = slots.get(pairing['board'], 0) + 1
            assignments.append(dict(category=category, round=number, **pairing,
                packet_index=slots[pairing['board']], sheet_ids=[sheet['id'] for sheet in packet if index not in unresolved or not sheet['empty']],
                empty=all(s['empty'] for s in packet) if rcf else packet[0]['empty'], **({'unresolved_ownership':True,'ownership_label':'Unresolved continuation ownership'} if index in unresolved else {}), **({'board_width':3, 'rcf_filename':True} if packet[0].get('form_format')=='rcf' else {})))
    if not scopes:
        issues.append('No reviewed pages are available')
    payload = dict(source=model.fingerprint, state=model.state,
                   pairings=[dict(category=c, round=r, boards=b) for (c, r), b in sorted(pairings.items())])
    signature = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()
    if allow_partial:
        assignments=_ready_assignments(model,pairings,assignments,excluded,order_checks)
        ready={(a['category'],a['round'],a['board']) for a in assignments}
        skipped=[dict(category=c,round=r,board=b['board'],reason='Sheet review, numbering, or board coverage is unresolved')
                 for (c,r),boards in sorted(pairings.items()) if (c,r) not in excluded
                 for b in boards if (c,r,b['board']) not in ready]
        return dict(format='scoresheet-desktop-assignment-v1',signature=signature,
                    status=('partial' if issues or skipped else 'ready') if assignments else 'blocked',
                    issues=list(dict.fromkeys(issues)),scope_checks=checks,assignments=assignments,
                    allow_partial=True,skipped_boards=skipped)
    return dict(format='scoresheet-desktop-assignment-v1', signature=signature,
                status='blocked' if issues else 'ready', issues=issues, scope_checks=checks,
                assignments=[] if issues else deepcopy(assignments))


def _ready_assignments(model,pairings,candidates,excluded,order_checks):
    """Keep only complete, consistently numbered boards; never fallback pins."""
    if model.report['status'] not in {'complete','needs_review'} or model.report.get('fullness_analysis_pending'):
        return []
    ready=[]
    for scope in model.groups():
        if scope in excluded or scope not in pairings:continue
        category,number=scope
        if not model.is_rcf_scope(scope):
            if model.marking_complete(scope) and not order_checks.get(scope):
                ready.extend(a for a in candidates if (a['category'],a['round'])==scope)
            continue
        result=model.board_group_result(scope)
        boards={b['board']:b for b in pairings[scope]}
        # Overlapping PDFs must not export the same board twice.
        coverage={b:sum(b in pdf.get('boards',[]) for pdf in result['pdfs']) for b in boards}
        for pdf in result['pdfs']:
            paths=pdf['alternatives']
            if not paths or pdf.get('truncated'):continue
            for group in paths[0]:
                board=group['board']
                if coverage.get(board)!=1 or group['status']!='ok':continue
                matches=[next((g for g in path if g['board']==board),None) for path in paths]
                if any(g is None or g['status']!='ok' or g['sheet_ids']!=group['sheet_ids'] for g in matches):continue
                sheets=[model.state['sheets'][i] for i in group['sheet_ids']]
                if any(not s['reviewed'] or model.pending_page(s['page']) for s in sheets):continue
                if group['ownership_ambiguous']:
                    packets=[sheets]
                else:
                    options=group['ownership_options']
                    if not options:continue
                    option=options[0]
                    packets=[[model.state['sheets'][root]]+[s for s in sheets if option['links'].get(s['id'])==root]
                             for root in option['first_sheets']]
                for index,packet in enumerate(packets,1):
                    ready.append(dict(category=category,round=number,**boards[board],packet_index=index,
                        sheet_ids=[s['id'] for s in packet if not group['ownership_ambiguous'] or not s['empty']],
                        empty=all(s['empty'] for s in packet),board_width=3,rcf_filename=True,
                        **({'unresolved_ownership':True,'ownership_label':'Unresolved continuation ownership'} if group['ownership_ambiguous'] else {})))
        # Boards the strict grouping could not settle are still exported when counting the sheets in order (two to a board,
        # a continuation stays with its sheet, a single is alone) gives a complete, fully checked board.
        done={(a['category'],a['round'],a['board']) for a in ready}
        ready.extend(a for a in _counted_boards(model,scope,boards,coverage,done,pairings))
    return ready


def _anchored_sheets(model,scope,sheets,pairings):
    """Ids of sheets whose counted number rests on a number the person confirmed: the PDF's confirmed first board, or a
    board typed in on that sheet or an earlier one of the same PDF. Counting from an unconfirmed start is only a guess."""
    from .pdf_board_order import first_sheets
    firsts={source:sheet['id'] for (s,source),sheet in first_sheets(model).items() if s==scope}
    anchored,seen=set(),set()
    for sheet in sheets:
        source=model.pages[sheet['page']]['source_pdf']
        first=model.state['sheets'].get(firsts.get(source),{})
        if firsts.get(source)==sheet['id'] and first.get('pdf_board_check') and not model.needs_pdf_confirmation(first,pairings):
            seen.add(source)
        if sheet.get('board_pin') is not None or sheet.get('board_override') is not None:
            seen.add(source)
        if source in seen:anchored.add(sheet['id'])
    return anchored


def _counted_boards(model,scope,boards,coverage,done,pairings):
    from .board_guess import sequential_numbers
    category,number=scope
    sheets=model.ordered_sheets(scope)
    counted=sequential_numbers(sheets,list(boards))
    anchored=_anchored_sheets(model,scope,sheets,pairings)
    by_board={}
    for sheet in sheets:
        board=counted.get(sheet['id'])
        if board is not None:by_board.setdefault(board,[]).append(sheet)
    for board,members in by_board.items():
        if (category,number,board) in done or coverage.get(board,0)>1:continue
        if any(s['empty'] or not s['reviewed'] or s['id'] not in anchored or model.pending_page(s['page']) for s in members):continue
        packets=[]
        for sheet in members:
            if packets and packets[-1][-1].get('continuation'):packets[-1].append(sheet)
            else:packets.append([sheet])
        wanted=1 if members[0].get('single_board') else 2
        if len(packets)!=wanted:continue
        for index,packet in enumerate(packets,1):
            yield dict(category=category,round=number,**boards[board],packet_index=index,sheet_ids=[s['id'] for s in packet],
                       empty=False,board_width=3,rcf_filename=True)
