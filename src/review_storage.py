"""Category-named review files and verified reuse on an equivalent detection run."""

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from uuid import uuid4


def review_filename(report):
    categories = sorted({re.sub(r'[^A-Za-z0-9_-]', '_', s['category']).upper()
                         for s in report.get('inputs', []) + report.get('sheets', [])})
    return 'manual_review_' + '_'.join(categories or ['unclassified']) + '.json'


def local_file(directory, relative):
    if Path(relative).is_absolute():
        raise ValueError('Review assets must use paths relative to their detection folder.')
    path = (directory / relative).resolve()
    if not path.is_relative_to(directory.resolve()) or not path.is_file():
        raise ValueError(f'Review asset is missing or outside its detection folder: {relative}')
    return path


def digest_file(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def detection_signature(pages):
    report = pages.report
    sources = []
    for source in report.get('inputs', []):
        path = Path(source['path'])
        sources.append([source['category'], source['round'], digest_file(path)])
    sheets = []
    for sheet in report['sheets']:
        entry = {k: sheet.get(k) for k in ('source_index', 'page_number', 'sheet_index', 'category', 'round', 'placeholder', 'fullness')}
        if sheet.get('normalized'):
            entry['image_sha256'] = digest_file(local_file(pages.directory, sheet['normalized']))
        sheets.append(entry)
    geometry = []
    for key, page in pages.pages.items():
        geometry.append([key, page.get('warnings', []), pages.detected_regions(key)])
    value = dict(sources=sources, sheets=sheets, geometry=geometry,
                 dpi=report.get('dpi'), config=report.get('config'))
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def snapshot(session):
    if any(not source.get('path') or not Path(source['path']).is_file()
           for source in session.report.get('inputs', [])):
        return None  # Legacy/incomplete manifests remain resumable in their original run.
    assets = {r[field] for d in session.page_review.decisions.values()
              for r in d.get('regions', []) for field in ('crop', 'normalized')}
    return dict(detection_directory=str(session.directory),
                detection_signature=detection_signature(session.page_review),
                asset_sha256={name: digest_file(local_file(session.directory, name)) for name in assets},
                page_decisions=deepcopy(session.page_review.decisions),
                sheets=[{k: s.get(k) for k in ('source_index', 'page_number', 'sheet_index', 'normalized', 'fullness')}
                        for s in session.report['sheets']])


def remap_restored_sheets(session, saved):
    """Keep answers only when both physical neighbors survive a legacy page repair."""
    restored = []
    for key, decision in session.page_review.decisions.items():
        if decision.get('regions') and not decision.get('merge_mode'):
            restored.extend(session.page_review.uncovered_originals(key))
    if not restored:
        return None
    def identity(s):
        return (s['source_index'], s['page_number'], s.get('normalized') or s.get('sheet_index'))
    actual = list(session.sheets.values())
    if saved.get('review_context'):
        old = saved['review_context']['sheets']
    else:
        omitted = {identity(s) for s in restored}
        old = [s for s in actual if identity(s) not in omitted]
    if [identity(s) for s in old] == [identity(s) for s in actual]:
        return None
    lookup = {identity(s): s['sequence'] for s in actual}
    mapping = {i: lookup[identity(s)] for i, s in enumerate(old, 1) if identity(s) in lookup}
    def remap(state):
        result = dict(continuations={}, absences={})
        for key, value in state['continuations'].items():
            left, right = mapping.get(int(key)), mapping.get(int(key) + 1)
            if left is not None and right is not None and session.pairs.get(str(left)) == right:
                result['continuations'][str(left)] = value
        if 'ends' in state:
            result['ends'] = {str(mapping[int(k)]): v for k, v in state['ends'].items()
                              if int(k) in mapping and str(mapping[int(k)]) in session.ends}
        if 'missing_packets' in state:
            result['missing_packets'] = deepcopy(state['missing_packets'])
        previous = session.state
        session.state = result
        try:
            eligible = session.absence_candidates()
            result['absences'] = {str(mapping[int(k)]): v for k, v in state['absences'].items()
                                  if int(k) in mapping and str(mapping[int(k)]) in eligible}
            for scope, order in state.get('packet_order', {}).items():
                if all(n in mapping for n in order):
                    candidate = deepcopy(result)
                    candidate.setdefault('packet_order', {})[scope] = [mapping[n] for n in order]
                    try:
                        session.validate(candidate)
                    except ValueError:
                        continue
                    result = candidate
        finally:
            session.state = previous
        session.validate(result)
        return result
    return remap(saved['decisions']), [remap(s) for s in saved.get('history', [])]


def load_saved_review(directory, filename):
    """Validate in a staging folder before replacing any active review files.

    Modern saves carry a detection signature and reference their original crop
    assets. Legacy saves can be loaded when their exact run fingerprint matches.
    No continuation, separation or absence answers are inferred here.
    """
    from .page_review import PageReview
    from .review import ReviewSession
    directory = Path(directory).resolve()
    filename = Path(filename).resolve()
    data = json.loads(filename.read_text(encoding='utf-8'))
    pages = PageReview(directory)
    current = ReviewSession(directory)
    context = data.get('review_context')
    if context is None:
        if data.get('source_sha256') != current.fingerprint:
            raise ValueError('This legacy review belongs to a different detection run. Open its original run and save it once to enable reuse on reruns.')
        state, history = remap_restored_sheets(current, data) or (data['decisions'], data.get('history', []))
        current.validate(state)
        for state_item in history:
            current.validate(state_item)
        current.state, current.history = state, history
        current.save()
        return current
    if context['detection_signature'] != detection_signature(pages):
        raise ValueError('The PDFs, source order, detection geometry or fullness results differ from this saved review. Load the matching run; saved answers were not applied.')
    source_dir = Path(context['detection_directory']).resolve()
    asset_names = {r[field] for d in context['page_decisions'].values()
                   for r in d.get('regions', []) for field in ('crop', 'normalized')}
    assets = {name: local_file(source_dir, name) for name in asset_names}
    for name, original in assets.items():
        if name in context.get('asset_sha256', {}) and digest_file(original) != context['asset_sha256'][name]:
            raise ValueError('A saved manual crop has changed since review.')
        destination = directory / name
        if destination.exists() and digest_file(destination) != digest_file(original):
            raise ValueError('A crop filename conflicts with an existing image.')
    with tempfile.TemporaryDirectory(prefix='review_import_', dir=directory) as temporary:
        stage = Path(temporary)
        (stage / 'run.json').write_bytes(pages.raw)
        # Hard links are read-only inputs here; all edits use atomic replacement.
        references = {p['metadata'] for p in pages.report['pages'] if p.get('metadata')}
        references |= {s[field] for s in pages.report['sheets'] for field in ('normalized', 'crop') if s.get(field) and not s.get('placeholder')}
        for name in references | asset_names:
            original = assets[name] if name in assets else local_file(directory, name)
            destination = stage / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.link(original, destination)
            except OSError:
                shutil.copy2(original, destination)
        page_data = dict(source_sha256=pages.fingerprint, decisions=context['page_decisions'])
        page_raw = (json.dumps(page_data, indent=2) + '\n').encode()
        (stage / 'page_review.json').write_bytes(page_raw)
        staged = ReviewSession(stage)
        actual = [{k: s.get(k) for k in ('source_index', 'page_number', 'sheet_index', 'normalized', 'fullness')}
                  for s in staged.report['sheets']]
        if actual != context['sheets']:
            raise ValueError('Saved sheet membership changed; the review cannot be applied without rechecking it.')
        staged.validate(data['decisions'])
        for state in data.get('history', []):
            staged.validate(state)
        staged.state, staged.history = data['decisions'], data.get('history', [])
        staged.save()
        ready = json.loads(staged.disk)
        ready['review_context']['detection_directory'] = str(directory)
        review_raw = (json.dumps(ready, indent=2) + '\n').encode()
        # Recheck concurrency immediately before committing validated files.
        if (directory / 'run.json').read_bytes() != pages.raw or (pages.path.read_bytes() if pages.path.exists() else None) != pages.disk:
            raise ValueError('The run changed while loading the review. Reopen it.')
        if (current.path.read_bytes() if current.path.exists() else None) != current.disk:
            raise ValueError('Another window changed the review while it was loading.')
        backup = directory / ('review_before_load_' + uuid4().hex[:12])
        backup.mkdir()
        for path in (pages.path, current.path):
            if path.exists():
                shutil.copy2(path, backup / path.name)
        for name, original in assets.items():
            destination = directory / name
            if destination.exists():
                if digest_file(destination) != digest_file(original):
                    raise ValueError('A crop filename conflicts with an existing image.')
            else:
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(original, destination)
        for path, raw in ((pages.path, page_raw), (current.path, review_raw)):
            temp = path.with_suffix('.import.tmp')
            temp.write_bytes(raw)
            temp.replace(path)
    return ReviewSession(directory)


