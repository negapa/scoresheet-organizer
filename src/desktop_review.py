"""Editable review document, independent of widgets and detector output.

Physical IDs survive crop edits and page reordering. Native drafts and category
exports are separate from legacy review files and never rewrite run.json.
"""
from collections import OrderedDict
from contextlib import contextmanager
from copy import deepcopy
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import tempfile
from uuid import uuid4

import cv2
import numpy as np

from .presets import preset_for_format
from .manual_crop import board_box, needs_quality_review, reading_order, warp_region, overlap_fraction, trim_warp_padding
from .page_review import PageReview, page_key
from .pdf_io import render_pdf
from .review import ReviewSession
from .review_storage import digest_file


@lru_cache(maxsize=4096)
def _remeasure_rcf_crop(path, modified_ns, table, grid_start):
    """Reuse compact evidence across app restarts, invalidating changed crops."""
    from .rcf_fullness import measure_rcf_rows
    source = Path(path)
    signature = hashlib.sha256(json.dumps(['rcf-review-v1', modified_ns, source.stat().st_size,
                                          table, grid_start]).encode()).hexdigest()
    cache = source.with_suffix('.review-measurement.json')
    try:
        saved = json.loads(cache.read_text(encoding='utf-8'))
        if saved['signature'] == signature and isinstance(saved['measurement'].get('status'), str):
            return saved['measurement']
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    image = cv2.imread(path)
    if image is None:
        return None
    measurement = measure_rcf_rows(cv2.cvtColor(image, cv2.COLOR_BGR2RGB), table, grid_start)
    compact = {k: v for k, v in measurement.items() if k != 'rows'}
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=cache.parent,
                                         suffix='.tmp', delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(dict(signature=signature, measurement=compact), handle)
        temporary.replace(cache)
    except OSError:  # Read-only runs still open; caching is only an optimization.
        pass
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
    return compact


def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    temporary.replace(path)


from .rcf_group_model import RCFGroupingMixin


class DesktopReview(RCFGroupingMixin):
    FORMAT = 'scoresheet-desktop-review-v1'

    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        self.pages_review = PageReview(self.directory)
        self.report = self.pages_review.effective_report()
        self._source_pages = {page_key(p): p for p in self.report['pages']}
        self.fingerprint = hashlib.sha256(self.pages_review.raw + (self.pages_review.disk or b'')).hexdigest()
        self.path = self.directory / 'desktop_review.json'
        self.history, self.future = [], []
        self.images = OrderedDict()
        self.crop_images = OrderedDict()
        self.calibration = preset_for_format('notch').board_box_px()
        self.state = dict(order=list(self.pages), sheets={}, inventory={})
        legacy = ReviewSession(directory)
        # Older runs predate printed-number evidence. Analyze their existing crops,
        # without rewriting detector output or discarding saved review decisions.
        from .rcf_fullness import RCF_MEASUREMENT_VERSION
        remeasured_headers = {}
        for detected in self.report['sheets']:
            fullness = detected.get('fullness', {})
            if fullness.get('status') in {'measured', 'human_reviewed'} and 'filled_moves' in fullness:
                fullness['looks_full'] = set(range(1,61)) <= set(fullness['filled_moves'])
            if detected.get('form_format') != 'rcf' or not detected.get('normalized_table'):
                continue
            if ('Header layout uncertain' in detected.get('review_reasons', []) or
                    detected.get('fullness', {}).get('status') == 'grid_uncertain'):
                crop = self.directory / detected['normalized']
                measurement = (_remeasure_rcf_crop(str(crop), crop.stat().st_mtime_ns,
                    tuple(tuple(point) for point in detected['normalized_table']),
                    detected.get('grid_start_fraction', .16))
                    if fullness.get('analysis_version') != RCF_MEASUREMENT_VERSION and crop.exists() else None)
                if measurement is not None:
                    detected['fullness'] = deepcopy(measurement)
                    remeasured_headers[f"{page_key(detected)}:{detected['sheet_index']}"] = detected['fullness']
                detected['review_reasons'] = [r for r in detected.get('review_reasons', []) if r != 'Header layout uncertain']
        numbered_scopes = set()
        pending_pages = set(self.pages_review.pending())
        sheets_by_page = {}
        for sheet in self.report['sheets']:
            sheets_by_page.setdefault(page_key(sheet), []).append(sheet)
        for key, page in self.pages.items():
            geometry = {r['sheet_index']: r['corners'] for r in self.pages_review.detected_regions(key)}
            # Sheet-content uncertainty is not evidence of missing inventory.
            # Marking all detected sheets must resolve a page without an extra
            # inventory confirmation when the detector found no page-level gap.
            self.state['inventory'][key] = (key not in pending_pages or
                (not page.get('warnings') and bool(self.pages_review.original_sheets(key))))
            for sheet in sheets_by_page.get(key, []):
                if page_key(sheet) != key or sheet.get('placeholder'):
                    continue
                sequence = str(sheet['sequence'])
                continuation = legacy.state['continuations'].get(sequence, sheet['fullness'].get('looks_full', False) and (sheet['category'],sheet['round']) not in numbered_scopes)
                single = bool(legacy.state.get('ends', {}).get(sequence) or legacy.state['absences'].get(sequence))
                reviewed = (not needs_quality_review(sheet) and not sheet['fullness'].get('looks_full')
                            and not sheet['fullness'].get('looks_nearly_empty'))
                reviewed |= sequence in legacy.state['continuations'] or single
                identity = f"{key}:{sheet['sheet_index']}"
                self.state['sheets'][identity] = dict(id=identity, page=key, corners=sheet.get('corners', geometry.get(sheet['sheet_index'])),
                    board_bbox=sheet.get('board_bbox', self.calibration), normalized=sheet.get('normalized'),
                    form_format=sheet.get('form_format', page.get('form_format', 'notch')),
                    normalized_table=sheet.get('normalized_table'), normalized_paper=sheet.get('normalized_paper'),
                    grid_start_fraction=sheet.get('grid_start_fraction'), review_reasons=sheet.get('review_reasons', []), first_move=sheet.get('fullness',{}).get('first_move',{}),
                    original=True, empty=False, edited=False, continuation=bool(continuation and not single),
                    single=single, reviewed=bool(reviewed), position=float(sheet['sheet_index']))
        from .page_coverage import LOW_COVERAGE, PageCheckCache, page_coverage
        page_checks = PageCheckCache(self.directory)
        self.page_sizes = page_checks.page_sizes(self.pages, self.report.get('dpi', 150))
        try:
            self.page_coverage = page_coverage(
                {k: [s for s in self.state['sheets'].values() if s['page'] == k] for k in self.pages},
                self.page_sizes)
        except Exception:      # a missing source PDF must not stop the review from opening
            self.page_coverage = {}
        from .page_coverage import UNCOVERED_INK, uncovered_ink
        self.page_uncovered = {}
        for key, covered in self.page_coverage.items():
            # Sheets covering under half the page are only suspicious if the rest of the page is not blank.
            if covered < LOW_COVERAGE and self.pages[key].get('form_format') == 'rcf':
                outlines = [s['corners'] for s in self.state['sheets'].values() if s['page'] == key and not s['empty']]
                try:
                    ink = page_checks.uncovered(key, self.pages[key], outlines, self.report.get('dpi', 150),
                                                lambda key=key, outlines=outlines: uncovered_ink(self.pages[key], outlines, self.report.get('dpi', 150)))
                except Exception:
                    ink = UNCOVERED_INK       # cannot look: ask, as before
                self.page_uncovered[key] = round(ink, 3)
                if ink >= UNCOVERED_INK:
                    self.state['inventory'][key] = False     # something else is on the page: a sheet may be missing
        page_checks.save()
        if self.path.exists():
            saved = json.loads(self.path.read_text(encoding='utf-8'))
            if saved.get('fingerprint') != self.fingerprint:
                raise ValueError('The saved native review belongs to different detection data. Open its original run.')
            self.validate(saved['state'])
            self.state = saved['state']
        for detected in self.report['sheets']:
            identity = f"{page_key(detected)}:{detected['sheet_index']}"
            sheet = self.state['sheets'].get(identity)
            if sheet is not None and not sheet.get('first_move'):
                sheet['first_move'] = detected.get('fullness',{}).get('first_move',{})
        for sheet in self.state['sheets'].values():
            if sheet['single'] and not sheet['empty'] and not sheet.get('automatic_single'):
                sheet.setdefault('single_board',True)
            if sheet.get('form_format') == 'rcf' and sheet.get('normalized_table'):
                sheet['review_reasons'] = [r for r in sheet.get('review_reasons', []) if r != 'Header layout uncertain']
                measurement = remeasured_headers.get(sheet['id'])
                if measurement and not sheet['edited'] and sheet.get('first_move', {}).get('status') != 'manual':
                    sheet['first_move'] = measurement.get('first_move', {})
                    if (measurement['status'] == 'measured' and not measurement.get('low_quality') and
                            not measurement['looks_full'] and not measurement['looks_nearly_empty'] and
                            measurement.get('first_move', {}).get('status') != 'uncertain' and not sheet['review_reasons']):
                        sheet['reviewed'] = True
            if sheet.get('form_format') == 'rcf' and sheet.get('normalized_table') is not None:
                from .rcf_detection import board_area
                table = sheet['normalized_table']
                legacy_box = [0, 0, 1000, int(np.floor(table[0][1]))]
                bottom = legacy_box[3]
                narrow_box = [int(np.ceil(table[0][0])), max(0, bottom-80),
                              int(np.floor(table[1][0]))+1, bottom]
                if sheet.get('board_bbox') in (legacy_box, narrow_box):
                    sheet['board_bbox'] = board_area(table)
            if sheet.get('form_format')=='rcf' and sheet.get('board_override') is not None:
                if sheet.get('board_pin_source') is None and sheet.get('board_pin')==sheet['board_override']:
                    sheet.pop('board_pin',None)  # Stage-2 automatic migration, not a new edit.
        from .fullness import paired_page_continuation_links, equal_move_page_sheets, surrounded_nonfull_page_sheets
        measurements = {f"{page_key(s)}:{s['sheet_index']}": s.get('fullness', {}) for s in self.report['sheets']}
        from .rcf_fullness import confident_continuation
        for sheet in self.state['sheets'].values():
            measurement = measurements.get(sheet['id'], {})
            if (sheet.get('first_move', {}).get('status') == 'uncertain' and
                    measurement.get('status') == 'measured' and not measurement.get('low_quality') and
                    not measurement.get('looks_full') and not measurement.get('looks_nearly_empty') and
                    not sheet.get('review_reasons')):
                sheet['reviewed'] = True
            if not confident_continuation(sheet.get('first_move', {})):
                sheet.pop('first_move', None)
        from .auto_decisions import AUTO_MIN_CONFIDENCE, rule_confidence, page_keys, describe
        report_sheets = self.report['sheets']
        standalone = surrounded_nonfull_page_sheets(report_sheets)
        for source, page, index in standalone:
            sheet = self.state['sheets'].get(f'{source}:{page}:{index}')
            if not sheet:
                continue
            peers = self.sheets_on(sheet['page'])
            if len(peers) != 2 or any(s['empty'] or s['edited'] or s['single'] or s['continuation'] or
                    s.get('packet_parent') or s.get('first_move', {}).get('value') == 61 for s in peers):
                continue
            confidence = rule_confidence(report_sheets, page_keys(report_sheets, source, {page, page - 1}))
            if confidence < AUTO_MIN_CONFIDENCE:
                continue  # borderline ink measurements: leave this page for the user
            if not any(s.get('review_reasons') for s in peers):
                for member in peers:
                    member.update(reviewed=True, standalone_board=True, automatic_marking='three_nonfull_pages',
                                  automatic_rule='three_nonfull_pages', automatic_confidence=confidence,
                                  automatic_reasons=describe('three_nonfull_pages', confidence)['reasons'])
                    if member.get('first_move', {}).get('value') is None:
                        member['first_move'] = dict(member.get('first_move', {}), value=1, status='page_context')
        equal_moves = equal_move_page_sheets(report_sheets)
        for source, page, index in equal_moves:
            sheet = self.state['sheets'].get(f'{source}:{page}:{index}')
            if not sheet or sheet['empty'] or sheet['edited'] or sheet['single'] or (sheet['continuation'] and sheet['reviewed']):
                continue
            peers = self.sheets_on(sheet['page'])
            if len(peers) == 2 and not any(s['empty'] or s['edited'] for s in peers) and not sheet.get('review_reasons'):
                confidence = rule_confidence(report_sheets, page_keys(report_sheets, source, {page}))
                if confidence < AUTO_MIN_CONFIDENCE:
                    continue
                sheet.update(continuation=False, single=False, reviewed=True, automatic_marking='equal_page_moves',
                             automatic_rule='equal_page_moves', automatic_confidence=confidence,
                             automatic_reasons=describe('equal_page_moves', confidence)['reasons'])
        for child_token, parent_token in paired_page_continuation_links(report_sheets).items():
            source, page, index = child_token
            child = self.state['sheets'].get(f'{source}:{page}:{index}')
            parent = self.state['sheets'].get(f'{source}:{page}:{parent_token[2]}')
            if not child or not parent:
                continue
            peers = self.sheets_on(parent['page'])
            if len(peers) != 2 or any(s['empty'] or s['edited'] for s in peers):
                continue
            was_automatic_single = child.get('automatic_single') == 'paired_page_move_gap'
            if child.get('rejected_page_parent') == parent['id']:
                continue
            if (parent['single'] or parent.get('packet_parent') or child['continuation'] or
                    (child['single'] and not was_automatic_single) or
                    (child.get('packet_parent') and child['packet_parent'] != parent['id']) or
                    any(s.get('first_move', {}).get('status') == 'uncertain' for s in peers)):
                continue
            confidence = rule_confidence(report_sheets, page_keys(report_sheets, source, {page}))
            if confidence < AUTO_MIN_CONFIDENCE:
                continue
            parent.update(continuation=True, single=False, reviewed=True,
                          automatic_continuation='paired_page_move_gap', automatic_rule='paired_page_move_gap',
                          automatic_confidence=confidence,
                          automatic_reasons=describe('paired_page_move_gap', confidence)['reasons'])
            child.pop('automatic_single', None)
            child.update(continuation=False, single=False, reviewed=True,
                         packet_parent=parent['id'], link_source='paired_page_move_gap', link_confirmed=True)
        from .auto_decisions import continuation_review_reason
        for sheet in self.state['sheets'].values():
            if sheet['empty'] or sheet.get('form_format') != 'rcf':
                continue
            if (sheet.get('review_source') == 'manual' or sheet['single'] or sheet['continuation'] or
                    sheet.get('packet_parent') or sheet.get('automatic_rule')):   # an automatic rule already decided this sheet
                sheet.pop('continuation_review', None)
                continue
            measurement = measurements.get(sheet['id'], sheet.get('fullness', {}))
            reason = continuation_review_reason(measurement)
            if reason:
                sheet['continuation_review'] = reason
            elif str(sheet.get('continuation_review', '')).startswith(('The move grid could not be measured', 'Moves reach the last rows',
                                                                      'This is a continuation sheet (moves start at 61)')):
                sheet.pop('continuation_review')   # saved by an earlier version of these rules
        self._refine_board_cells()
        self.disk = self.path.read_bytes() if self.path.exists() else None

    BOARD_CELL_VERSION = 2

    def _refine_board_cells(self):
        """Place the TABLE NO. cell of untouched WACC-style sheets from the Black band measured on each sheet.

        Runs found while this was weaker kept a fixed fallback box that landed on the logos. Each result is kept in
        board_cells_v2.json beside the run, tied to the crop image it was measured on (modified time and size), so
        reopening is instant and a replaced crop (a re-detection) is measured again. Sheets edited by hand are never touched."""
        from concurrent.futures import ThreadPoolExecutor
        from .filled_headers import locate_board_cell
        from .presets import get_preset
        cache_path = self.directory / f'board_cells_v{self.BOARD_CELL_VERSION}.json'
        try:
            cache = json.loads(cache_path.read_text(encoding='utf-8'))
            if not isinstance(cache, dict):
                cache = {}
        except (OSError, ValueError):
            cache = {}

        def eligible(sheet):
            if sheet['empty'] or sheet['edited'] or sheet.get('form_format') != 'rcf' or not sheet.get('normalized'):
                return False
            page = self.pages[sheet['page']]
            try:
                return bool(get_preset(page.get('preset_id') or 'rcf').engine_params.get('filled_header_cells'))
            except Exception:
                return False

        def signature(sheet):
            try:
                stat = (self.directory / sheet['normalized']).stat()
            except OSError:
                return None
            return [stat.st_mtime_ns, stat.st_size]

        eligible_sheets = [s for s in self.state['sheets'].values() if eligible(s)]
        signatures = {s['id']: signature(s) for s in eligible_sheets}
        todo = [s for s in eligible_sheets if signatures[s['id']] is not None
                and (not isinstance(cache.get(s['id']), dict) or cache[s['id']].get('sig') != signatures[s['id']])]

        def locate(sheet):
            image = cv2.imread(str(self.directory / sheet['normalized']))
            if image is None:
                return sheet['id'], False, None     # unreadable now: do not remember a failure
            return sheet['id'], True, locate_board_cell(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))

        if todo:
            with ThreadPoolExecutor(max_workers=4) as pool:
                for identity, readable, box in pool.map(locate, todo):
                    if readable:
                        cache[identity] = dict(sig=signatures[identity], box=box)
            try:
                atomic_json(cache_path, cache)
            except OSError:
                pass     # a read-only run folder just recomputes next time
        for sheet in eligible_sheets:
            entry = cache.get(sheet['id'])
            if isinstance(entry, dict) and entry.get('box') and entry.get('sig') == signatures[sheet['id']]:
                sheet['board_bbox'] = list(entry['box'])

    @property
    def pages(self):
        empty_pages = getattr(self, 'state', {}).get('empty_pages', {})
        return {**self._source_pages, **empty_pages} if empty_pages else self._source_pages

    @pages.setter
    def pages(self, value):
        self._source_pages = value

    def validate(self, state):
        pages = {**self._source_pages, **state.get('empty_pages', {})}
        deleted = state.get('deleted_pages', [])
        if (set(state) - {'order', 'sheets', 'inventory', 'empty_pages', 'deleted_pages'}
                or not {'order', 'sheets', 'inventory'} <= set(state)
                or len(set(state['order'])) != len(state['order'])
                or set(state['order']) != set(pages) - set(deleted)
                or not set(deleted) <= set(self._source_pages)):
            raise ValueError('Review page order does not match the detection run.')
        for key, page in state.get('empty_pages', {}).items():
            if (key in self._source_pages or page.get('source_pdf') not in {p['source_pdf'] for p in self._source_pages.values()}
                    or not page.get('empty_page')):
                raise ValueError('Invalid empty page.')
        if set(state['inventory']) != set(pages) or any(type(v) is not bool for v in state['inventory'].values()):
            raise ValueError('Invalid page-completion decisions.')
        for identity, sheet in state['sheets'].items():
            if sheet['id'] != identity or sheet['page'] not in state['order']:
                raise ValueError('A saved sheet belongs to an unknown page.')
            if any(type(sheet.get(k)) is not bool for k in ('empty', 'original', 'edited', 'continuation', 'single', 'reviewed')):
                raise ValueError('Invalid sheet markings.')
            parent = sheet.get('packet_parent')
            if parent is not None and (parent not in state['sheets'] or parent==identity or
                state['sheets'][parent]['empty'] or self.scope(state['sheets'][parent]['page']) != self.scope(sheet['page']) or state['sheets'][parent].get('packet_parent')):
                raise ValueError('Invalid continuation parent')
            if sheet.get('board_pin') is not None and (type(sheet['board_pin']) is not int or sheet['board_pin']<1):
                raise ValueError('Invalid board pin')
            if sheet.get('board_override') is not None and (type(sheet['board_override']) is not int or sheet['board_override']<1):
                raise ValueError('Invalid board-number override')
            check = sheet.get('pdf_board_check')
            if check is not None and (not isinstance(check, dict) or type(check.get('board')) is not int or check['board'] < 1 or check.get('direction') not in {'ascending','descending','auto'}):
                raise ValueError('Invalid saved PDF board/order confirmation')
            if sheet['continuation'] and sheet['single']:
                raise ValueError('A sheet cannot be Single and Has Continuation at the same time.')
            if not sheet['empty']:
                board_box(sheet['board_bbox'])
                corners = np.asarray(sheet['corners'], dtype=float)
                if corners.shape != (4, 2) or not np.isfinite(corners).all() or ((corners < 0).any() and sheet.get('form_format') != 'rcf'):
                    raise ValueError('Invalid saved sheet corners.')
                if sheet.get('normalized'):
                    path = (self.directory / sheet['normalized']).resolve()
                    if not path.is_relative_to(self.directory):
                        raise ValueError('Sheet image is outside the detection directory.')

    def commit(self, before):
        self.validate(self.state)
        if before == self.state:
            return
        try:
            self.save_draft()
        except Exception:
            self.state = before
            raise
        self.history.append(before)
        # Full document snapshots otherwise grow without bound over large reviews.
        del self.history[:-20]
        self.future.clear()
        self.crop_images.clear()

    def save_draft(self):
        current = self.path.read_bytes() if self.path.exists() else None
        if current != self.disk:
            raise ValueError('This review changed in another window. Reopen it before saving.')
        atomic_json(self.path, dict(format=self.FORMAT, fingerprint=self.fingerprint, state=self.state))
        self.disk = self.path.read_bytes()

    def undo(self):
        if self.history:
            before = self.state
            self.state = self.history[-1]
            try:
                self.save_draft()
            except Exception:
                self.state = before
                raise
            self.history.pop()
            self.future.append(before)
            self.crop_images.clear()

    def redo(self):
        if self.future:
            before = self.state
            self.state = self.future[-1]
            try:
                self.save_draft()
            except Exception:
                self.state = before
                raise
            self.future.pop()
            self.history.append(before)
            self.crop_images.clear()

    def scope(self, key):
        page = self.pages[key]
        return page['category'], page['round']

    def groups(self):
        if getattr(self, '_read_snapshot', None) is not None:
            return self._read_snapshot['groups']
        result = {}
        for key in self.state['order']:
            result.setdefault(self.scope(key), []).append(key)
        return dict(sorted(result.items()))

    def sheets_on(self, key):
        if getattr(self, '_read_snapshot', None) is not None:
            return self._read_snapshot['pages'].get(key, [])
        return sorted((s for s in self.state['sheets'].values() if s['page'] == key), key=lambda s: s['position'])

    @contextmanager
    def read_snapshot(self):
        """Reuse derived indices during one synchronous, read-only UI refresh."""
        if getattr(self, '_read_snapshot', None) is not None:
            yield
            return
        groups = self.groups()
        pages = {}
        for sheet in self.state['sheets'].values():
            pages.setdefault(sheet['page'], []).append(sheet)
        pages = {key: sorted(sheets, key=lambda s: s['position']) for key, sheets in pages.items()}
        scopes = {scope: [s for key in keys for s in pages.get(key, [])] for scope, keys in groups.items()}
        self._read_snapshot = dict(groups=groups, pages=pages, scopes=scopes,
                                  rcf={scope: any(s.get('form_format') == 'rcf' for s in sheets)
                                       for scope, sheets in scopes.items()}, board_keys={})
        try:
            yield
        finally:
            self._read_snapshot = None

    def ordered_sheets(self, scope=None):
        if getattr(self, '_read_snapshot', None) is not None:
            if scope is not None:
                return self._read_snapshot['scopes'].get(scope, [])
            return [s for key in self.state['order'] for s in self.sheets_on(key)]
        by_page = {}
        for sheet in self.state['sheets'].values():
            by_page.setdefault(sheet['page'], []).append(sheet)
        return [s for key in self.state['order'] if scope is None or self.scope(key) == scope
                for s in sorted(by_page.get(key, []), key=lambda s: s['position'])]

    def _legacy_packets(self, scope):
        packets = []
        ordered = self.ordered_sheets(scope)
        numbered = any(s.get('first_move',{}).get('value')==61 for s in ordered)
        for index, sheet in enumerate(ordered):
            parent = sheet.get('packet_parent')
            target = next((packet for packet in packets if packet[0]['id']==parent), None) if parent else None
            if target is not None:
                target.append(sheet)
            elif (index and ordered[index-1]['continuation'] and not sheet['empty']
                  and not (numbered and ordered[index-1].get('first_move',{}).get('value')!=61)):
                owner = next(packet for packet in packets if any(s['id']==ordered[index-1]['id'] for s in packet))
                owner.append(sheet)
            else:
                packets.append([sheet])
        return packets

    def packets(self, scope):
        ordered = self.ordered_sheets(scope)
        positions={s['id']:i for i,s in enumerate(ordered)}
        if all(s.get('form_format')!='rcf' for s in ordered) and all(not s.get('packet_parent') or positions.get(s['packet_parent'],-1)<positions[s['id']] for s in ordered):
            return self._legacy_packets(scope)
        explicit = {s['id']:s.get('packet_parent') for s in ordered}
        numbered=any(s.get('first_move',{}).get('value')==61 for s in ordered)
        packets = []
        for index,sheet in enumerate(ordered):
            if explicit[sheet['id']]:
                continue
            if (index and ordered[index-1]['continuation'] and not sheet['empty']
                    and not (numbered and ordered[index-1].get('first_move',{}).get('value')!=61)
                    and sheet.get('form_format') != 'rcf' and ordered[index-1].get('form_format') != 'rcf'):
                owner = next((p for p in packets if any(s['id']==ordered[index-1]['id'] for s in p)),None)
                if owner is not None:
                    owner.append(sheet);continue
            packets.append([sheet])
        for sheet in ordered:
            parent=explicit[sheet['id']]
            if parent:
                target=next((p for p in packets if p[0]['id']==parent),None)
                if target is not None:target.append(sheet)
                else:packets.append([sheet])
        positions={s['id']:i for i,s in enumerate(ordered)}
        if self.is_rcf_scope(scope):
            packets.sort(key=lambda p:positions[p[0]['id']])
        else:
            packets.sort(key=lambda p:min(positions[s['id']] for s in p))
        return packets

    def pending_page(self, key):
        if self.is_rcf_scope(self.scope(key)):
            return not self.state['inventory'][key] or any(not s['reviewed'] or s.get('continuation_review') for s in self.sheets_on(key))
        if not self.state['inventory'][key] or any(not s['reviewed'] for s in self.sheets_on(key)):
            return True
        ordered = self.ordered_sheets(self.scope(key))
        return any(s['page'] == key and s['continuation'] and
                   (i == len(ordered)-1 or ordered[i+1]['empty']) for i, s in enumerate(ordered))

    def continuation_parents(self, identity):
        current=self.state['sheets'][identity]
        scope=self.scope(current['page'])
        if self.is_rcf_scope(scope) and getattr(self,'_board_pairings',{}).get(scope):
            entry=self.board_map(scope).get(identity,{})
            parents={o['links'][identity] for o in entry.get('ownership_options',[]) if identity in o['links']}
            if entry.get('status') != 'infeasible':
                return [s for s in self.ordered_sheets(scope) if s['id'] in parents]
        ordered=self.ordered_sheets(self.scope(current['page']))
        source=self.pages[current['page']]['source_pdf']
        first_ids={p[0]['id'] for p in self.packets(self.scope(current['page']))}
        return [s for s in ordered if s['id']!=identity and s['id'] in first_ids and not s['empty'] and not s.get('packet_parent')
                and self.pages[s['page']]['source_pdf']==source
                and not any(child.get('packet_parent')==s['id'] and child['id']!=identity for child in ordered)]

    def attach_continuation(self, identity, parent):
        sheet, first = self.state['sheets'][identity], self.state['sheets'][parent]
        ordered = self.ordered_sheets(self.scope(sheet['page']))
        ids = [s['id'] for s in ordered]
        if (parent not in {s['id'] for s in self.continuation_parents(identity)} or sheet['empty'] or first['empty'] or first.get('packet_parent') or
            self.scope(sheet['page']) != self.scope(first['page']) or any(s.get('packet_parent')==identity for s in ordered)):
            raise ValueError('Choose an unpaired first sheet from this PDF and category/round')
        old_parent = sheet.get('packet_parent')
        existing = next(packet for packet in self.packets(self.scope(first['page'])) if packet[0]['id']==parent)
        before = deepcopy(self.state)
        for member in existing[1:]:
            if member['id']!=identity:
                member.update(packet_parent=parent, continuation=False, single=False)
        if old_parent and old_parent!=parent:
            self.state['sheets'][old_parent]['reviewed'] = False
        sheet.update(packet_parent=parent, link_source='manual',link_confirmed=True, continuation=False, single=False, reviewed='Header layout uncertain' not in sheet.get('review_reasons',[]))
        first.update(continuation=False, single=False, reviewed='Header layout uncertain' not in first.get('review_reasons',[]))
        self.commit(before)

    def set_first_move(self, identity, value):
        # Compatibility for old callers; printed starting numbers are unused.
        return

    def detach_continuation(self, identity):
        before = deepcopy(self.state)
        sheet = self.state['sheets'][identity]
        automatic_page_link = sheet.get('link_source') == 'paired_page_move_gap'
        parent = sheet.pop('packet_parent', None)
        sheet.pop('link_source', None)
        sheet.pop('link_confirmed', None)
        sheet['reviewed'] = False
        if parent:
            self.state['sheets'][parent]['reviewed'] = False
            if automatic_page_link:
                sheet['rejected_page_parent'] = parent
                first = self.state['sheets'][parent]
                if first.get('automatic_continuation') == 'paired_page_move_gap':
                    first['continuation'] = False
                    first.pop('automatic_continuation', None)
                    for key in ('automatic_rule', 'automatic_confidence', 'automatic_reasons'):
                        first.pop(key, None)
        self.commit(before)

    def reset_pdf_board(self, identity):
        from .pdf_board_order import first_sheets
        if identity not in {s['id'] for s in first_sheets(self).values()}:
            raise ValueError('Select the first sheet of a PDF')
        before = deepcopy(self.state)
        self.state['sheets'][identity].pop('pdf_board_check',None)
        self.commit(before)

    def confirm_pdf_board(self, identity, board, direction='auto'):
        from .pdf_board_order import first_sheets
        if identity not in {s['id'] for s in first_sheets(self).values()}:
            raise ValueError('Select the first sheet of a PDF to confirm its board order')
        if type(board) is not int or board < 1 or direction not in {'ascending','descending','auto'}:
            raise ValueError('Choose a positive printed board')
        before = deepcopy(self.state)
        self.state['sheets'][identity]['pdf_board_check'] = dict(board=board, direction=direction)
        if self.is_rcf_scope(self.scope(self.state['sheets'][identity]['page'])):
            self.state['sheets'][identity]['pdf_board_check']['source']='confirmed'
        self.commit(before)

    def marking_complete(self, scope=None):
        sheets=self.ordered_sheets(scope)
        keys=self.groups().get(scope,[]) if scope is not None else self.state['order']
        return all(self.state['inventory'][key] for key in keys) and all(s['reviewed'] and not s.get('continuation_review') for s in sheets)

    def resolve_continuations(self, pairings):
        """After marking, use surplus sheets and nearest marked first sheets."""
        if any(self.is_rcf_scope(scope) for scope in self.groups()):
            self.resolve_rcf_groups(pairings)
            return
        if not pairings or not self.marking_complete():return
        signature=(tuple((scope,tuple(b['board'] for b in boards)) for scope,boards in sorted(pairings.items())),
                   tuple((s['id'],s['single'],s['continuation'],s['reviewed'] if s.get('first_move',{}).get('value')!=61 else None,
                          s.get('packet_parent') if s.get('link_source')!='automatic' else None) for s in self.ordered_sheets()))
        if getattr(self,'_matching_signature',None)==signature:return
        self._matching_signature=signature
        before=deepcopy(self.state)
        for sheet in self.state['sheets'].values():
            if sheet.get('link_source')=='automatic' and pairings.get(self.scope(sheet['page'])):
                sheet.pop('packet_parent',None);sheet.pop('link_source',None);sheet.pop('link_confirmed',None)
        for scope,boards in pairings.items():
            ordered=self.ordered_sheets(scope)
            if not boards or not any(s.get('form_format')=='rcf' for s in ordered):continue
            positions={s['id']:i for i,s in enumerate(ordered)}
            roots=[s for s in ordered if s.get('form_format')=='rcf' and not s.get('packet_parent') and
                   s.get('first_move',{}).get('value')!=61 and s['continuation'] and not s['empty']]
            surplus=len(self.packets(scope))-2*len(boards)
            if surplus<=0:continue
            candidates=[s for s in ordered if not s['empty'] and not s.get('packet_parent') and not s['single'] and s not in roots]
            # Known 61 continuations take precedence over unclassified surplus.
            candidates.sort(key=lambda s:s.get('first_move',{}).get('value')!=61)
            used=set();matched=set()
            edges=[]
            for first in roots:
                if any(s.get('packet_parent')==first['id'] for s in ordered):matched.add(first['id'])
                for target in candidates:
                    if self.pages[target['page']]['source_pdf']==self.pages[first['page']]['source_pdf']:
                        edges.append((target.get('first_move',{}).get('value')!=61,
                            abs(positions[target['id']]-positions[first['id']]),positions[first['id']],positions[target['id']],first,target))
            for _,_,_,_,first,target in sorted(edges,key=lambda edge:edge[:4]):
                if surplus<=0:break
                if first['id'] in matched or target['id'] in used:continue
                target.update(packet_parent=first['id'],link_source='automatic',link_confirmed=True,continuation=False,single=False,reviewed=True)
                used.add(target['id']);matched.add(first['id']);surplus-=1
            # Additional pages may belong to an already matched player's packet.
            for target in candidates:
                if surplus<=0:break
                if target['id'] in used:continue
                eligible=[s for s in roots if self.pages[s['page']]['source_pdf']==self.pages[target['page']]['source_pdf']]
                if not eligible:continue
                first=min(eligible,key=lambda s:(abs(positions[s['id']]-positions[target['id']]),positions[s['id']]))
                target.update(packet_parent=first['id'],link_source='automatic',link_confirmed=True,continuation=False,single=False,reviewed=True)
                used.add(target['id']);surplus-=1
        if self.state!=before:self.commit(before)

    def set_board_override(self, identity, board, pairings=None, preserve_later=False):
        if type(board) is not int or board<1:raise ValueError('Enter a positive printed board number')
        before=deepcopy(self.state)
        page=self.state['sheets'][identity]['page']
        scope=self.scope(page)
        if self.is_rcf_scope(scope):
            if pairings is not None:self.set_pairings(pairings)
            boards=getattr(self,'_board_pairings',{}).get(scope,[])
            if boards and board not in {b['board'] for b in boards}:raise ValueError(f'Board {board} is not in the pairing list for {scope[0]} R{scope[1]}')
            previous=self.board_map(scope)
            source=self.pages[page]['source_pdf']
            pages=self.groups()[scope];offset=pages.index(page)
            for s in self.ordered_sheets(scope):
                value=previous.get(s['id'],{}).get('board')
                if value is not None:s['last_confirmed_board']=value
                if self.pages[s['page']]['source_pdf']==source and (s['page']==page if preserve_later else pages.index(s['page'])>=offset):
                    for field in ('board_pin','board_pin_source','board_pin_edit'):s.pop(field,None)
            edit=1+max((s.get('board_pin_edit',0) for s in self.state['sheets'].values()),default=0)
            for sheet in self.sheets_on(page):sheet.update(board_pin=board,board_pin_source='confirmed',board_pin_edit=edit)
            from .pdf_board_order import first_sheets,inferred_direction
            start=first_sheets(self).get((scope,self.pages[page]['source_pdf']))
            direction=inferred_direction(board,getattr(self,'_board_pairings',{}).get(scope,[]))
            if start and start['page']==page and direction:start['pdf_board_check']=dict(board=board,direction=direction,source='confirmed',edit=edit)
            self.commit(before)
            return
        page_ids={s['id'] for s in self.sheets_on(page)}
        packets=self.packets(scope)
        affected=[i for i,packet in enumerate(packets) if any(s['id'] in page_ids for s in packet)]
        source=self.pages[page]['source_pdf']
        # A fresh correction supersedes later manual anchors in this PDF.
        # Otherwise those saved values immediately cancel the requested shift.
        for i,packet in enumerate(packets):
            if affected and i>=min(affected) and self.pages[packet[0]['page']]['source_pdf']==source:
                for sheet in packet:
                    sheet.pop('board_override',None);sheet.pop('board_override_group',None)
            if i in affected:
                for sheet in packet:sheet.update(board_override=board,board_override_group=page)
        from .pdf_board_order import first_sheets,inferred_direction
        start=first_sheets(self).get((scope,self.pages[page]['source_pdf']))
        if start and start['page']==page and pairings:
            boards=pairings.get(scope,[])
            direction=inferred_direction(board,boards)
            previous=start.get('pdf_board_check')
            if direction:
                start['pdf_board_check']=dict(board=board,direction=direction)
            elif previous:
                direction=previous['direction']
                if direction=='auto':direction=inferred_direction(previous['board'],boards)
                if direction:start['pdf_board_check']=dict(board=board,direction=direction)
        self.commit(before)

    def blockers(self):
        result = []
        marking_done = self.marking_complete()
        from .pdf_board_order import first_sheets
        for (scope, source), sheet in first_sheets(self).items():
            if self.needs_pdf_confirmation(sheet,getattr(self,'_board_pairings',{})) if self.is_rcf_scope(scope) else not sheet.get('pdf_board_check'):
                result.append(f'{Path(source).name}: confirm the first sheet board and PDF order')
        if self.report.get('fullness_analysis_pending'):
            result.append('RCF move-grid analysis is pending; continuation checks are unavailable.')
        if self.report['status'] not in {'complete', 'needs_review'} or self.report['errors']:
            result.append('Detection is incomplete or has errors.')
        for key in self.state['order']:
            if self.pending_page(key):
                result.append(f"{Path(self.pages[key]['source_pdf']).name}, page {self.pages[key]['page_number']}: review required")
        for scope in self.groups():
            if self.is_rcf_scope(scope):
                if getattr(self,'_board_pairings',{}).get(scope):
                    grouping=self.board_group_result(scope)
                    if grouping['status']!='ok':result.extend(grouping['issues'] or ['Needs numbering review: ambiguous board boundaries'])
                    # Ownership ties never block accepted board numbers or export.
                continue
            sheets = self.ordered_sheets(scope)
            ids = [s['id'] for s in sheets]
            first_ids = {packet[0]['id'] for packet in self.packets(scope)}
            numbered = any(s.get('first_move',{}).get('value')==61 for s in sheets)
            for sheet in sheets:
                if marking_done and sheet.get('first_move',{}).get('value')==61 and (not sheet.get('packet_parent') or (sheet.get('form_format')=='rcf' and not sheet.get('link_confirmed'))):
                    result.append('Printed move 61: attach this continuation to its first sheet')
                children = [s for s in sheets if s.get('packet_parent')==sheet['id']]
                if sheet['single'] and children:
                    result.append('A Single sheet has an attached continuation; correct the marking or link')
                if (sheet.get('form_format')!='rcf' or marking_done) and (numbered or sheet.get('form_format')=='rcf') and sheet['continuation'] and sheet.get('first_move',{}).get('value')!=61 and not children:
                    result.append('Has continuation: choose the continuation sheet rather than joining the next first sheet')
                parent = sheet.get('packet_parent')
                if parent and (parent not in first_ids or parent not in ids):
                    result.append('A continuation has an invalid first-sheet link; review the packet')
            for i, sheet in enumerate(sheets):
                if sheet.get('form_format')!='rcf' and sheet['continuation'] and (i == len(sheets) - 1 or sheets[i+1]['empty']):
                    result.append(f"{scope[0]} R{scope[1]}: a continuation is marked but its following sheet is missing")
        return result

    def mark(self, identity, name, enabled):
        if name not in {'single', 'continuation'}:
            raise ValueError('Unknown sheet marking.')
        before = deepcopy(self.state)
        sheet = self.state['sheets'][identity]
        if sheet['empty'] and name == 'continuation' and enabled:
            raise ValueError('An empty placeholder cannot continue onto another sheet.')
        sheet[name] = bool(enabled)
        if name=='single':sheet['single_board']=bool(enabled and not sheet['empty'])
        elif enabled:sheet.pop('single_board',None)
        if sheet.get('single_board'):
            sheet.pop('packet_parent',None)
            sheet.pop('link_source',None)
            sheet.pop('link_confirmed',None)
            for child in self.state['sheets'].values():
                if child.get('packet_parent')==identity:
                    child.pop('packet_parent',None)
                    child.pop('link_source',None)
                    child.pop('link_confirmed',None)
        sheet.pop('automatic_single', None)
        sheet.pop('automatic_continuation', None)
        for peer in self.sheets_on(sheet['page']):
            peer.pop('standalone_board', None)
            if peer.get('automatic_marking') == 'three_nonfull_pages' or peer is sheet:
                for key in ('automatic_rule', 'automatic_confidence', 'automatic_reasons'):
                    peer.pop(key, None)
        if enabled:
            sheet['single' if name == 'continuation' else 'continuation'] = False
        sheet['reviewed'] = True
        sheet['review_source'] = 'manual'
        sheet.pop('continuation_review', None)
        self.commit(before)
        
    def confirm(self, identity):
        before = deepcopy(self.state)
        sheet = self.state['sheets'][identity]
        sheet['reviewed'] = True
        sheet['review_source'] = 'manual'
        sheet.pop('continuation_review', None)
        self.commit(before)

    def confirm_many(self, identities):
        identities = list(dict.fromkeys(identities))
        # Bulk acceptance is limited to routine markings; retain specific warnings.
        sheets = [self.state['sheets'][identity] for identity in identities]
        if any(s.get('review_reasons') for s in sheets):
            raise ValueError('Review header and move-number warnings individually.')
        before = deepcopy(self.state)
        for sheet in sheets:
            sheet['reviewed'] = True
            sheet['review_source'] = 'manual'
            sheet.pop('continuation_review', None)
        self.commit(before)

    def confirm_page(self, key):
        before = deepcopy(self.state)
        self.state['inventory'][key] = True
        self.commit(before)

    def reorder(self, scope, keys):
        original = self.groups()[scope]
        if sorted(keys) != sorted(original):
            raise ValueError('Reorder pages within the same category and round.')
        before = deepcopy(self.state)
        iterator = iter(keys)
        self.state['order'] = [next(iterator) if self.scope(k) == scope else k for k in self.state['order']]
        self.commit(before)

    def page_image(self, key):
        if self.pages[key].get('empty_page'):
            return np.full((1400, 1000, 3), 247, np.uint8)
        if key not in self.images:
            page = self.pages[key]
            rendered = render_pdf(page['source_pdf'], dpi=self.report.get('dpi', 150), pages=[page['page_number']])
            try:
                self.images[key] = next(rendered).image
            finally:
                rendered.close()
            while len(self.images) > 4:
                self.images.popitem(last=False)
        self.images.move_to_end(key)
        return self.images[key]

    def sheet_image(self, sheet, *, cache_key=None):
        if sheet['empty']:
            return np.full((1400, 1000, 3), 247, np.uint8)
        identity = cache_key or sheet['id']
        if identity not in self.crop_images:
            image = None
            if not sheet['edited'] and sheet.get('normalized'):
                image = cv2.imread(str(self.directory / sheet['normalized']))
                if image is not None:
                    image = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
            if image is None:
                image = warp_region(self.page_image(sheet['page']), sheet['corners'], slack=.2)
            self.crop_images[identity] = image
            while len(self.crop_images) > 12:
                self.crop_images.popitem(last=False)
        self.crop_images.move_to_end(identity)
        return self.crop_images[identity]

    def default_board_bbox(self, key):
        if self.pages[key].get('form_format') == 'rcf':
            from .rcf_detection import RCFProfile
            from .presets import get_preset
            return list(RCFProfile.from_preset(get_preset(self.pages[key].get('preset_id') or 'rcf')).board_bbox)
        return list(self.calibration)

    def sheet_display_image(self, sheet, *, cache_key=None):
        """Keep source proportions; canonical pixels remain internal to board crops."""
        image = self.sheet_image(sheet, cache_key=cache_key)
        if sheet['empty']:
            return image
        points = np.float32(sheet['corners'])
        width = max(np.linalg.norm(points[1]-points[0]), np.linalg.norm(points[2]-points[3]))
        height = max(np.linalg.norm(points[3]-points[0]), np.linalg.norm(points[2]-points[1]))
        vertical_scale = image.shape[1] * height / max(1, width) / image.shape[0]
        source_size = self.page_sizes.get(sheet['page'])
        if source_size:
            source_width, source_height = source_size
            image = trim_warp_padding(image, (source_height, source_width), points)
        display_height = max(1, round(image.shape[0] * vertical_scale))
        return cv2.resize(image, (image.shape[1], display_height), interpolation=cv2.INTER_CUBIC)

    def _prepare_added_sheet(self, key, corners, bbox):
        """Orient a manually selected region using its own logo, not page order."""
        from .presets import get_preset
        from .rcf_detection import RCFProfile, detect_rcf, page_orientation_scores
        page = self.pages[key]
        preset = get_preset(page.get('preset_id') or page.get('form_format') or 'notch')
        if preset.legacy_format != 'rcf':
            return corners, bbox
        profile = RCFProfile.from_preset(preset)
        from .desktop_export import natural_image
        image = natural_image(self, dict(page=key, corners=corners))
        scores = page_orientation_scores(image, profile.template) if profile.template else None
        orientation_known = False
        if scores:
            ranked = sorted(scores, reverse=True)
            if ranked[0] >= profile.logo_threshold and ranked[0] - ranked[1] >= .08:
                turns = int(np.argmax(scores))
                corners = np.roll(np.float32(corners), turns, axis=0).tolist()
                orientation_known = True
        image = warp_region(self.page_image(key), corners, slack=.2)
        found = detect_rcf(image, profile).sheets
        if not orientation_known and len(found) == 1 and found[0].header_verified and found[0].rotation_clockwise:
            corners = np.roll(np.float32(corners), found[0].rotation_clockwise // 90, axis=0).tolist()
            image = warp_region(self.page_image(key), corners, slack=.2)
            found = detect_rcf(image, profile).sheets
        if len(found) == 1 and found[0].header_verified:
            detected = found[0]
            x0,y0,x1,y1 = detected.board_bbox
            points = cv2.perspectiveTransform(np.float32([[[x0,y0],[x1,y0],[x1,y1],[x0,y1]]]), np.linalg.inv(detected.transform))[0]
            lo, hi = points.min(axis=0), points.max(axis=0)
            candidate = [max(0, round(float(lo[0]))), max(0, round(float(lo[1]))), min(1000, round(float(hi[0]))), min(1400, round(float(hi[1])))]
            if candidate[2] - candidate[0] >= 20 and candidate[3] - candidate[1] >= 10:
                bbox = candidate
        return corners, bbox

    @staticmethod
    def board_from_page_rect(corners, rect):
        """A board-number box drawn on the page picture (x0, y0, x1, y1 in page pixels) as a box on the upright sheet."""
        x0, y0, x1, y1 = (float(v) for v in rect)
        normalized = np.float32([[0,0],[999,0],[999,1399],[0,1399]])
        to_sheet = cv2.getPerspectiveTransform(np.float32(corners), normalized)
        points = cv2.perspectiveTransform(np.float32([[[x0,y0],[x1,y0],[x1,y1],[x0,y1]]]), to_sheet)[0]
        lo, hi = points.min(axis=0), points.max(axis=0)
        box = [max(0, round(float(lo[0]))), max(0, round(float(lo[1]))), min(1000, round(float(hi[0]))), min(1400, round(float(hi[1])))]
        if box[2] - box[0] < 20 or box[3] - box[1] < 10:
            raise ValueError('Draw the board-number area inside the sheet, over the cell that holds the board number.')
        return box

    def add_sheet(self, key, corners, bbox, board_rect=None, *, detected=None):
        warp_region(self.page_image(key), corners, slack=.2)  # Validate before any mutation (detected outlines may overshoot a little).
        if detected is None:
            corners, bbox = self._prepare_added_sheet(key, corners, bbox)
        if board_rect is not None:
            bbox = self.board_from_page_rect(corners, board_rect)
        board_box(bbox)
        if any(not s['empty'] and overlap_fraction(corners, s['corners']) > .5 for s in self.sheets_on(key)):
            raise ValueError('This region overlaps an existing sheet. Use Edit sheet to adjust it.')
        before = deepcopy(self.state)
        identity = f'{key}:added:{uuid4().hex[:12]}'
        sheet = dict(id=identity, page=key, corners=corners, board_bbox=bbox, normalized=None,
                     form_format=self.pages[key].get('form_format', 'notch'),
                     original=False, edited=True, empty=False, continuation=False, single=False,
                     reviewed=True, position=0)
        if sheet['form_format'] == 'rcf':
            sheet['reviewed'] = False
            sheet['continuation_review'] = 'Newly recovered sheet: check whether the game continues or is a continuation.'
        if detected is not None:
            sheet.update(normalized_table=detected.normalized_table.tolist(),
                         grid_start_fraction=detected.grid_start_fraction)
        self.state['sheets'][identity] = sheet
        real = reading_order([s for s in self.sheets_on(key) if not s['empty']])
        for i, item in enumerate(real, 1):
            item['position'] = float(i)
        self.commit(before)
        if detected is not None:
            pixels = detected.normalized.copy()
            self.crop_images[identity] = pixels
            self.crop_images[json.dumps([identity, corners, True])] = pixels
        return identity

    def edit_crop(self, identity, corners, board_rect=None):
        sheet = self.state['sheets'][identity]
        if sheet['empty']:
            raise ValueError('An empty placeholder has no crop to edit.')
        # Preserve the detector's corner orientation and the board's physical
        # location when changing the margins; no extra board-area prompt.
        previous = np.float32(sheet['corners'])
        candidates = [corners[i:] + corners[:i] for i in range(4)]
        corners = min(candidates, key=lambda c: float(np.square(np.float32(c)-previous).sum()))
        warp_region(self.page_image(sheet['page']), corners, slack=.2)
        normalized = np.float32([[0,0],[999,0],[999,1399],[0,1399]])
        to_page = cv2.getPerspectiveTransform(normalized, previous)
        to_crop = cv2.getPerspectiveTransform(np.float32(corners), normalized)
        x0,y0,x1,y1 = sheet['board_bbox']
        points = cv2.perspectiveTransform(np.float32([[[x0,y0],[x1,y0],[x1,y1],[x0,y1]]]), to_crop @ to_page)[0]
        lo, hi = points.min(axis=0), points.max(axis=0)
        bbox = [max(0, round(float(lo[0]))), max(0, round(float(lo[1]))),
                min(1000, round(float(hi[0]))), min(1400, round(float(hi[1])))]
        if board_rect is not None:
            bbox = self.board_from_page_rect(corners, board_rect)
        elif not (bbox[2] - bbox[0] >= 20 and bbox[3] - bbox[1] >= 10):
            bbox = list(sheet['board_bbox'])     # the new edges cut the old cell off: keep it rather than refuse the edit
        board_box(bbox)
        before = deepcopy(self.state)
        sheet['corners'], sheet['edited'], sheet['board_bbox'] = corners, True, bbox
        self.commit(before)

    def rotate_sheet(self, identity, quarter_turns):
        """Turn a sheet clockwise in quarter turns (the corner order sets which edge is the top; exports follow it)."""
        sheet = self.state['sheets'][identity]
        if sheet['empty']:
            raise ValueError('An empty placeholder cannot be rotated.')
        turns = int(quarter_turns) % 4
        if not turns:
            return
        corners = [list(map(float, c)) for c in sheet['corners']]
        for _ in range(turns):
            corners = [corners[3], corners[0], corners[1], corners[2]]
        warp_region(self.page_image(sheet['page']), corners, slack=.2)  # validate before changing anything
        target = np.float32([[0,0],[999,0],[999,1399],[0,1399]])
        transform = cv2.getPerspectiveTransform(np.roll(target, turns, axis=0), target)
        x0,y0,x1,y1 = sheet['board_bbox']
        cell = cv2.perspectiveTransform(np.float32([[[x0,y0],[x1,y0],[x1,y1],[x0,y1]]]), transform)[0]
        lo, hi = cell.min(axis=0), cell.max(axis=0)
        bbox = [max(0, round(float(lo[0]))), max(0, round(float(lo[1]))), min(1000, round(float(hi[0]))), min(1400, round(float(hi[1])))]
        board_box(bbox)
        before = deepcopy(self.state)
        sheet['corners'], sheet['edited'], sheet['board_bbox'] = corners, True, bbox
        self.commit(before)

    def _separate_empty_page(self, sheet, anchor, before=False):
        key = 'empty:' + uuid4().hex[:12]
        page = dict(self.pages[anchor], empty_page=True)
        self.state.setdefault('empty_pages', {})[key] = page
        self.state['inventory'][key] = True
        index = self.state['order'].index(anchor) + (0 if before else 1)
        self.state['order'].insert(index, key)
        sheet.update(page=key, position=1.0,
                     form_format=page.get('form_format', sheet.get('form_format', 'notch')))
        return key

    def separate_empty_pages(self, *, commit=True):
        """Upgrade placeholders from older reviews to independent gallery pages."""
        before = deepcopy(self.state)
        for key in list(self.state['order']):
            if self.pages[key].get('empty_page'):
                continue
            items = self.sheets_on(key)
            first_real = next((i for i, s in enumerate(items) if not s['empty']), len(items))
            tail = key
            for i, sheet in enumerate(items):
                if sheet['empty']:
                    new_key = self._separate_empty_page(sheet, key if i < first_real else tail, i < first_real)
                    if i >= first_real:
                        tail = new_key
        if commit:
            self.commit(before)

    def insert_empty_page(self, key, *, before=False, board=None, whole_board=False):
        if board is not None and (type(board) is not int or board < 1):
            raise ValueError('Choose a valid board number.')
        if whole_board and board is None:
            raise ValueError('Choose the missing board number.')
        snapshot = deepcopy(self.state)
        identity = 'empty:' + uuid4().hex[:12]
        sheet = dict(id=identity, page=key, corners=None, board_bbox=list(self.calibration),
                     normalized=None, original=False, edited=False, empty=True,
                     continuation=False, single=True, reviewed=True, position=1.0)
        self.state['sheets'][identity] = sheet
        new_key = self._separate_empty_page(sheet, key, before)
        if board is not None:
            sheet.update(board_pin=board, board_pin_source='confirmed', board_override=board)
        if whole_board:
            partner = deepcopy(sheet)
            partner['id'] = 'empty:' + uuid4().hex[:12]
            self.state['sheets'][partner['id']] = partner
            self._separate_empty_page(partner, new_key)
        self.commit(snapshot)
        return new_key, identity

    def excluded_scopes(self):
        """Rounds explicitly removed from this review, rather than missing input."""
        deleted=self.state.get('deleted_pages',[])
        return {self.scope(key) for key in deleted}-set(self.groups())

    def delete_pages(self, keys):
        keys = set(keys)
        if not keys or not keys <= set(self.state['order']):
            raise ValueError('Select pages to delete.')
        before = deepcopy(self.state)
        redundant = self._pins_that_only_repeat_the_count(keys)
        removed = {s['id'] for s in self.state['sheets'].values() if s['page'] in keys}
        self.state['sheets'] = {i: s for i, s in self.state['sheets'].items() if i not in removed}
        for sheet in self.state['sheets'].values():
            if sheet.get('packet_parent') in removed:
                for field in ('packet_parent', 'link_confirmed', 'link_source'):
                    sheet.pop(field, None)
        for identity in redundant - removed:
            for field in ('board_pin', 'board_pin_source', 'board_pin_edit', 'board_override'):
                self.state['sheets'][identity].pop(field, None)     # the numbers after the deleted page count again from where they now fall
        self.state['order'] = [key for key in self.state['order'] if key not in keys]
        deleted = set(self.state.get('deleted_pages', []))
        for key in keys:
            if key in self._source_pages:
                deleted.add(key)
            else:
                self.state.get('empty_pages', {}).pop(key, None)
                self.state['inventory'].pop(key, None)
        self.state['deleted_pages'] = sorted(deleted)
        self.commit(before)

    def _pins_that_only_repeat_the_count(self, keys):
        """Sheets whose stored board number is just what counting gives them now. After a page is deleted those numbers
        would hold the later sheets at their old numbers, so they are dropped and the count is redone; a number that
        differs from the count was typed on purpose and stays."""
        from .board_guess import sequential_numbers
        pairings = getattr(self, '_board_pairings', {})
        redundant = set()
        for scope in {self.scope(k) for k in keys}:
            numbers = [b['board'] for b in pairings.get(scope, [])]
            if not numbers:
                continue
            sheets = self.ordered_sheets(scope)
            bare = [{k: v for k, v in s.items() if k not in ('board_pin', 'board_override')} for s in sheets]
            counted = sequential_numbers(bare, numbers)
            for s in sheets:
                pin = s.get('board_pin') if s.get('board_pin') is not None else s.get('board_override')
                if pin is not None and counted.get(s['id']) == pin:
                    redundant.add(s['id'])
        return redundant

    def complete_empty_board(self, identity, board):
        sheet = self.state['sheets'][identity]
        if not sheet['empty']:
            raise ValueError('Select an empty page for the missing board first.')
        if type(board) is not int or board < 1:
            raise ValueError('Choose a valid board number.')
        scope = self.scope(sheet['page'])
        assigned = [s for s in self.ordered_sheets(scope) if s['id'] != identity and
                    s.get('board_pin', s.get('board_override')) == board]
        if assigned:
            raise ValueError('This board already has assigned sheets. Check their board numbers first.')
        before = deepcopy(self.state)
        sheet.update(board_pin=board, board_pin_source='confirmed', board_override=board)
        partner = deepcopy(sheet)
        partner['id'] = 'empty:' + uuid4().hex[:12]
        self.state['sheets'][partner['id']] = partner
        self._separate_empty_page(partner, sheet['page'])
        self.commit(before)

    def insert_empty(self, key, after=None, *, before=None):
        if after is not None and before is not None:
            raise ValueError('Choose either before or after a sheet.')
        anchor_before = before
        before = deepcopy(self.state)
        items = self.sheets_on(key)
        index = next((i if anchor_before is not None else i + 1
                      for i, s in enumerate(items) if s['id'] == (anchor_before or after)), len(items))
        identity = f'{key}:empty:{uuid4().hex[:12]}'
        sheet = dict(id=identity, page=key, corners=None, board_bbox=self.calibration,
                     normalized=None, original=False, edited=False, empty=True,
                     continuation=False, single=True, reviewed=True, position=0)
        items.insert(index, sheet)
        for i, item in enumerate(items, 1):
            item['position'] = float(i)
        self.state['sheets'][identity] = sheet
        self.commit(before)
        return identity

    def insert_missing_board(self, key, board):
        scope = self.scope(key)
        boards = getattr(self, '_board_pairings', {}).get(scope, [])
        if not self.is_rcf_scope(scope) or board not in {b['board'] for b in boards}:
            raise ValueError('Choose a board from this round pairing list')
        if any(s.get('board_pin') == board for s in self.ordered_sheets(scope)):
            raise ValueError('This board already has confirmed sheets or missing slots')
        mapping = self.board_map(scope)
        if any(entry['board'] == board and entry['status'] == 'ok' for entry in mapping.values()):
            raise ValueError('This board already has scanned sheets; correct its grouping before adding missing slots')
        before = deepcopy(self.state)
        items = self.sheets_on(key)
        for _ in range(2):
            identity = f'{key}:empty:{uuid4().hex[:12]}'
            sheet = dict(id=identity, page=key, corners=None, board_bbox=self.calibration,
                         normalized=None, original=False, edited=False, empty=True,
                         continuation=False, single=True, reviewed=True, position=0,
                         board_pin=board, board_pin_source='confirmed', form_format='rcf')
            self.state['sheets'][identity] = sheet
            items.insert(0, sheet)
        # Missing leading boards are ordered ahead of the physical first page.
        first = next((s for s in items if not s['empty']), {})
        step = -1 if first.get('pdf_board_check', {}).get('direction') == 'descending' else 1
        items.sort(key=lambda s: (0, step*s.get('board_pin', board)) if s['empty'] else (1, s['position']))
        for i, sheet in enumerate(items, 1):sheet['position'] = float(i)
        self.separate_empty_pages(commit=False)
        self.commit(before)

    def category_signature(self, category):
        sources = [(p['round'], digest_file(p['path'])) for p in self.report['inputs'] if p['category'] == category]
        return hashlib.sha256(json.dumps(sources).encode()).hexdigest()

    def export_categories(self, folder):
        paths = []
        for category in sorted({p['category'] for p in self.pages.values()}):
            keys = [k for k in self.state['order'] if self.pages[k]['category'] == category]
            # Source-relative identities permit reuse on the same inputs. The
            # signature below includes source order, round and PDF bytes.
            payload = dict(format=self.FORMAT, category=category, signature=self.category_signature(category),
                sources=[p['path'] for p in self.report['inputs'] if p['category'] == category],
                pages=[dict(key=k, source_pdf=self.pages[k]['source_pdf'], page_number=self.pages[k]['page_number'],
                            round=self.pages[k]['round'], empty_page=bool(self.pages[k].get('empty_page')),
                            inventory=self.state['inventory'][k], sheets=deepcopy(self.sheets_on(k))) for k in keys])
            filename = 'manual_review_' + re.sub(r'[^A-Za-z0-9_-]', '_', category) + '.json'
            path = Path(folder) / filename
            atomic_json(path, payload)
            paths.append(path)
        self.save_draft()
        return paths

    def import_category(self, filename):
        data = json.loads(Path(filename).read_text(encoding='utf-8'))
        if data.get('format') != self.FORMAT:
            raise ValueError('This is a legacy review. Use Load legacy review to import it.')
        category = data['category']
        if data.get('signature') != self.category_signature(category):
            raise ValueError('The category PDFs, order or rounds do not match this saved review.')
        source_order = [p['path'] for p in self.report['inputs'] if p['category'] == category]
        # Saved source path is only a hint; remap by round, page and ordered source.
        saved_sources = data.get('sources', list(dict.fromkeys(p['source_pdf'] for p in data['pages'])))
        if set(saved_sources) == set(source_order):
            mapping = {p: p for p in saved_sources}
        elif len(saved_sources) == len(source_order):
            mapping = dict(zip(saved_sources, source_order))
        else:
            raise ValueError('Saved source membership differs.')
        lookup = {(p['source_pdf'], p['page_number'], p['round']): k for k, p in self._source_pages.items() if p['category'] == category}
        candidate = deepcopy(self.state)
        old_keys = [k for k in self.state['order'] if self.pages[k]['category'] == category]
        category_sources = {k for k, p in self._source_pages.items() if p['category'] == category}
        for key in list(candidate.get('empty_pages', {})):
            if candidate['empty_pages'][key]['category'] == category:
                candidate['empty_pages'].pop(key)
                candidate['inventory'].pop(key)
        keys, imported, identity_map = [], {}, {}
        for page in data['pages']:
            source_key = lookup[(mapping[page['source_pdf']], page['page_number'], page['round'])]
            if page.get('empty_page'):
                key = 'empty:' + uuid4().hex[:12]
                candidate.setdefault('empty_pages', {})[key] = dict(self._source_pages[source_key], empty_page=True)
            else:
                key = source_key
            keys.append(key)
            candidate['inventory'][key] = page['inventory']
            for sheet in page['sheets']:
                item = deepcopy(sheet)
                item.pop('first_move', None)
                old_identity = item['id']
                suffix = old_identity[len(page['key']):]
                item['id'] = key + suffix if not page.get('empty_page') else key + ':sheet'
                item['page'] = key
                identity_map[old_identity] = item['id']
                # Draw from the matching source PDF; external image paths are never followed.
                item['normalized'], item['edited'] = None, not item['empty']
                imported[item['id']] = item
        if len(set(keys)) != len(keys):
            raise ValueError('Saved pages are duplicated.')
        for item in imported.values():
            if item.get('packet_parent'):
                item['packet_parent'] = identity_map.get(item['packet_parent'], item['packet_parent'])
        candidate['sheets'] = {k: s for k, s in candidate['sheets'].items() if s['page'] not in old_keys} | imported
        insertion = next((i for i, key in enumerate(candidate['order']) if key in old_keys), len(candidate['order']))
        candidate['order'] = [k for k in candidate['order'] if k not in old_keys]
        candidate['order'][insertion:insertion] = keys
        candidate['deleted_pages'] = sorted((set(candidate.get('deleted_pages', [])) - category_sources) | (category_sources - set(keys)))
        self.validate(candidate)
        before, self.state = self.state, candidate
        self.commit(before)
