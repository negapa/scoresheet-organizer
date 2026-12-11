"""RCF-specific model operations; shared Review and assignment consume board_map."""
from copy import deepcopy
import json
from itertools import combinations
from pathlib import Path
from .board_groups import solve_board_groups


class RCFGroupingMixin:
    def is_rcf_scope(self,scope):
        if getattr(self, '_read_snapshot', None) is not None:
            return self._read_snapshot['rcf'].get(scope, False)
        return any(s.get('form_format')=='rcf' for s in self.ordered_sheets(scope))

    def set_pairings(self,pairings):
        if getattr(self, '_read_snapshot', None) is not None and pairings == getattr(self, '_board_pairings', None):
            return
        signature=json.dumps([(scope,boards) for scope,boards in sorted(pairings.items())],sort_keys=True)
        if signature!=getattr(self,'_board_pairing_signature',None):self._board_group_cache={}
        self._board_pairing_signature=signature
        self._board_pairings=pairings

    def board_map(self,scope):
        if getattr(self,'_read_snapshot',None) is None:
            with self.read_snapshot():
                return self.board_map(scope)
        if not self.is_rcf_scope(scope):return {}
        pairings=getattr(self,'_board_pairings',{})
        snapshot = getattr(self, '_read_snapshot', None)
        token = (scope, getattr(self, '_board_pairing_signature', None))
        keys = snapshot['board_keys'] if snapshot is not None else {}
        if token not in keys:
            fields=('id','page','position','empty','continuation','single','single_board','standalone_board',
                    'first_move','pdf_board_check','board_pin','board_pin_source','board_pin_edit',
                    'board_override','last_confirmed_board')
            evidence=[{**{field:s.get(field) for field in fields},
                       'packet_parent':None, 'looks_full':s.get('fullness',{}).get('looks_full')}
                      for s in self.ordered_sheets(scope)]
            keys[token] = json.dumps(dict(sheets=evidence,
                pages=[(key, self.pages[key]['source_pdf']) for key in self.groups().get(scope, [])],
                boards=pairings.get(scope,[])),sort_keys=True)
        key = keys[token]
        cache=getattr(self,'_board_group_cache',{})
        if scope in cache and cache[scope]['key']==key:return cache[scope]['mapping']
        sheets=self.ordered_sheets(scope)
        from .rcf_fullness import confident_continuation
        data=[dict(id=s['id'],page=s['page'],pdf=self.pages[s['page']]['source_pdf'],empty=s['empty'],
            printed_61=True if confident_continuation(s.get('first_move', {})) else None,
            has_continuation=s['continuation'] and s.get('automatic_continuation')!='paired_page_move_gap',
            single=s['single'],single_board=s.get('single_board',False),
            standalone_board=s.get('standalone_board',False) and s.get('board_pin_source')!='confirmed') for s in sheets]
        from .pdf_board_order import first_sheets
        starts={source:s.get('pdf_board_check',{}) for (group,source),s in first_sheets(self).items() if group==scope}
        pins={s['id']:s['board_pin'] for s in sheets if s.get('board_pin') is not None
              and (s.get('board_pin_source')=='confirmed' or s.get('board_override')!=s['board_pin'])}
        # Legacy endpoint confirmations supply orientation evidence, not internal
        # sheet pins. A newly confirmed start or endpoint pin takes precedence.
        from .pdf_board_order import inferred_direction
        for (group,source),first in first_sheets(self).items():
            if group!=scope:continue
            check=first.get('pdf_board_check',{})
            if check.get('source')=='confirmed':
                pins.setdefault(first['id'],check['board'])
            else:
                number=pins.get(first['id'],check.get('board'))
                direction=inferred_direction(number,pairings.get(scope,[]))
                starts[source]=dict(board=number,direction=direction) if direction else {}

        links={}  # Player ownership does not constrain board numbering.
        result=solve_board_groups(data,pairings.get(scope,[]),starts,pins,links)
        # A legacy endpoint hint cannot defeat a newer hard interior edit.
        # For a whole-round PDF, try both endpoint orientations and retain the
        # hint only when their structural scores tie. Direction cannot be read
        # from unlabeled continuation evidence alone.
        firsts=[(source,first) for (group,source),first in first_sheets(self).items() if group==scope]
        boards=pairings.get(scope,[])
        if len(firsts)==1 and boards:
            source,first=firsts[0]
            check=first.get('pdf_board_check',{})
            if check.get('source')!='confirmed' and first['id'] not in pins and starts.get(source):
                endpoint=boards[-1]['board'] if starts[source]['board']==boards[0]['board'] else boards[0]['board']
                alternative=solve_board_groups(data,boards,{source:dict(board=endpoint,direction=inferred_direction(endpoint,boards))},pins,links)
                def score(candidate):
                    pdfs=candidate['pdfs']
                    if any(not p['alternatives'] for p in pdfs):return (float('inf'),float('inf'))
                    return (sum(p['cost'] for p in pdfs),sum(p.get('matching_score',0) for p in pdfs))
                if score(alternative)<score(result):result=alternative
        # Normal scans contain two sheets per page. Equally feasible boundaries
        # are guesses to make automatically, rather than questions about every
        # board. Keep hard pin, continuation and coverage constraints intact.
        by_id={s['id']:s for s in sheets}
        for pdf in result['pdfs']:
            if pdf['status']!='ambiguous':continue
            physical={}
            for sheet in sheets:
                if self.pages[sheet['page']]['source_pdf']==pdf['pdf'] and not sheet['empty']:
                    physical.setdefault(sheet['page'],[]).append(sheet)
            if not physical or any(len(page)!=2 for page in physical.values()):continue
            def guess_score(path):
                unsupported=0
                for group in path:
                    pages=list(dict.fromkeys(by_id[i]['page'] for i in group['sheet_ids'] if not by_id[i]['empty']))
                    for page in pages[:-1]:
                        # Prefer placing extra pages after a full/continuing
                        # page. Unknown measurements remain neutral.
                        members=physical[page]
                        full=[s.get('fullness',{}).get('looks_full') for s in members]
                        if not any(s['continuation'] for s in members) and full and all(value is False for value in full):
                            unsupported+=1
                return unsupported,tuple(len(g['sheet_ids']) for g in path)
            chosen=min(pdf['alternatives'],key=guess_score)
            pdf.update(status='ok',alternatives=[chosen],truncated=False,
                       auto_numbered=True,selection_reason='Inferred from PDF order and continuation evidence')
        result['status']=('infeasible' if result['issues'] or any(p['status']=='infeasible' for p in result['pdfs'])
                          else 'ambiguous' if any(p['status']=='ambiguous' for p in result['pdfs']) else 'ok')
        # Apply only lowest-distance ownership options. Keep the boundary solver
        # independent and preserve all ties in the minimum matching itself.
        for pdf in result['pdfs']:
            for path in pdf['alternatives']:
                for g in path:
                    options=g['ownership_options'] if g.get('first_sheet_roles_uncertain') else g.get('matching_options',g['ownership_options'])
                    g['ownership_options']=options
                    g['ownership_ambiguous']=len(options)>1
        details=[]
        if result['status']=='ok':
            chosen={i:g['board'] for pdf in result['pdfs'] for g in pdf['alternatives'][0] for i in g['sheet_ids']}
            for sheet in sheets:
                hints=[]
                if sheet.get('board_override') is not None:hints.append(sheet['board_override'])
                check=sheet.get('pdf_board_check',{})
                if check and check.get('source')!='confirmed':hints.append(check['board'])
                for number in dict.fromkeys(hints):
                    if chosen.get(sheet['id'])!=number:
                        details.append(f"old manual edit ignored: {self.sheet_location(sheet['id'])}, board {number}; now board {chosen.get(sheet['id'])}")
        result['details']=details
        result['pin_conflicts']=[]
        if result['status']=='infeasible' and pins:
            feasible_alone={}
            def alone(identity):
                if identity not in feasible_alone:
                    trial=solve_board_groups(data,pairings.get(scope,[]),starts,{identity:pins[identity]},links)
                    feasible_alone[identity]=all(p['alternatives'] for p in trial['pdfs'])
                return feasible_alone[identity]
            for left,right in combinations(pins,2):
                if not alone(left) or not alone(right):continue
                trial=solve_board_groups(data,pairings.get(scope,[]),starts,{left:pins[left],right:pins[right]},links)
                if any(not p['alternatives'] for p in trial['pdfs']):
                    older=min((left,right),key=lambda i:(self.state['sheets'][i].get('board_pin_edit',0),list(pins).index(i)))
                    message=f"{self.sheet_location(left)} was edited to board {pins[left]}, but {self.sheet_location(right)} was edited to board {pins[right]}. These edits cannot fit together."
                    result['pin_conflicts'].append(dict(sheet_ids=[left,right],boards=[pins[left],pins[right]],older=older,message=message))
                    result['issues']=[message];break
        mapping={}
        for pdf in result['pdfs']:
            alternatives=pdf['alternatives']
            for s in sheets:
                if self.pages[s['page']]['source_pdf']!=pdf['pdf']:continue
                candidates=[next((g for g in path if s['id'] in g['sheet_ids']),None) for path in alternatives]
                values={g['board'] for g in candidates if g}
                number=next(iter(values)) if len(values)==1 else None
                if not alternatives:number=s.get('board_pin',s.get('last_confirmed_board'))
                group=next((g for g in candidates if g),None)
                mapping[s['id']]=dict(board=number,group_id=f"{pdf['pdf']}|{number}" if number is not None else None,
                    status=pdf['status'],issues=pdf['issues'] or (['Multiple equally good board boundaries; choose a grouping'] if pdf['status']=='ambiguous' else []),
                    alternatives=alternatives,ownership_ambiguous=bool(group and group['ownership_ambiguous']),
                    ownership_options=group['ownership_options'] if group and pdf['status']=='ok' else [])
        for s in sheets:
            mapping.setdefault(s['id'],dict(board=None,group_id=None,status='infeasible',issues=result['issues'],alternatives=[],ownership_ambiguous=False,ownership_options=[]))
        cache[scope]=dict(key=key,mapping=mapping,result=result);self._board_group_cache=cache
        return mapping

    def board_group_result(self,scope):
        self.board_map(scope)
        return self._board_group_cache[scope]['result']

    def choose_board_groups(self,scope,pdf,alternative):
        result=self.board_group_result(scope)
        entry=next(r for r in result['pdfs'] if r['pdf']==pdf)
        if alternative not in entry['alternatives'] or any(g['status']!='ok' for g in alternative):
            raise ValueError('Choose a feasible displayed board grouping')
        before=deepcopy(self.state)
        edit=1+max((s.get('board_pin_edit',0) for s in self.state['sheets'].values()),default=0)
        for group in alternative:
            for identity in group['sheet_ids']:self.state['sheets'][identity].update(board_pin=group['board'],board_pin_source='confirmed',board_pin_edit=edit)
        self.commit(before)

    def choose_ownership(self,scope,identity,option):
        entry=self.board_map(scope)[identity]
        if entry['status']!='ok' or option not in entry['ownership_options']:
            raise ValueError('Choose a displayed ownership alternative within this board')
        before=deepcopy(self.state)
        members=[s for s in self.ordered_sheets(scope) if self.board_map(scope)[s['id']]['group_id']==entry['group_id']]
        for s in members:
            s.pop('packet_parent',None);s.pop('link_source',None);s.pop('link_confirmed',None)
        for child,parent in option['links'].items():
            self.state['sheets'][child].update(packet_parent=parent,link_source='manual',link_confirmed=True)
        self.commit(before)

    def resolve_rcf_groups(self,pairings):
        self.set_pairings(pairings)
        if not pairings:return
        changes={}
        with self.read_snapshot():
            for scope in self.groups():
                if not self.is_rcf_scope(scope) or scope not in pairings:continue
                sheets=self.ordered_sheets(scope)
                for s in sheets:
                    if s.get('link_source')=='automatic':
                        updated=dict(s)
                        updated.pop('packet_parent',None);updated.pop('link_source',None);updated.pop('link_confirmed',None)
                        changes[s['id']]=updated
                if not self.marking_complete(scope):continue
                result=self.board_group_result(scope)
                for pdf in result['pdfs']:
                    if pdf['status']!='ok':continue
                    for group in pdf['alternatives'][0]:
                        if group['ownership_ambiguous']:continue
                        for child,parent in group['ownership_options'][0]['links'].items():
                            sheet=self.state['sheets'][child]
                            if sheet.get('link_source') in {'manual', 'paired_page_move_gap'}:continue
                            updated=changes.setdefault(child,dict(sheet))
                            updated.update(packet_parent=parent,link_source='automatic',link_confirmed=True)
        changes={identity:s for identity,s in changes.items() if s!=self.state['sheets'][identity]}
        if changes:
            before=deepcopy(self.state)
            self.state['sheets'].update(changes)
            self.commit(before)

    def sheet_location(self,identity):
        s=self.state['sheets'][identity];p=self.pages[s['page']]
        return f"{Path(p['source_pdf']).name}, page {p['page_number']}, sheet {s['position']:g}"

    def remove_older_pin(self,scope):
        conflicts=self.board_group_result(scope).get('pin_conflicts',[])
        if not conflicts:raise ValueError('No conflicting board edits to remove')
        before=deepcopy(self.state)
        older=self.state['sheets'][conflicts[0]['older']]
        edit=older.get('board_pin_edit');page=older['page']
        for s in self.ordered_sheets(scope):
            if (edit is not None and s.get('board_pin_edit')==edit) or (edit is None and s['page']==page):
                for field in ('board_pin','board_pin_source','board_pin_edit'):s.pop(field,None)
                check=s.get('pdf_board_check',{})
                if check.get('source')=='confirmed' and (s['id']==older['id'] or check.get('edit')==edit):s.pop('pdf_board_check',None)
        self.commit(before)

    def assignment_packets(self,scope):
        """Two logical slots per accepted board; tied owners export one board bundle."""
        if not self.is_rcf_scope(scope):return self.packets(scope)
        result=self.board_group_result(scope);packets=[]
        for pdf in result['pdfs']:
            if pdf['status']!='ok':return self.packets(scope)
            for group in pdf['alternatives'][0]:
                options=group['ownership_options']
                if group['ownership_ambiguous']:
                    packets.append([self.state['sheets'][i] for i in group['sheet_ids']])
                elif options:
                    option=options[0]
                    for root in option['first_sheets']:
                        ids=[root]+[i for i in group['sheet_ids'] if option['links'].get(i)==root]
                        packets.append([self.state['sheets'][i] for i in ids])
        return packets

    def packet_ownership_unresolved(self,scope,packet):
        return bool(self.is_rcf_scope(scope) and packet and self.board_map(scope)[packet[0]['id']]['ownership_ambiguous'])

    def needs_pdf_confirmation(self,sheet,pairings):
        check=sheet.get('pdf_board_check',{})
        if not check:return True
        if check.get('source')=='confirmed':return False
        boards=pairings.get(self.scope(sheet['page']),[])
        if not boards:return False  # Evaluate the legacy hint when pairings arrive.
        from .pdf_board_order import inferred_direction
        return inferred_direction(check.get('board'),boards) is None
