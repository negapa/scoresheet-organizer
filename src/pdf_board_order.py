"""Explicit per-PDF board anchors; traversal follows pairing-list order."""
from collections import Counter


def first_sheets(model):
    if not getattr(model, "pages", None):
        return {}
    snapshot=getattr(model, '_read_snapshot', None)
    if snapshot is not None and 'first_sheets' in snapshot:
        return snapshot['first_sheets']
    starts = {}
    for scope, keys in model.groups().items():
        for key in keys:
            page = getattr(model, 'pages', {}).get(key, {})
            source = page.get('source_pdf')
            if not source:
                continue
            token = scope, source
            if token not in starts:
                sheets = [s for s in model.sheets_on(key) if not s['empty']]
                if sheets:
                    starts[token] = sheets[0]
    if snapshot is not None:snapshot['first_sheets']=starts
    return starts


def suggested_board(model, pairings, identity):
    sheet=model.state['sheets'].get(identity,{})
    if sheet and model.is_rcf_scope(model.scope(sheet['page'])):
        model.set_pairings(pairings)
        return model.board_map(model.scope(sheet['page'])).get(identity,{}).get('board')
    for scope in model.groups():
        for index, packet in enumerate(model.packets(scope)):
            if any(s['id'] == identity for s in packet):
                boards = pairings.get(scope, [])
                mapped,_=packet_rows(model,scope,boards)
                if index in mapped:return mapped[index]['board']
                if sheet.get('board_override') is not None:return sheet['board_override']
                return boards[index//2]['board'] if index//2 < len(boards) else None
    return None


def inferred_direction(board, boards):
    """Infer traversal from an endpoint of the category's printed pairing list."""
    if not boards:
        return None
    if board == boards[0]['board']:
        return 'ascending'
    if board == boards[-1]['board']:
        return 'descending'
    return None


def packet_rows(model, scope, boards):
    if getattr(model,'is_rcf_scope',lambda scope:False)(scope):
        supplied=dict(getattr(model,'_board_pairings',{}));supplied[scope]=boards;model.set_pairings(supplied)
        mapping=model.board_map(scope);result=model.board_group_result(scope)
        indices={b['board']:b for b in boards};rows={};issues=list(result['issues'])
        if result['status']=='ambiguous':issues.append('Needs numbering review: choose board boundaries')
        for i,packet in enumerate(model.assignment_packets(scope)):
            values={mapping.get(s['id'],{}).get('board') for s in packet}
            if len(values)==1 and None not in values:
                number=next(iter(values))
                if number in indices:rows[i]=indices[number]
                else:issues.append(f'Edited board {number} is not in the pairing list')
            elif len(values)>1:issues.append('Player packet crosses board groups; correct ownership')
        return rows,list(dict.fromkeys(issues))
    packets = model.packets(scope)
    starts = first_sheets(model)
    if not starts:
        mapping={};offset=0
        for i,packet in enumerate(packets):
            if offset//2<len(boards):mapping[i]=boards[offset//2]
            offset+=2 if packet[0].get('single_board') else 1
        return mapping, []
    mapping, issues, offsets, anchors = {}, [], {}, {}
    indices = {b['board']: i for i,b in enumerate(boards)}
    override_groups={}
    for index, packet in enumerate(packets):
        source = model.pages[packet[0]['page']]['source_pdf']
        token = scope, source
        first = starts.get(token)
        check = first.get('pdf_board_check') if first else None
        if not check:
            continue  # The model exposes the mandatory review blocker.
        if any(model.pages[s['page']]['source_pdf'] != source for s in packet):
            issues.append('A continuation crosses PDF boundaries; review its packet before assigning')
            continue
        if check['board'] not in indices:
            issues.append(f"Starting board {check['board']} is absent from {scope[0]} R{scope[1]} pairings")
            continue
        direction = check.get('direction')
        if direction == 'auto':
            direction = inferred_direction(check['board'], boards)
            if direction is None:
                issues.append(f"Starting board {check['board']} is inside the pairing range; PDF order cannot be inferred from this first sheet")
                continue
        offset = offsets.get(token, 0)
        offsets[token] = offset + (2 if packet[0].get('single_board') else 1)
        override=packet[0].get('board_override')
        if override is not None:
            if override not in indices:
                issues.append(f'Edited board {override} is absent from the pairing list');continue
            group=packet[0].get('board_override_group')
            if not group:
                page=packet[0]['page']
                if sum(p[0]['page']==page and p[0].get('board_override')==override for p in packets)>1:
                    group=page  # Saved page-wide edits from earlier versions.
            if group:
                group_token=token,group
                group_offset=override_groups.setdefault(group_token,offset)
                anchors[token]=(indices[override],group_offset)
            else:
                previous=anchors.get(token)
                if not previous or previous[0]!=indices[override]:
                    anchors[token]=(indices[override],offset)
                # Never renumber a preceding sheet to fill a missing player slot.
        anchor,anchor_offset=anchors.get(token,(indices[check['board']],0))
        row = anchor + (1 if direction=='ascending' else -1)*((offset-anchor_offset)//2)
        if not 0 <= row < len(boards):
            issues.append(f"{scope[0]} R{scope[1]}: PDF board order runs beyond the pairing list")
            continue
        mapping[index] = boards[row]
    counts = Counter()
    for i,row in mapping.items():counts[row['board']]+=2 if packets[i][0].get('single_board') else 1
    for board,count in counts.items():
        if count==1:issues.append(f'{scope[0]} R{scope[1]}: board {board} has only one player packet; expected two or a confirmed absence slot')
        if count>2:issues.append(f'{scope[0]} R{scope[1]}: board {board} has {count} player packets; expected two, review numbering anchors')
    if len(mapping)==len(packets) and sum(2 if p[0].get('single_board') else 1 for p in packets)==len(boards)*2:
        if any(counts[b['board']] != 2 for b in boards):
            issues.append(f'{scope[0]} R{scope[1]}: PDF starting boards/order overlap or leave boards missing')
    return mapping, list(dict.fromkeys(issues))
