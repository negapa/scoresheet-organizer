"""Reserve missing slots and resolve detection failures before game review."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
from uuid import uuid4

from PIL import Image

from .pdf_io import render_pdf
from .manual_crop import needs_quality_review, warp_region, board_box, reading_order, overlap_fraction


def page_key(page):
    return f"{page['source_index']}:{page['page_number']}"


def placeholder(page, crop):
    return {k: page[k] for k in ('source_index', 'source_pdf', 'category', 'round', 'page_number')} | {
        'sheet_index': 0, 'placeholder': True, 'quality': 'unresolved — no table detected',
        'crop': crop, 'normalized': None,
        'fullness': {'status': 'placeholder', 'looks_full': False, 'looks_nearly_empty': False}}


class PageReview:
    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        self.raw = (self.directory / 'run.json').read_bytes()
        self.report = json.loads(self.raw)
        self.path = self.directory / 'page_review.json'
        self.disk = self.path.read_bytes() if self.path.exists() else None
        self.fingerprint = hashlib.sha256(self.raw).hexdigest()
        self.uncertain_pages = {page_key(s) for s in self.report['sheets'] if needs_quality_review(s)}
        self.pages = {page_key(p): p for p in self.report['pages']}
        self.required_pages = {page_key(p) for p in self.report['pages']
                               if p.get('warnings') or p.get('sheet_count') == 0 or page_key(p) in self.uncertain_pages}
        self.decisions = {}
        if self.disk:
            data = json.loads(self.disk)
            if data['source_sha256'] != self.fingerprint:
                raise ValueError('Detection changed since page review. Use a fresh run.')
            self.decisions = data['decisions']
            for key, value in self.decisions.items():
                self.validate(key, **value)

    def validate(self, key, resolution, count, after, note, regions=None, merge_mode=None, partial=False, inventory_complete=None):
        if key not in self.pages or resolution not in {'low_quality', 'not_game', 'detected_correct', 'other'}:
            raise ValueError('Invalid detection-page decision.')
        detected = self.pages[key].get('sheet_count', 0)
        positions = after if isinstance(after, list) else [after]
        if type(count) is not int or not positions or any(type(p) is not int or not 0 <= p <= detected for p in positions):
            raise ValueError('Choose where the missing slots belong among detected sheets.')
        if resolution == 'low_quality' and not 1 <= count <= 100:
            raise ValueError('Confirm the number of missing board slots (at least one).')
        if isinstance(after, list) and (len(after) != count or after != sorted(after)):
            raise ValueError('List one insertion position per missing slot, in page order (for example 0,2).')
        if resolution == 'not_game' and detected:
            raise ValueError('A page with detected sheets cannot be excluded here.')
        if resolution == 'detected_correct' and not detected:
            raise ValueError('No detected sheets exist on this page.')
        if resolution in {'detected_correct', 'not_game'} and key in self.uncertain_pages:
            raise ValueError('Resolve each uncertain sheet with a crop and board-number area.')
        if regions is not None:
            if resolution != 'low_quality' or not regions:
                raise ValueError('At least one approved sheet region is required.')
            for region in regions:
                board_box(region['board_bbox'])
                for field in ('crop', 'normalized'):
                    path = (self.directory / region[field]).resolve()
                    if not path.is_relative_to(self.directory) or not path.is_file():
                        raise ValueError('Manual crop is missing or outside this run.')
            if merge_mode is not None:
                if merge_mode != 'sheet_replacements':
                    raise ValueError('Unknown crop merge mode.')
                originals = {s['sheet_index']: s for s in self.original_sheets(key)}
                targets = [r.get('replaces_sheet_index') for r in regions if r.get('replaces_sheet_index') is not None]
                if len(targets) != len(set(targets)) or any(t not in originals or not needs_quality_review(originals[t]) for t in targets):
                    raise ValueError('A manual region must replace one uncertain sheet, at most once.')
                if not partial and any(needs_quality_review(s) and i not in targets for i, s in originals.items()):
                    raise ValueError('Each uncertain sheet still needs a quality answer; detected sheets are preserved.')
        if resolution == 'other' and not note.strip():
            raise ValueError('Describe what needs resolving; the reserved slot stays pending.')

    def current_snapshot(self):
        """Read committed marks without advancing a stale editor's write token."""
        if (self.directory / 'run.json').read_bytes() != self.raw:
            raise ValueError('Detection changed. Reopen this run.')
        disk = self.path.read_bytes() if self.path.exists() else None
        return self if disk == self.disk else PageReview(self.directory)

    def pending(self):
        current = self.current_snapshot()
        if current is not self:
            return current.pending()
        return [k for k in self.pages if (k in self.required_pages or k in self.decisions) and not (
            self.decisions.get(k, {}).get('resolution') in {'not_game', 'detected_correct'}
            or (bool(self.decisions.get(k, {}).get('regions')) and self.decisions[k].get('inventory_complete', True) and not any(
                needs_quality_review(s) for s in self.uncovered_originals(k))))]

    def uncovered_originals(self, key):
        regions = self.decisions.get(key, {}).get('regions', [])
        if self.decisions.get(key, {}).get('merge_mode') == 'sheet_replacements':
            covered = {r.get('replaces_sheet_index') for r in regions}
        else:
            covered = set()
            for r in regions:
                matches = self.overlapping_sheets(key, r['corners'])
                if len(matches) == 1:
                    covered.add(matches[0])
        return [s for s in self.original_sheets(key) if s['sheet_index'] not in covered]

    def decide(self, key, resolution, count=1, after=0, note='', regions=None, merge_mode=None, partial=False, inventory_complete=None):
        self.validate(key, resolution, count, after, note, regions, merge_mode, partial, inventory_complete)
        if (self.directory / 'run.json').read_bytes() != self.raw or (self.path.read_bytes() if self.path.exists() else None) != self.disk:
            raise ValueError('Review inputs changed in another window. Reopen this run.')
        if resolution == 'low_quality':
            target = self.directory / f"reserved_page_{key.replace(':', '_')}.png"
            if not target.exists():
                page = self.pages[key]
                pages = render_pdf(page['source_pdf'], dpi=self.report.get('dpi', 150), pages=[page['page_number']])
                try:
                    Image.fromarray(next(pages).image).save(target)
                finally:
                    pages.close()
        decisions = deepcopy(self.decisions)
        decisions[key] = dict(resolution=resolution, count=count, after=after, note=note)
        if regions is not None:
            decisions[key]['regions'] = regions
        if merge_mode is not None:
            decisions[key]['merge_mode'] = merge_mode
        if partial:
            decisions[key]['partial'] = True
        if inventory_complete is not None:
            decisions[key]['inventory_complete'] = inventory_complete
        if decisions == self.decisions:
            return
        data = {'source_sha256': self.fingerprint, 'decisions': decisions}
        raw = (json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
        temp = self.path.with_suffix('.json.tmp')
        temp.write_bytes(raw)
        for previous_review in self.directory.glob('manual_review*.json'):
            if 'before_page_change_' not in previous_review.name:
                previous_review.replace(self.directory / f'manual_review_before_page_change_{uuid4().hex[:12]}.json')
        temp.replace(self.path)
        self.disk, self.decisions = raw, decisions

    def mark_detected(self, key, sheet_index, content):
        """Main-review marking: retain the detected crop and pipeline board calibration."""
        if content not in {'full', 'empty', 'other'}:
            raise ValueError('Choose a sheet marking answer.')
        original = next(s for s in self.original_sheets(key) if s['sheet_index'] == sheet_index)
        if not needs_quality_review(original):
            raise ValueError('This detected sheet needs no marking.')
        from .presets import preset_for_format
        board_box = preset_for_format('notch').board_box_px()
        geometry = next(r for r in self.detected_regions(key) if r['sheet_index'] == sheet_index)
        decision = self.decisions.get(key, {})
        legacy = bool(decision.get('regions')) and not decision.get('merge_mode')
        regions = [deepcopy(r) for r in decision.get('regions', [])
                   if (self.overlapping_sheets(key, r['corners']) != [sheet_index] if legacy
                       else r.get('replaces_sheet_index') != sheet_index)]
        marked = dict(sheet_index=sheet_index, replaces_sheet_index=sheet_index,
                            crop=original['crop'], normalized=original['normalized'], corners=geometry['corners'],
                            board_bbox=original.get('board_bbox', board_box), quality='low_quality', content=content,
                            fullness=dict(status='human_reviewed', looks_full=content == 'full', looks_nearly_empty=content == 'empty'))
        regions = self.insert_regions(regions, [marked]) if legacy else regions + [marked]
        inventory = decision.get('inventory_complete', not bool(self.pages[key].get('warnings')))
        self.decide(key, 'low_quality', count=len(regions), regions=regions,
                    merge_mode=None if legacy else 'sheet_replacements', partial=True, inventory_complete=inventory)

    @staticmethod
    def insert_regions(existing, additions):
        """Insert new regions in reading order without undoing explicit old ordering."""
        ordered = list(existing)
        ranked = reading_order(ordered + additions)
        ranks = {id(r): i for i, r in enumerate(ranked)}
        for region in reading_order(additions):
            position = next((i for i, old in enumerate(ordered) if ranks[id(old)] > ranks[id(region)]), len(ordered))
            ordered.insert(position, region)
        return [dict(region, sheet_index=i) for i, region in enumerate(ordered, 1)]

    def confirm_inventory(self, key):
        decision = self.decisions.get(key, {})
        if decision.get('regions'):
            self.decide(key, **(decision | {'inventory_complete': True}))
        elif key in self.uncertain_pages:
            # No missing sheets does not answer unresolved sheet-content questions.
            self.decide(key, 'other', note='No additional sheets on this page.', inventory_complete=True)
        else:
            self.approve_regions(key, [])

    def original_sheets(self, key):
        return [s for s in self.report['sheets'] if page_key(s) == key and not s.get('placeholder')]

    def detected_regions(self, key):
        page = self.pages[key]
        if not page.get('metadata'):
            return []
        metadata = json.loads((self.directory / page['metadata']).read_text(encoding='utf-8'))
        return [dict(sheet_index=s['sheet_index'], corners=s['source_corners']) for s in metadata['sheets']]

    def overlapping_sheets(self, key, corners):
        matches = []
        for region in self.detected_regions(key):
            if overlap_fraction(corners, region['corners']) > .5:
                matches.append(region['sheet_index'])
        return matches

    def region_target(self, key, corners):
        """Identify a replaced detector region; reject drawing over confident siblings."""
        matches = self.overlapping_sheets(key, corners)
        originals = {s['sheet_index']: s for s in self.original_sheets(key)}
        if len(matches) > 1:
            raise ValueError('Select one scoresheet per box.')
        if matches and not needs_quality_review(originals[matches[0]]):
            raise ValueError('This sheet is already detected confidently and will be kept automatically.')
        return matches[0] if matches else None

    def approve_regions(self, key, regions, note='', append=False, partial=False, inventory_complete=True):
        """Replace uncertain originals in place; keep every confident sibling unchanged."""
        if key not in self.pages:
            raise ValueError('Unknown page.')
        if not regions:
            self.decide(key, 'detected_correct' if self.original_sheets(key) else 'not_game', note=note)
            return
        regions = reading_order(deepcopy(regions))
        for i, region in enumerate(regions):
            if any(overlap_fraction(region['corners'], other['corners']) > .5 for other in regions[:i]):
                raise ValueError('Mark each sheet at most once; these boxes overlap.')
        page = self.pages[key]
        pages = render_pdf(page['source_pdf'], dpi=self.report.get('dpi', 150), pages=[page['page_number']])
        try:
            rgb = next(pages).image
        finally:
            pages.close()
        prepared = []
        for region in regions:
            target = self.region_target(key, region['corners'])
            if region.get('replaces_sheet_index') is not None and region['replaces_sheet_index'] != target:
                raise ValueError('The corrected boundary no longer matches its original sheet.')
            region['replaces_sheet_index'] = target
            box = board_box(region.get('board_bbox'))
            normalized = warp_region(rgb, region['corners'])
            if region.get('quality') not in {'detected', 'low_quality'}:
                raise ValueError('Confirm the quality of each sheet.')
            if region.get('content') not in {'full', 'other', 'empty'}:
                raise ValueError('Confirm whether each sheet is full, nearly empty, or neither.')
            prepared.append((region, box, normalized))
        saved = []
        for index, (region, box, normalized) in enumerate(prepared, 1):
            filename = f'manual_{uuid4().hex}.png'
            Image.fromarray(normalized).save(self.directory / filename)
            saved.append(dict(sheet_index=index, crop=filename, normalized=filename,
                replaces_sheet_index=region['replaces_sheet_index'],
                board_bbox=box, corners=region['corners'], quality=region['quality'],
                content=region['content'], fullness=dict(status='human_reviewed',
                    looks_full=region['content'] == 'full', looks_nearly_empty=region['content'] == 'empty')))
        mode = 'sheet_replacements'
        if append:
            previous = self.decisions.get(key, {})
            existing = deepcopy(previous.get('regions', []))
            if existing and not previous.get('merge_mode'):
                saved = self.insert_regions(existing, saved)
                mode = None
            else:
                saved = existing + saved
        self.decide(key, 'low_quality', count=len(saved), note=note, regions=saved,
                    merge_mode=mode, partial=partial, inventory_complete=inventory_complete)

    def effective_report(self):
        current = self.current_snapshot()
        if current is not self:
            return current.effective_report()
        report = deepcopy(self.report)
        if not self.pages:
            return report
        by_page = {}
        for s in report['sheets']:
            by_page.setdefault(page_key(s), []).append(s)
        ordered = []
        pending = set(self.pending())
        for page in report['pages']:
            key = page_key(page)
            sheets = [s for s in by_page.get(key, []) if not s.get('placeholder')]
            decision = self.decisions.get(key, {})
            resolution = decision.get('resolution')
            if key in self.pages:
                if decision.get('regions'):
                    identity = {k: page[k] for k in ('source_index', 'source_pdf', 'category', 'round', 'page_number')}
                    regions = decision['regions']
                    if decision.get('merge_mode') == 'sheet_replacements':
                        replacements = {r['replaces_sheet_index']: r for r in regions if r.get('replaces_sheet_index') is not None}
                        sheets = [identity | deepcopy(replacements[s['sheet_index']]) | {'sheet_index': s['sheet_index']}
                                  if s['sheet_index'] in replacements else s for s in sheets]
                        additions = [identity | deepcopy(r) for r in regions if r.get('replaces_sheet_index') is None]
                        if additions:
                            geometry = {r['sheet_index']: r['corners'] for r in self.detected_regions(key)}
                            # Sort only when adding a missing sheet. Replacements retain their original slot.
                            wrappers = [dict(corners=s.get('corners', geometry.get(s['sheet_index'])), sheet=s) for s in sheets]
                            wrappers += [dict(corners=s['corners'], sheet=s) for s in additions]
                            sheets = [r['sheet'] for r in reading_order(wrappers)]
                            next_index = max((s['sheet_index'] for s in self.original_sheets(key)), default=0)
                            for s in sheets:
                                if any(s is a for a in additions):
                                    next_index += 1
                                    s['sheet_index'] = next_index
                    else:
                        # Previously saved whole-page edits retain their explicit approved order.
                        sheets = [identity | deepcopy(region) for region in regions]
                        uncovered = deepcopy(self.uncovered_originals(key))
                        if uncovered:
                            next_index = max((s['sheet_index'] for s in self.original_sheets(key)), default=0)
                            for sheet in sheets:
                                matches = self.overlapping_sheets(key, sheet['corners'])
                                if len(matches) == 1:
                                    sheet['sheet_index'] = matches[0]
                                else:
                                    next_index += 1
                                    sheet['sheet_index'] = next_index
                            geometry = {r['sheet_index']: r['corners'] for r in self.detected_regions(key)}
                            wrappers = [dict(corners=s['corners'], sheet=s) for s in sheets]
                            wrappers += [dict(corners=geometry[s['sheet_index']], sheet=s) for s in uncovered]
                            sheets = [r['sheet'] for r in reading_order(wrappers)]
                elif resolution == 'not_game':
                    sheets = []
                    page['excluded_non_game'] = True
                elif resolution != 'detected_correct' and not decision.get('inventory_complete') and (page.get('warnings') or not sheets):
                    count = decision.get('count', 1) if resolution == 'low_quality' else 1
                    after = decision.get('after', len(sheets)) if resolution == 'low_quality' else len(sheets)
                    missing = []
                    for _ in range(count):
                        s = placeholder(page, f"reserved_page_{key.replace(':', '_')}.png")
                        s['quality'] = 'low_quality' if resolution == 'low_quality' else 'unresolved — no table detected'
                        s['page_review_note'] = decision.get('note', '')
                        missing.append(s)
                    positions = after if isinstance(after, list) else [after] * count
                    for offset, (position, sheet) in enumerate(zip(positions, missing)):
                        sheets.insert(position + offset, sheet)
                if key not in pending:
                    page['warnings'] = []
            ordered.extend(sheets)
        counts = {}
        for number, sheet in enumerate(ordered, 1):
            counts[sheet['source_index']] = counts.get(sheet['source_index'], 0) + 1
            sheet['sequence'] = number
            sheet['source_sequence'] = counts[sheet['source_index']]
        report['sheets'] = ordered
        if report.get('stage', 0) >= 3:
            from .fullness import review_prompts
            report['fullness_prompts'] = review_prompts(report)
        return report
