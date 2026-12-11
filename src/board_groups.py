"""Contiguous board segmentation; pure data, independent of player packets and Qt."""
from functools import lru_cache
from itertools import combinations, product

MISSING_COST = 100
LIMIT = 20
MAX_GROUP_SIZE = 6


def ownership(sheets, links=None, limit=LIMIT):
    """Enumerate valid player ownership without influencing board boundaries."""
    links = links or {}
    ids = {s['id'] for s in sheets}
    extended=len(sheets)>5
    required = {s['id'] for s in sheets if s['empty'] or s['single'] or (not extended and s['has_continuation'] and s['printed_61'] is not True)}
    eligible = [s for s in sheets if s['printed_61'] is not True]
    options = []
    if len(sheets)==1 and sheets[0].get('single_board'):
        return dict(player_slots=1,missing_player=False,ownership_ambiguous=False,
                    ownership_options=[dict(first_sheets=[sheets[0]['id']],links={})])
    if len(sheets) == 1:
        return dict(player_slots=2, missing_player=True, ownership_ambiguous=False, ownership_options=[])
    for roots in combinations(eligible, 2):
        root_ids = {s['id'] for s in roots}
        if not required <= root_ids:
            continue
        extras = [s for s in sheets if s['id'] not in root_ids]
        if any(s['empty'] or s['single'] or (not extended and s['has_continuation'] and s['printed_61'] is not True) for s in extras):
            continue
        parents = [s['id'] for s in roots if not s['empty'] and not s['single']]
        for destinations in product(parents, repeat=len(extras)):
            mapping = dict(zip((s['id'] for s in extras), destinations))
            if any(child in ids and (child not in mapping or mapping[child] != parent)
                   for child, parent in links.items() if parent in ids):
                continue
            if any(s['has_continuation'] and s['id'] not in destinations for s in roots):
                continue
            if any(s['has_continuation'] and destinations.count(mapping[s['id']])<2 for s in extras):
                continue
            if extended:
                unfinished=False
                for parent in parents:
                    children=[s for s in extras if mapping[s['id']]==parent]
                    if children and all(s['has_continuation'] for s in children):
                        unfinished=True;break
                if unfinished:continue
            options.append(dict(first_sheets=[s['id'] for s in roots], links=mapping))
    return dict(player_slots=2, missing_player=False, ownership_ambiguous=len(options) != 1,
                ownership_options=options if limit is None else options[:limit])


def continuation_matching(sheets, options):
    """Score valid within-board partners; forward neighbours win over backward ones.

    An edge can satisfy both a marked first sheet and its printed-61 partner.
    Distinct marked players cannot share a continuation. Ownership enumeration
    also preserves the existing three-page-chain and manual-link constraints.
    This stage reports best matches without changing ownership acceptance.
    """
    positions={s['id']:i for i,s in enumerate(sheets)}
    by_id={s['id']:s for s in sheets}
    def distance(source,partner):
        delta=positions[partner]-positions[source]
        return abs(delta)+(delta<0)
    scored=[]
    for option in options:
        score=0
        for root in option['first_sheets']:
            children=[child for child,parent in option['links'].items() if parent==root]
            printed=[child for child in children if by_id[child]['printed_61'] is True]
            if by_id[root]['has_continuation']:
                if not children:break
                # Select a free partner for the marked first sheet. Its edge
                # also covers that partner's 61 evidence, if present.
                score+=min(distance(root,partner)+sum(distance(child,root) for child in printed if child!=partner)
                           for partner in children)
            else:
                score+=sum(distance(child,root) for child in printed)
        else:
            scored.append((score,option))
    if not scored:return None
    best=min(score for score,_ in scored)
    return dict(matching_score=best,matching_options=[option for score,option in scored if score==best])


def segment_pdf(sheets, boards, pins=None, links=None):
    pins, links = pins or {}, links or {}
    positions = {s['id']:i for i,s in enumerate(sheets)}
    physical = [(i, s) for i, s in enumerate(sheets) if not s['empty']]
    split_boundaries = {boundary for (left, a), (right, b) in zip(physical, physical[1:])
                        if a.get('page') is not None and a['page'] == b.get('page')
                        and not (a.get('single_board') or b.get('single_board'))
                        for boundary in range(left+1, right+1)}

    interval_cache = {}

    def interval_evidence(start, end):
        """Ownership options and their matching depend on the sheets in the interval, not on the board
        number, so compute them once per interval instead of once per board."""
        if (start, end) not in interval_cache:
            members = sheets[start:end]
            own = ownership(members, links, limit=None)
            matching = continuation_matching(members, own['ownership_options']) if own['ownership_options'] else None
            interval_cache[(start, end)] = (own, matching)
        return interval_cache[(start, end)]

    def group(start, end, board):
        members=sheets[start:end]
        if any(s.get('single_board') for s in members):
            if len(members)!=1 or members[0]['empty']:return None
            if pins.get(members[0]['id'],board)!=board:return None
            if any(child==members[0]['id'] or parent==members[0]['id'] for child,parent in links.items()):return None
            own=ownership(members,links)
            return dict(board=board,sheet_ids=[members[0]['id']],cost=0,status='ok',issues=[],
                        matching_score=0,matching_options=own['ownership_options'],**own)
        if any(s.get('standalone_board') for s in members):
            if len(members) != 2 or len({s.get('page') for s in members}) != 1:
                return None
        # A physical PDF page is indivisible: all its sheets share a board.
        if start in split_boundaries or end in split_boundaries:return None
        if any(pins.get(s['id'],board)!=board for s in members):return None
        if any((start <= positions[child] < end) != (start <= positions[parent] < end)
               for child,parent in links.items() if child in positions and parent in positions):return None
        n61=sum(s['printed_61'] is True for s in members)
        marked=sum(s['has_continuation'] for s in members)
        size=len(members)
        if size==1:
            if n61 or marked:return None
            return dict(board=board,sheet_ids=[s['id'] for s in members],cost=MISSING_COST,
                        status='infeasible',issues=[f'board {board}: possible missing player sheet'],matching_score=0,matching_options=[],
                        **ownership(members,links))
        k=size-2
        if k<n61 or k<marked or sum(s['printed_61'] is not True for s in members)<2:return None
        cached_own,cached_matching=interval_evidence(start,end)
        if not cached_own['ownership_options']:return None
        if cached_matching is None:return None
        own=dict(cached_own);matching=dict(cached_matching)   # group() only replaces top-level keys; a deep copy of these made planning 10x slower
        own['ownership_options']=own['ownership_options'][:LIMIT]
        return dict(board=board,sheet_ids=[s['id'] for s in members],cost=k-max(n61,marked),
                    status='ok',issues=[],first_sheet_roles_uncertain=(size>5 and sum(s['has_continuation'] and s['printed_61'] is not True for s in members)>2),**matching,**own)

    @lru_cache(None)
    def solve(index,start):
        if index==len(boards):return ((0,0),[[]],False) if start==len(sheets) else ((float('inf'),float('inf')),[],False)
        best=(float('inf'),float('inf'));paths=[];truncated=False
        for size in range(1,MAX_GROUP_SIZE+1):
            end=start+size
            if end>len(sheets):break
            g=group(start,end,boards[index])
            if g is None:continue
            remaining=len(sheets)-end;count=len(boards)-index-1
            if remaining<count or remaining>MAX_GROUP_SIZE*count:continue
            cost,tails,tail_truncated=solve(index+1,end)
            total=(g['cost']+cost[0],g['matching_score']+cost[1])
            if total<best:best=total;paths=[];truncated=False
            if total==best and tails:
                paths.extend([[g]+tail for tail in tails])
                truncated=truncated or tail_truncated or len(paths)>LIMIT
                paths=paths[:LIMIT]
        return best,paths,truncated

    score,paths,truncated=solve(0,0)
    cost=score[0]
    if not paths:
        # Advisory only: minimize constraint-relaxation units over all boundaries.
        # No relaxed grouping is ever accepted or used to number sheets.
        @lru_cache(None)
        def relaxed_structure(start,end):
            board=0  # Pins affect interval cost, not the choice of player roots.
            members=sheets[start:end];size=len(members)
            eligible=[s for s in members if s['printed_61'] is not True]
            # Interval evidence is independent of the chosen two roots. Compute it
            # once instead of scanning the interval for every root pair.
            marked={s['id'] for s in members if s['has_continuation'] or s['single'] or s['empty']}
            n61=sum(s['printed_61'] is True for s in members)
            wrong=[]
            crossing=[child for child,parent in links.items() if child in positions and start<=positions[child]<end and (parent not in positions or not start<=positions[parent]<end)]
            internal=[(child,parent) for child,parent in links.items() if child in positions and start<=positions[child]<end and parent in positions and start<=positions[parent]<end]
            # Unlinked roots with identical flags have identical scores. Retain
            # the first two representatives (a board has two players), while
            # retaining every identity participating in a saved player link.
            linked={identity for pair in internal for identity in pair}
            counts={};representatives=[]
            for candidate in eligible:
                token=(candidate['has_continuation'],bool(candidate['single'] or candidate['empty']),candidate['id'] in marked)
                if candidate['id'] in linked or counts.get(token,0)<2:
                    representatives.append(candidate)
                    if candidate['id'] not in linked:counts[token]=counts.get(token,0)+1
            possible_roots=combinations(representatives,min(2,len(eligible))) if eligible else [()]
            split=start in split_boundaries
            best=None
            for roots in possible_roots:
                ids={s['id'] for s in roots}
                missing=max(0,2-len(roots))
                excess=max(0,size-MAX_GROUP_SIZE)
                marked_count=len(marked)-len(marked & ids)
                k=size+missing-2
                required=max(n61,sum(s['has_continuation'] for s in roots))
                extra=max(0,required-k)
                ended=bool(size>len(roots) and roots and all(s['single'] or s['empty'] for s in roots))
                bad_links=[child for child,parent in internal if child in ids or parent not in ids]
                units=int(split)+missing+excess+len(wrong)+marked_count+extra+len(crossing)+int(ended)+len(bad_links)
                score=(units,max(0,k-required))
                if best is not None and score>=best[0]:continue
                issues=[]
                if split:issues.append(f'board {board}: this boundary would split one PDF page between boards')
                if missing:issues.append(f'board {board}: missing {missing} player sheet(s)')
                if excess:issues.append(f'board {board}: {excess} sheet(s) above the six-sheet limit')
                if wrong:issues.append(f'board {board}: conflicting pin(s) on '+', '.join(wrong))
                if marked_count:issues.append(f'board {board}: player/continuation markings conflict on '+', '.join(s['id'] for s in members if s['id'] in marked and s['id'] not in ids))
                if extra:issues.append(f'board {board}: missing {extra} continuation sheet(s) for its evidence')
                if crossing:issues.append(f'board {board}: saved player links cross this boundary')
                if ended:issues.append(f'board {board}: continuation evidence conflicts with both player slots ending here')
                if bad_links:issues.append(f'board {board}: saved player ownership conflicts with first-sheet roles')
                best=(score,issues)
            return best

        @lru_cache(None)
        def relaxed_group(start,end,board):
            score,notes=relaxed_structure(start,end)
            notes=[note.replace('board 0:',f'board {board}:',1) for note in notes]
            wrong=[s['id'] for s in sheets[start:end] if s['id'] in pins and pins[s['id']]!=board]
            if wrong:
                # Keep the established issue order: boundary, missing players,
                # size limit, conflicting pins, then ownership/marking details.
                insertion=0
                for note in notes:
                    if ('this boundary would split' in note or 'player sheet(s)' in note or
                            'above the six-sheet limit' in note):insertion+=1
                    else:break
                notes.insert(insertion,f'board {board}: conflicting pin(s) on '+', '.join(wrong))
            return ((score[0]+len(wrong),score[1]),notes)

        @lru_cache(None)
        def relax(index,start):
            if index==len(boards):return ((0,0),[],[]) if start==len(sheets) else ((float('inf'),float('inf')),[],[])
            best=((float('inf'),float('inf')),[],[])
            for end in range(start,len(sheets)+1):
                local,notes=relaxed_group(start,end,boards[index] if pins else 0)
                if not pins:
                    notes=[note.replace('board 0:',f'board {boards[index]}:',1) for note in notes]
                tail,tail_notes,tail_groups=relax(index+1,end)
                score=(local[0]+tail[0],local[1]+tail[1])
                if score<best[0]:
                    group=dict(board=boards[index],sheet_ids=[s['id'] for s in sheets[start:end]],issues=notes)
                    best=(score,notes+tail_notes,([group] if notes else [])+tail_groups)
            return best

        score,notes,repair_groups=relax(0,0)
        if not notes:notes=['No feasible contiguous grouping; review the pairing coverage and evidence']
        return dict(status='infeasible',cost=None,alternatives=[],truncated=False,issues=notes,
                    relaxation=dict(constraint_units=score[0],issues=notes,advisory_only=True,repair_groups=repair_groups))
    missing=list(dict.fromkeys(issue for path in paths for g in path for issue in g['issues']))
    status='infeasible' if missing else 'ambiguous' if len(paths)>1 or truncated else 'ok'
    @lru_cache(None)
    def primary_count(index,start):
        if index==len(boards):return (0,1) if start==len(sheets) else (float('inf'),0)
        best=float('inf');count=0
        for end in range(start+1,min(start+MAX_GROUP_SIZE,len(sheets))+1):
            g=group(start,end,boards[index])
            if g is None:continue
            tail,ways=primary_count(index+1,end)
            total=g['cost']+tail
            if total<best:best=total;count=0
            if total==best:count=min(2,count+ways)
        return best,count
    auto_chosen=len(paths)==1 and not truncated and primary_count(0,0)[1]>1
    boundaries=[[g['sheet_ids'][-1] for g in path[:-1]] for path in paths]
    return dict(status=status,cost=cost,alternatives=paths,truncated=truncated,issues=missing,
                boundaries=boundaries,matching_score=score[1],auto_chosen_by_nearest_continuation=auto_chosen,
                selection_reason='auto-chosen by nearest continuation' if auto_chosen else None)


def solve_board_groups(sheets, pairing_boards, starts, pins=None, links=None):
    """Return all minimum-cost boundaries per PDF, retaining ambiguous alternatives."""
    boards=[b['board'] if isinstance(b,dict) else b for b in pairing_boards]
    pdfs=list(dict.fromkeys(s['pdf'] for s in sheets));results=[];issues=[];covered=[]
    for i,pdf in enumerate(pdfs):
        start=starts.get(pdf,{})
        number=start.get('board');direction=start.get('direction')
        if direction=='auto':direction='ascending' if boards and number==boards[0] else 'descending' if boards and number==boards[-1] else None
        if number not in boards or direction not in ('ascending','descending'):
            issues.append(f'{pdf}: confirm first/last pairing board to infer PDF direction')
            results.append(dict(pdf=pdf,status='infeasible',alternatives=[],issues=[issues[-1]]));continue
        step=1 if direction=='ascending' else -1;index=boards.index(number)
        leading=[]
        for sheet in [s for s in sheets if s['pdf']==pdf]:
            if not sheet['empty']:break
            pin=(pins or {}).get(sheet['id'])
            if pin in boards:leading.append(boards.index(pin))
        if leading:index=min([index]+leading) if step==1 else max([index]+leading)
        stop=len(boards) if step==1 else -1
        if i+1<len(pdfs):
            following=starts.get(pdfs[i+1],{}).get('board')
            if following not in boards or step*(boards.index(following)-index)<=0:
                issues.append(f'{pdf}: next PDF start does not define a disjoint contiguous board slice')
                results.append(dict(pdf=pdf,status='infeasible',alternatives=[],issues=[issues[-1]]));continue
            stop=boards.index(following)
        slice_boards=[boards[j] for j in range(index,stop,step)]
        covered.extend(slice_boards)
        result=segment_pdf([s for s in sheets if s['pdf']==pdf],slice_boards,pins,links)
        result.update(pdf=pdf,boards=slice_boards);results.append(result);issues.extend(result['issues'])
    for board in boards:
        if covered.count(board)!=1:issues.append(f'board {board}: no sheets or overlapping PDF coverage')
    status='infeasible' if issues or any(r['status']=='infeasible' for r in results) else 'ambiguous' if any(r['status']=='ambiguous' for r in results) else 'ok'
    return dict(status=status,pdfs=results,issues=list(dict.fromkeys(issues)))
