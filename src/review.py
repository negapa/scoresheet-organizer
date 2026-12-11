"""Human decisions and ordered packets. No board assignment or player attribution."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path

from .fullness import review_prompts, adjacent_in_review
from .page_review import PageReview
from .selection import category_key
from .review_storage import review_filename, snapshot, remap_restored_sheets


def missing_packet_key(category, round_number, board, slot):
    return f'{category_key(category)}:{round_number}:{board}:{slot}'


class ReviewSession:
    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        self.manifest_path = self.directory / 'run.json'
        raw = self.manifest_path.read_bytes()
        self.page_review = PageReview(self.directory)
        self.fingerprint = hashlib.sha256(raw + (self.page_review.disk or b'')).hexdigest()
        self.report = self.page_review.effective_report()
        if self.report.get('stage', 0) < 3 or any('fullness' not in s for s in self.report['sheets']):
            raise ValueError('Choose a completed Step 3 detection folder containing run.json.')
        self.sheets = {s['sequence']: s for s in self.report['sheets']}
        if list(self.sheets) != list(range(1, len(self.sheets) + 1)):
            raise ValueError('Sheet sequence must be consecutive and in source order.')
        self.prompts = review_prompts(self.report)
        self.pairs = {str(p['sequence']): p['next_sequence'] for p in self.prompts
                      if p['kind'] == 'possible_continuation' and p['next_sequence'] is not None}
        self.ends = {str(p['sequence']): self.sheets[p['sequence']] for p in self.prompts
                     if p.get('context') == 'source_end'}
        self.state = {'continuations': {}, 'absences': {}}
        self.history = []
        self.path = self.directory / review_filename(self.report)
        legacy = self.directory / 'manual_review.json'
        if not self.path.exists() and legacy.exists():
            legacy.replace(self.path)
        self.review_context = None
        self.disk = self.path.read_bytes() if self.path.exists() else None
        if self.disk is not None:
            saved = json.loads(self.disk)
            if saved.get('source_sha256') != self.fingerprint:
                raise ValueError('Detection output changed since these decisions were saved. Review a fresh run.')
            restored = remap_restored_sheets(self, saved)
            self.state, self.history = restored or (saved['decisions'], saved.get('history', []))
            self.validate(self.state)
            for state in self.history:
                self.validate(state)
            self.review_context = None if restored else saved.get('review_context')

    def validate(self, state):
        if not {'continuations', 'absences'} <= set(state) or set(state) - {'continuations', 'absences', 'ends', 'missing_packets', 'packet_order'}:
            raise ValueError('Invalid saved review decisions.')
        for name, group in state.items():
            if name == 'packet_order':
                if not isinstance(group, dict):
                    raise ValueError('Invalid packet order.')
                active = self.state
                self.state = state
                try:
                    expected = {}
                    for packet in self.packets():
                        first = self.sheets[packet[0]]
                        scope = f"{category_key(first['category'])}:{first['round']}"
                        expected.setdefault(scope, []).append(packet[0])
                    for scope, order in group.items():
                        if (scope not in expected or not isinstance(order, list)
                                or any(type(n) is not int for n in order)
                                or sorted(order) != sorted(expected[scope])):
                            raise ValueError('Packet order must include every packet in that round exactly once.')
                finally:
                    self.state = active
                continue
            if name == 'missing_packets':
                if not isinstance(group, dict):
                    raise ValueError('Invalid missing-packet decisions.')
                scopes = {(category_key(p['category']), p['round']) for p in self.report.get('inputs', [])}
                for key, note in group.items():
                    try:
                        category, number, board, slot = key.split(':')
                        number, board, slot = int(number), int(board), int(slot)
                    except (ValueError, TypeError) as exc:
                        raise ValueError('Invalid missing-packet position.') from exc
                    if (category, number) not in scopes or board < 1 or slot not in (1, 2) or not isinstance(note, str) or not note.strip():
                        raise ValueError('Missing packets require a selected round, board, slot 1/2, and evidence note.')
                continue
            if not isinstance(group, dict) or any(type(v) is not bool for v in group.values()):
                raise ValueError('Review answers must be explicit yes/no decisions.')
        if any(key not in self.pairs for key in state['continuations']):
            raise ValueError('Saved continuation does not match a valid adjacent pair.')
        if any(key not in self.ends for key in state.get('ends', {})):
            raise ValueError('Saved end-of-source answer does not match a final sheet.')
        active = self.state
        self.state = state
        try:
            if any(key not in self.absence_candidates() for key in state['absences']):
                raise ValueError('Saved absence decision is not eligible for this packet.')
        finally:
            self.state = active

    def packets(self):
        packets = []
        for sheet in self.report['sheets']:
            if packets and self.state['continuations'].get(str(packets[-1][-1])) is True:
                previous = packets[-1][-1]
                if self.pairs.get(str(previous)) != sheet['sequence']:
                    raise ValueError('Continuation neighbor no longer matches.')
                packets[-1].append(sheet['sequence'])
            else:
                packets.append([sheet['sequence']])
        return packets

    def absence_candidates(self):
        candidates = {}
        if self.page_review.pending():
            return candidates
        incomplete = self.report['status'] in {'running', 'cancelled', 'failed'} or bool(self.report['errors'])
        gaps = {(p['source_index'], p['page_number']) for p in self.report['pages'] if p['warnings']}
        for packet in self.packets():
            if len(packet) != 1 or incomplete:
                continue
            seq = packet[0]
            sheet = self.sheets[seq]
            value = sheet['fullness']
            if value['status'] not in {'measured', 'human_reviewed'} or not value['looks_nearly_empty'] or value['looks_full']:
                continue
            if (sheet['source_index'], sheet['page_number']) in gaps:
                continue
            previous = self.sheets.get(seq - 1)
            if previous and not previous.get('placeholder') and previous['source_index'] == sheet['source_index']:
                if (previous['fullness']['status'] not in {'measured', 'human_reviewed'}
                        or (previous['source_index'], previous['page_number']) in gaps
                        or not adjacent_in_review(self.report, previous, sheet)):
                    continue
                if str(seq - 1) in self.pairs and self.state['continuations'].get(str(seq - 1)) is not False:
                    continue
            candidates[str(seq)] = sheet
        return candidates

    def current_snapshot(self):
        """Completion readers use committed page marks and committed game answers."""
        disk = self.path.read_bytes() if self.path.exists() else None
        if disk != self.disk or self.page_review.current_snapshot() is not self.page_review:
            return ReviewSession(self.directory)
        return self

    def blockers(self):
        current = self.current_snapshot()
        if current is not self:
            return current.blockers()
        items = [f'Page {key}: sheet crop / quality review required.' for key in self.page_review.pending()]
        if self.report['status'] in {'running', 'cancelled', 'failed'} or self.report['errors']:
            items.append('Detection run is incomplete or has errors.')
        for page in self.report['pages']:
            if page['warnings']:
                items.append(f"{Path(page['source_pdf']).name}, page {page['page_number']}: " + ' '.join(page['warnings']))
        for prompt in self.prompts:
            if prompt.get('context') == 'source_end':
                if self.state.get('ends', {}).get(str(prompt['sequence'])) is not True:
                    items.append(f"Sheet sequence {prompt['sequence']}: confirm the game ends here, or recover its missing continuation.")
                continue
            if prompt['kind'] == 'grid_uncertain' or (prompt['kind'] == 'possible_continuation' and prompt['next_sequence'] is None):
                items.append(f"Sheet sequence {prompt['sequence']}: open detection-page review to resolve its crop and board area."
                             if prompt['kind'] == 'grid_uncertain' else
                             f"Sheet sequence {prompt['sequence']}: continuation neighbor is missing; review the source page.")
        return items

    def save(self):
        page_disk = self.page_review.path.read_bytes() if self.page_review.path.exists() else b''
        if hashlib.sha256(self.manifest_path.read_bytes() + page_disk).hexdigest() != self.fingerprint:
            raise ValueError('Detection output changed. Reopen the review before saving.')
        current = self.path.read_bytes() if self.path.exists() else None
        if current != self.disk:
            raise ValueError('Another review window changed these decisions. Close and reopen this window.')
        pending = self.pending_count()
        if self.review_context is None:
            self.review_context = snapshot(self)
        data = {'schema_version': 2, 'source_sha256': self.fingerprint,
                'review_context': self.review_context,
                'decisions': self.state, 'history': self.history,
                'status': 'needs_review' if pending or self.blockers() else 'reviewed',
                'pending_decisions': pending, 'blockers': self.blockers(),
                'packets': [{'sheet_sequences': packet, 'source_index': self.sheets[packet[0]]['source_index'],
                             'quality': 'low_quality' if any(self.sheets[n].get('quality') == 'low_quality' for n in packet) else 'unresolved' if any(self.sheets[n].get('placeholder') for n in packet) else 'detected',
                             'absence_or_early_end': ('confirmed' if self.state['absences'][str(packet[0])] else 'rejected')
                             if str(packet[0]) in self.state['absences'] else 'unconfirmed'} for packet in self.packets()]}
        raw = (json.dumps(data, indent=2) + '\n').encode('utf-8')
        temp = self.path.with_suffix('.json.tmp')
        temp.write_bytes(raw)
        temp.replace(self.path)
        self.disk = raw

    def decide(self, kind, sequence, answer):
        if self.page_review.pending():
            raise ValueError('Resolve detection pages before continuation or absence review.')
        if type(answer) is not bool:
            raise ValueError('Choose yes or no explicitly.')
        key = str(sequence)
        candidates = {'continuations': self.pairs, 'absences': self.absence_candidates(), 'ends': self.ends}
        if kind not in candidates or key not in candidates[kind]:
            raise ValueError('This sheet is not eligible for that decision.')
        if self.state.get(kind, {}).get(key) is answer:
            return
        before = deepcopy(self.state)
        self.history.append(before)
        self.state.setdefault(kind, {})[key] = answer
        if kind == 'continuations':
            # A changed packet context invalidates prior absence confirmations.
            self.state['absences'] = {}
            self.state.pop('packet_order', None)
        try:
            self.save()
        except Exception:
            self.state = self.history.pop()
            raise

    def pending_count(self):
        current = self.current_snapshot()
        if current is not self:
            return current.pending_count()
        return sum(len(set(keys) - set(self.state.get(kind, {}))) for kind, keys in
                   [('continuations', self.pairs), ('absences', self.absence_candidates()), ('ends', self.ends)])

    def set_missing_packet(self, category, round_number, board, slot, note):
        """Explicit missing source slot, separate from a blank sheet that still exports."""
        if self.page_review.pending():
            raise ValueError('Resolve detection pages before confirming a missing packet.')
        key = missing_packet_key(category, round_number, board, slot)
        before = deepcopy(self.state)
        missing = self.state.setdefault('missing_packets', {})
        if note is None:
            missing.pop(key, None)
        else:
            missing[key] = note
        try:
            self.validate(self.state)
            self.history.append(before)
            self.save()
        except Exception:
            if self.history and self.history[-1] is before:
                self.history.pop()
            self.state = before
            raise

    def set_packet_order(self, category, round_number, order):
        if self.page_review.pending() or self.pending_count():
            raise ValueError('Complete sheet and game review before correcting packet order.')
        before = deepcopy(self.state)
        scope = f'{category_key(category)}:{round_number}'
        self.state.setdefault('packet_order', {})[scope] = list(order)
        try:
            self.validate(self.state)
            self.history.append(before)
            self.save()
        except Exception:
            if self.history and self.history[-1] is before:
                self.history.pop()
            self.state = before
            raise

    def undo(self):
        if not self.history:
            return
        current = self.state
        self.state = self.history.pop()
        try:
            self.save()
        except Exception:
            self.history.append(self.state)
            self.state = current
            raise
