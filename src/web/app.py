"""Web API over the existing Qt-free core. Run: python run.py --web"""
import hashlib
from copy import deepcopy
import json
import logging
import os
import tempfile
import threading
import traceback
from uuid import uuid4
from pathlib import Path

import cv2
import requests
from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from ..assignment import read_pairings
from ..desktop_assignment import plan_assignment
from ..desktop_export import export_native, saved_export_review
from ..desktop_review import DesktopReview
from ..presets import PresetError, all_presets, get_preset
from ..presets.io import delete_user_preset, export_preset, import_preset, save_user_preset
from ..presets.validate import validate_preset
from ..selection import inspect_pdf, discover_pdfs
from .jobs import JobManager
from . import wizard_routes

# Raise when the web page and the server must be updated together; the page warns when the server is older.
API_LEVEL = 8      # 8: export accepts `selected` (an older server would export every file)
IMAGE_WIDTHS = (160, 320, 640, 1000, 1400)
EDIT_ACTIONS = {'mark', 'confirm', 'confirm_page', 'set_board_override', 'undo', 'redo', 'save_draft'}


class AppendHandler(logging.Handler):
    """Opens the log only while writing, so the file is never locked (Windows) or left open."""

    def __init__(self, path):
        super().__init__()
        self.path = Path(path)

    def emit(self, record):
        try:
            with self.path.open('a', encoding='utf-8') as handle:
                handle.write(self.format(record) + '\n')
        except OSError:
            pass


def render_thumbnail(page, width):
    """A small picture of one PDF page, rendered at that size directly (not by shrinking a 7000-pixel render)."""
    import numpy as np
    import pymupdf
    with pymupdf.open(page['source_pdf']) as doc:
        sheet = doc.load_page(page['page_number'] - 1)
        zoom = width / max(1.0, sheet.rect.width)
        pix = sheet.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3).copy()


def jsonable(value):
    """Plain JSON for review/plan structures that contain sets and tuples."""
    if isinstance(value, dict):
        return {(k if isinstance(k, str) else '|'.join(map(str, k)) if isinstance(k, tuple) else str(k)): jsonable(v)
                for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        items = sorted(value, key=str) if isinstance(value, (set, frozenset)) else value
        return [jsonable(v) for v in items]
    return value


class DetectRequest(BaseModel):
    pdfs: list[dict]
    output: str
    links: dict[str, str] = Field(default_factory=dict)
    form_format: str = 'notch'
    dpi: int = Field(150, ge=72, le=300)


class InspectRequest(BaseModel):
    paths: list[str] = Field(default_factory=list)
    folder: str | None = None
    folders: list[str] = Field(default_factory=list)


class Mark(BaseModel):
    id: str
    name: str
    enabled: bool


class Identity(BaseModel):
    id: str


class PageKey(BaseModel):
    key: str


class BoardOverride(BaseModel):
    id: str
    board: int = Field(ge=1)
    preserve_later: bool = False


class SheetCorners(BaseModel):
    key: str
    corners: list[list[float]] = Field(min_length=4, max_length=4)
    bbox: list[int] | None = None
    board_rect: list[float] | None = Field(None, min_length=4, max_length=4)


class Rotate(BaseModel):
    id: str
    turns: int = Field(1, ge=-3, le=3)


class CropEdit(BaseModel):
    id: str
    corners: list[list[float]] = Field(min_length=4, max_length=4)
    board_rect: list[float] | None = Field(None, min_length=4, max_length=4)


class Reorder(BaseModel):
    category: str
    round: int
    keys: list[str]


class Keys(BaseModel):
    keys: list[str] = Field(min_length=1)


class InsertEmpty(BaseModel):
    key: str
    before: bool = False
    board: int | None = Field(None, ge=1)
    whole_board: bool = False


class PdfBoard(BaseModel):
    id: str
    board: int = Field(ge=1)
    direction: str = 'auto'


class AssignRequest(BaseModel):
    allow_partial: bool = False


class ExportRequest(BaseModel):
    output: str
    overrides: dict = Field(default_factory=dict)
    output_size: str = 'small'
    allow_partial: bool = False
    selected: list[str] | None = None      # first sheet id of each file to export; None means every ready file


def create_app(data_dir=None, runs_dir=None, token=None, user_presets=None):
    data = Path(data_dir or os.environ.get('SSO_DATA_DIR') or Path.home() / '.scoresheet-organizer')
    if user_presets:
        # Detection workers and later review code read presets from the same folder.
        os.environ['SSO_PRESET_DIR'] = str(user_presets)
    runs_root = Path(runs_dir or data / 'runs').resolve()
    runs_root.mkdir(parents=True, exist_ok=True)
    index_file = data / 'runs_index.json'
    index_lock = threading.Lock()

    def read_index():
        try:
            return json.loads(index_file.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}

    def register_run(folder):
        """Runs saved outside the default folder are remembered here so Review can reopen them."""
        with index_lock:
            index = read_index()
            index[Path(folder).name] = str(Path(folder).resolve())
            index_file.write_text(json.dumps(index, indent=2), encoding='utf-8')

    jobs = JobManager(data / 'jobs', on_run=register_run)
    reviews, locks, registry_lock = {}, {}, threading.Lock()
    app = FastAPI(title='Scoresheet Organizer', version='0.1')

    def guard(request: Request):
        if token and request.headers.get('authorization') != f'Bearer {token}' and request.query_params.get('token') != token:
            raise HTTPException(401, 'Missing or wrong token.')

    api = Depends(guard)

    log_file = data / 'server.log'
    data.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger('scoresheet.web')
    if not any(isinstance(h, AppendHandler) and h.path == log_file for h in logger.handlers):
        handler = AppendHandler(log_file)
        handler.setFormatter(logging.Formatter('%(asctime)s %(message)s'))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)

    @app.exception_handler(ValueError)
    async def bad_value(_, exc):
        return JSONResponse({'detail': str(exc)}, status_code=400)

    @app.exception_handler(OSError)
    async def bad_file(_, exc):
        return JSONResponse({'detail': f'The app could not read or write a file or folder: {exc}'}, status_code=400)

    @app.exception_handler(requests.RequestException)
    async def bad_network(_, exc):
        return JSONResponse({'detail': f'Could not reach chess-results.com. Check your internet connection and the link. ({exc.__class__.__name__})'}, status_code=502)

    @app.exception_handler(Exception)
    async def unexpected(request, exc):
        """Never show a bare 500: say what failed, keep the traceback in server.log."""
        name = exc.__class__.__name__
        if name in {'FileDataError', 'EmptyFileError', 'FileNotFoundError'} or 'pymupdf' in exc.__class__.__module__:
            return JSONResponse({'detail': f'That file could not be read as a PDF: {exc}'}, status_code=400)
        error_id = uuid4().hex[:8]
        logger.error('error %s on %s %s\n%s', error_id, request.method, request.url.path, ''.join(traceback.format_exception(exc)))
        return JSONResponse({'detail': f'Something went wrong inside the app ({name}: {exc}). Error {error_id}; details are in {log_file}.'}, status_code=500)

    @app.exception_handler(PresetError)
    async def bad_preset(_, exc):
        return JSONResponse({'detail': str(exc)}, status_code=400)

    # ---- helpers -------------------------------------------------------------------------
    def run_dir(run_id):
        folder = (runs_root / run_id).resolve()
        if folder.parent != runs_root or not (folder / 'run.json').is_file():
            remembered = read_index().get(run_id)
            folder = Path(remembered).resolve() if remembered else folder
            if folder.name != run_id or not (folder / 'run.json').is_file():
                raise HTTPException(404, 'Unknown run. It may have been moved or deleted.')
        return folder

    def review(run_id):
        folder = run_dir(run_id)
        with registry_lock:
            if run_id not in reviews:
                reviews[run_id] = DesktopReview(folder)
                locks[run_id] = threading.RLock()
            return reviews[run_id], locks[run_id]

    def resolve_pairings(folder):
        pointer = folder / 'desktop_pairings.json'
        if not pointer.is_file():
            raise HTTPException(409, 'Upload pairings first.')
        path = Path(json.loads(pointer.read_text(encoding='utf-8'))['path'])
        groups, _ = read_pairings(path)
        return groups

    # ---- basics --------------------------------------------------------------------------
    @app.get('/api/health')
    def health():
        from ..working_files import default_output_folder
        return {'ok': True, 'api_level': API_LEVEL, 'runs_dir': str(runs_root), 'default_output': str(default_output_folder())}

    # ---- presets -------------------------------------------------------------------------
    def preset_summary(p):
        return {'id': p.id, 'name': p.name, 'engine': p.engine, 'revision': p.revision, 'builtin': p.builtin,
                'total_moves': p.total_moves, 'board_location': p.board_number['location'],
                'legacy_format': p.legacy_format}

    @app.get('/api/presets', dependencies=[api])
    def list_presets():
        presets, problems = all_presets(user_presets)
        return {'presets': [preset_summary(p) for p in presets.values()], 'problems': problems}

    @app.get('/api/presets/{preset_id}', dependencies=[api])
    def read_preset(preset_id: str):
        return get_preset(preset_id, user_presets).to_dict()

    @app.post('/api/presets/validate', dependencies=[api])
    def validate(body: dict):
        return {'errors': validate_preset(body, get_preset('rcf-60').directory)}

    @app.put('/api/presets/{preset_id}', dependencies=[api])
    def save_preset(preset_id: str, body: dict):
        if body.get('id') != preset_id:
            raise ValueError('id in the body must match the URL.')
        return preset_summary(save_user_preset(body, _assets_from(body), user_presets))

    def _assets_from(body):
        # Templates are copied from an existing preset by name, or uploaded separately in the wizard stage.
        source = body.pop('copy_assets_from', None)
        if not source:
            return {}
        folder = get_preset(source, user_presets).directory
        return {f.name: f.read_bytes() for f in folder.iterdir() if f.is_file() and f.name != 'preset.json'}

    @app.post('/api/presets/import', dependencies=[api])
    async def import_archive(file: UploadFile = File(...)):
        blob = await file.read()
        if len(blob) > 20 * 1024 * 1024:
            raise ValueError('Preset archive is too large.')
        with tempfile.NamedTemporaryFile(suffix='.sspreset', delete=False) as handle:
            handle.write(blob)
        try:
            return preset_summary(import_preset(handle.name, user_presets))
        finally:
            os.unlink(handle.name)

    @app.get('/api/presets/{preset_id}/export', dependencies=[api])
    def export_archive(preset_id: str):
        preset = get_preset(preset_id, user_presets)
        target = Path(tempfile.mkdtemp()) / f'{preset.id}.sspreset'
        export_preset(preset, target)
        return FileResponse(target, filename=target.name, media_type='application/zip')

    @app.delete('/api/presets/{preset_id}', dependencies=[api])
    def remove_preset(preset_id: str):
        if get_preset(preset_id, user_presets).builtin:
            raise ValueError('Built-in presets cannot be deleted.')
        delete_user_preset(preset_id, user_presets)
        return {'deleted': preset_id}

    # ---- input ---------------------------------------------------------------------------
    @app.post('/api/inputs/inspect', dependencies=[api])
    def inspect_inputs(body: InspectRequest):
        paths, skipped, pdfs, errors = list(body.paths), [], [], []
        for folder in ([body.folder] if body.folder else []) + body.folders:
            try:
                found, problems = discover_pdfs(folder.strip('"'))
            except (OSError, ValueError) as exc:
                errors.append({'path': folder, 'error': f'Cannot open this folder: {exc}'})
                continue
            skipped += problems
            if not found:
                errors.append({'path': folder, 'error': 'This folder has no PDF files in it (subfolders are included).'})
            paths += [str(p) for p in found]
        seen = set()
        for path in paths:
            key = str(Path(path.strip('"')).expanduser()).lower()
            if key in seen:
                continue   # the same file chosen twice
            seen.add(key)
            try:
                pdfs.append(inspect_pdf(path).__dict__)
            except (ValueError, OSError) as exc:
                errors.append({'path': path, 'error': str(exc)})
            except Exception as exc:   # e.g. a damaged PDF: report it per file, keep the others
                errors.append({'path': path, 'error': f'Could not read this file as a PDF ({exc.__class__.__name__}).'})
        return {'pdfs': pdfs, 'errors': errors, 'skipped': skipped}

    @app.post('/api/dialog/pick', dependencies=[api])
    def pick_files(body: dict, request: Request):
        """Show the computer's own file or folder window (any drive) and return what was chosen."""
        from . import picker
        host = request.client.host if request.client else ''
        if host not in ('127.0.0.1', '::1', 'localhost', 'testclient'):
            raise ValueError('The file window can only be opened from the computer that runs the app. Type the paths instead.')
        return {'paths': picker.run_picker(str(body.get('kind', '')), str(body.get('start', '')))}

    @app.post('/api/inputs/match', dependencies=[api])
    def match_input(body: dict):
        """Which sheet type does this PDF use? Samples the first, middle and last page."""
        from ..pdf_io import render_pdf
        from ..presets.match import match_presets
        import pymupdf
        path = Path(str(body.get('path', '')).strip('"'))
        with pymupdf.open(path) as doc:
            count = len(doc)
        pages = sorted({1, (count + 1) // 2, count})
        images = [r.image for r in render_pdf(path, dpi=150, pages=pages)]
        return match_presets(images, user_presets)

    @app.post('/api/links/discover', dependencies=[api])
    def discover_links(body: dict):
        """Paste one chess-results link; find the link of every category of that event."""
        from ..chess_results import discover_event
        url = str(body.get('url', '')).strip()
        if not url:
            raise ValueError('Paste a chess-results link.')

        def work(job):
            def notify(text):
                job.emit({'kind': 'progress', 'text': text})
            job.result = discover_event(url, notify=notify, cancelled=job.cancel.is_set)
            job.done = job.total = len(job.result['items'])
        return jobs.start_thread('discover', work).public()

    # ---- detection jobs ------------------------------------------------------------------
    @app.post('/api/jobs/detect', dependencies=[api])
    def start_detect(body: DetectRequest):
        output = runs_root
        if Path(body.output).resolve() != runs_root:
            output = Path(body.output).expanduser().resolve()
            output.mkdir(parents=True, exist_ok=True)
        # The run-wide mode only selects the notch-form detector settings; each PDF carries its own sheet type
        # (form_format + preset_id), so anything else (e.g. 'rcf') falls back to the default instead of failing.
        mode = body.form_format if body.form_format in ('notch', 'ascc') else 'notch'
        return jobs.start_detection(body.pdfs, output, body.links, mode, body.dpi).public()

    def job_or_404(job_id):
        try:
            return jobs.get(job_id)
        except KeyError:
            raise HTTPException(404, 'Unknown job.')

    @app.get('/api/jobs/{job_id}', dependencies=[api])
    def job_status(job_id: str):
        return job_or_404(job_id).public()

    @app.post('/api/jobs/{job_id}/cancel', dependencies=[api])
    def job_cancel(job_id: str):
        job_or_404(job_id)
        return jobs.cancel(job_id).public()

    @app.get('/api/jobs/{job_id}/events', dependencies=[api])
    def job_events(job_id: str, after: int = 0):
        """Server-sent events; reconnect with ?after=<last n> to resume."""
        job = job_or_404(job_id)

        def stream():
            import time
            seen = after
            while True:
                for event in job.events_since(seen):
                    seen = event['n']
                    yield f'data: {json.dumps(event)}\n\n'
                if job.status != 'running' and not job.events_since(seen):
                    yield f'data: {json.dumps({"kind": "closed", "status": job.status})}\n\n'
                    return
                time.sleep(0.15)
        return StreamingResponse(stream(), media_type='text/event-stream')

    # ---- runs and review -----------------------------------------------------------------
    @app.get('/api/runs', dependencies=[api])
    def list_runs():
        out = []
        folders = {f.name: f for f in runs_root.iterdir()} | {n: Path(p) for n, p in read_index().items()}
        for _, folder in sorted(folders.items(), reverse=True):
            if (folder / 'run.json').is_file():
                report = json.loads((folder / 'run.json').read_text(encoding='utf-8'))
                out.append({'id': folder.name, 'status': report.get('status'), 'pages': report.get('total_pages'),
                            'sheets': len(report.get('sheets', [])), 'folder': str(folder)})
        return out

    def snapshot(model):
        pages = {k: {f: p.get(f) for f in ('source_pdf', 'page_number', 'category', 'round', 'source_index',
                                           'empty_page', 'form_format')} for k, p in model.pages.items()}
        for k, covered in getattr(model, 'page_coverage', {}).items():
            if k in pages:
                pages[k]['coverage'] = covered
                pages[k]['uncovered_ink'] = getattr(model, 'page_uncovered', {}).get(k)
        return jsonable({'order': model.state['order'], 'pages': pages, 'sheets': model.state['sheets'],
                         'inventory': model.state['inventory'], 'blockers': model.blockers()})

    @app.get('/api/runs/{run_id}/review', dependencies=[api])
    def read_review(run_id: str):
        model, lock = review(run_id)
        with lock:
            return snapshot(model)

    def edit(run_id, action):
        model, lock = review(run_id)
        with lock:
            action(model)
            return snapshot(model)

    @app.post('/api/runs/{run_id}/mark', dependencies=[api])
    def do_mark(run_id: str, body: Mark):
        return edit(run_id, lambda m: m.mark(body.id, body.name, body.enabled))

    @app.post('/api/runs/{run_id}/confirm', dependencies=[api])
    def do_confirm(run_id: str, body: Identity):
        return edit(run_id, lambda m: m.confirm(body.id))

    @app.post('/api/runs/{run_id}/confirm_page', dependencies=[api])
    def do_confirm_page(run_id: str, body: PageKey):
        return edit(run_id, lambda m: m.confirm_page(body.key))

    @app.post('/api/runs/{run_id}/board', dependencies=[api])
    def do_board(run_id: str, body: BoardOverride):
        def action(model):
            pairings = None
            try:
                pairings = resolve_pairings(run_dir(run_id))
            except HTTPException:
                pass
            model.set_board_override(body.id, body.board, pairings, preserve_later=body.preserve_later)
        return edit(run_id, action)

    @app.get('/api/runs/{run_id}/page_info', dependencies=[api])
    def page_info(run_id: str, key: str):
        model, lock = review(run_id)
        with lock:
            if key not in model.pages:
                raise HTTPException(404, 'Unknown page.')
            try:   # the size in pixels at the run's dpi, read from the PDF without rendering the page
                from ..page_coverage import page_pixel_sizes
                size = model.page_sizes.get(key)
                if size is None:
                    size = page_pixel_sizes({key: model.pages[key]}, model.report.get('dpi', 150))[key]
                width, height = (round(v) for v in size)
            except Exception:
                height, width = model.page_image(key).shape[:2]
            layout = {'sheets_per_page': 1, 'arrangement': 'single'}
            try:   # how many sheets this sheet type puts on a page, so the UI can offer "split in 2" first when it is 2
                from ..presets import get_preset
                page = get_preset(model.pages[key].get('preset_id') or model.pages[key].get('form_format') or 'rcf').page
                layout = {'sheets_per_page': int(page.get('sheets_per_page', 1)), 'arrangement': page.get('arrangement', 'single')}
            except Exception:
                pass
            return {'width': width, 'height': height, 'default_board_bbox': model.default_board_bbox(key), **layout}

    @app.post('/api/runs/{run_id}/add_sheet', dependencies=[api])
    def do_add_sheet(run_id: str, body: SheetCorners):
        return edit(run_id, lambda m: m.add_sheet(body.key, body.corners, body.bbox or m.default_board_bbox(body.key), body.board_rect))

    @app.post('/api/runs/{run_id}/redetect_page', dependencies=[api])
    def do_redetect_page(run_id: str, body: PageKey):
        """The person says a sheet is on this page: look again with the bar lowered step by step."""
        from ..redetect import redetect_page
        model, lock = review(run_id)
        with lock:
            if body.key not in model.pages:
                raise HTTPException(404, 'Unknown page.')
        added = redetect_page(model, body.key, lock=lock)
        with lock:
            return {**snapshot(model), 'added': len(added), 'added_ids': added}

    @app.post('/api/runs/{run_id}/redetect', dependencies=[api])
    def do_redetect(run_id: str):
        """Run detection again on the same PDFs with today's settings. Starts a new run; this one is kept as it is."""
        folder = run_dir(run_id)
        report = json.loads((folder / 'run.json').read_text(encoding='utf-8'))
        missing = [i['path'] for i in report.get('inputs', []) if not Path(i['path']).is_file()]
        if missing:
            raise ValueError(f'The original PDF is no longer there: {missing[0]}')
        return jobs.start_detection(report['inputs'], folder.parent, report.get('category_links', {}), 'notch', int(report.get('dpi', 150))).public()

    @app.post('/api/runs/{run_id}/edit_crop', dependencies=[api])
    def do_edit_crop(run_id: str, body: CropEdit):
        return edit(run_id, lambda m: m.edit_crop(body.id, body.corners, body.board_rect))

    @app.post('/api/runs/{run_id}/rotate', dependencies=[api])
    def do_rotate(run_id: str, body: Rotate):
        return edit(run_id, lambda m: m.rotate_sheet(body.id, body.turns))

    @app.get('/api/runs/{run_id}/boards', dependencies=[api])
    def board_guesses(run_id: str):
        """Guessed board number of every sheet and expected-versus-found boards per PDF (needs the pairings)."""
        from ..board_guess import board_overview
        folder = run_dir(run_id)
        if not (folder / 'desktop_pairings.json').is_file():
            return {'available': False, 'scopes': [], 'sheets': {}}
        model, lock = review(run_id)
        pairings = resolve_pairings(folder)
        with lock:
            return jsonable(board_overview(model, pairings))

    @app.post('/api/runs/{run_id}/reorder', dependencies=[api])
    def do_reorder(run_id: str, body: Reorder):
        def action(model):
            model.reorder((body.category, body.round), body.keys)
        return edit(run_id, action)

    @app.post('/api/runs/{run_id}/delete_pages', dependencies=[api])
    def do_delete_pages(run_id: str, body: Keys):
        return edit(run_id, lambda m: m.delete_pages(body.keys))

    @app.post('/api/runs/{run_id}/insert_empty', dependencies=[api])
    def do_insert_empty(run_id: str, body: InsertEmpty):
        return edit(run_id, lambda m: m.insert_empty_page(body.key, before=body.before, board=body.board, whole_board=body.whole_board))

    @app.post('/api/runs/{run_id}/pdf_board', dependencies=[api])
    def do_pdf_board(run_id: str, body: PdfBoard):
        return edit(run_id, lambda m: m.confirm_pdf_board(body.id, body.board, body.direction))

    @app.post('/api/runs/{run_id}/undo', dependencies=[api])
    def do_undo(run_id: str):
        return edit(run_id, lambda m: m.undo())

    @app.post('/api/runs/{run_id}/redo', dependencies=[api])
    def do_redo(run_id: str):
        return edit(run_id, lambda m: m.redo())

    @app.post('/api/runs/{run_id}/save', dependencies=[api])
    def do_save(run_id: str):
        return edit(run_id, lambda m: m.save_draft())

    # ---- images: rendered once, cached on disk, served immutable --------------------------
    @app.get('/api/runs/{run_id}/image', dependencies=[api])
    def image(run_id: str, kind: str, key: str, w: int = 640):
        if kind not in ('page', 'sheet', 'board') or w not in IMAGE_WIDTHS:
            raise HTTPException(400, f'kind must be page, sheet or board; w one of {IMAGE_WIDTHS}.')
        folder = run_dir(run_id)
        model, lock = review(run_id)
        sheet = None
        with lock:
            if kind == 'page' and key not in model.pages:
                raise HTTPException(404, 'Unknown page.')
            if kind in ('sheet', 'board'):
                sheet = deepcopy(model.state['sheets'].get(key))
                if sheet is None:
                    raise HTTPException(404, 'Unknown sheet.')
            token_src = json.dumps(['board-crop-v4', kind, key, w, (sheet or {}).get('corners'), (sheet or {}).get('edited'), (sheet or {}).get('board_bbox')], default=str)
            digest = hashlib.sha256(token_src.encode()).hexdigest()[:24]
            cache = folder / 'web_cache'
            cache.mkdir(exist_ok=True)
            target = cache / f'{digest}.jpg'
        # Cached images bypass resizing and JPEG encoding.
        if not target.is_file():
            rgb = None
            if kind == 'page':
                with lock:
                    page_info_copy = dict(model.pages[key])
                if not page_info_copy.get('empty_page'):
                    try:    # rendered outside the lock so many thumbnails load in parallel
                        rgb = render_thumbnail(page_info_copy, w)
                    except Exception:    # fall back to the full render below if the source cannot be opened directly
                        rgb = None
            if rgb is None:
                with lock:
                    # A crop edit can arrive between the two lock sections;
                    # cache these immutable snapshot pixels by geometry, not id.
                    pixel_key = json.dumps([key, (sheet or {}).get('corners'), (sheet or {}).get('edited')])
                    rgb = model.page_image(key) if kind == 'page' else model.sheet_display_image(sheet, cache_key=pixel_key) if kind == 'sheet' else model.sheet_image(sheet, cache_key=pixel_key)
                    if kind == 'board':
                        # Only the board-number cell: the box the sheet type says it is in (the user can have adjusted it).
                        x0, y0, x1, y1 = (int(v) for v in sheet['board_bbox'])
                        canonical = rgb
                        rgb = canonical[max(0, y0):y1, max(0, x0):x1]
                        if rgb.size == 0:
                            raise HTTPException(404, 'This sheet has no board-number area.')
                        if rgb.mean() > 250 and rgb.std() < 3:
                            from ..filled_headers import recover_blank_board_cell
                            box = recover_blank_board_cell(canonical, sheet['board_bbox']) if sheet.get('form_format') == 'rcf' else None
                            if box is None:
                                raise HTTPException(422, 'Board-number area is blank. Open the full scan and adjust its position.')
                            x0,y0,x1,y1 = box
                            rgb = canonical[y0:y1,x0:x1]
            # Resizing, encoding and disk writes use immutable pixel data and
            # can run concurrently with the next page request or a marking.
            height = max(1, round(rgb.shape[0] * w / rgb.shape[1]))
            small = cv2.resize(rgb, (w, height), interpolation=cv2.INTER_AREA if w < rgb.shape[1] else cv2.INTER_CUBIC)
            ok, buffer = cv2.imencode('.jpg', cv2.cvtColor(small, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 82])
            if not ok:
                raise HTTPException(500, 'Could not encode image.')
            tmp = target.with_name(f'{digest}.{uuid4().hex}.tmp')
            try:
                tmp.write_bytes(buffer.tobytes())
                tmp.replace(target)
            finally:
                tmp.unlink(missing_ok=True)
        return FileResponse(target, media_type='image/jpeg',
                            headers={'Cache-Control': 'private, max-age=31536000, immutable', 'ETag': digest})

    # ---- pairings, assignment, export ----------------------------------------------------
    @app.post('/api/runs/{run_id}/pairings', dependencies=[api])
    async def upload_pairings(run_id: str, file: UploadFile = File(...)):
        folder = run_dir(run_id)
        blob = await file.read()
        target = folder / 'pairings_upload.csv'
        pending = folder / 'pairings_upload.csv.tmp'
        pending.write_bytes(blob)
        try:
            groups, _ = read_pairings(pending)   # a bad upload never replaces a good file
        except ValueError:
            pending.unlink()
            raise
        pending.replace(target)
        (folder / 'desktop_pairings.json').write_text(json.dumps({'path': str(target)}), encoding='utf-8')
        return {'scopes': [{'category': c, 'round': r, 'boards': len(b)} for (c, r), b in groups.items()]}

    @app.post('/api/runs/{run_id}/pairings/fetch', dependencies=[api])
    def fetch_pairings_job(run_id: str, body: dict):
        """Download every round's pairings from chess-results for this run's categories."""
        from ..pairings import fetch_pairings
        folder = run_dir(run_id)
        links = {str(k): str(v) for k, v in (body.get('links') or {}).items()} or None

        def work(job):
            def notify(text):
                job.emit({'kind': 'progress', 'text': text})
            target, _ = fetch_pairings(folder, links=links, notify=notify, cancelled=job.cancel.is_set)
            groups, _ = read_pairings(target)
            (folder / 'desktop_pairings.json').write_text(json.dumps({'path': str(target)}), encoding='utf-8')
            job.result = {'scopes': [{'category': c, 'round': r, 'boards': len(b)} for (c, r), b in groups.items()]}
        return jobs.start_thread('pairings', work).public()

    @app.post('/api/runs/{run_id}/assign', dependencies=[api])
    def assign(run_id: str, body: AssignRequest):
        pairings = resolve_pairings(run_dir(run_id))
        model, lock = review(run_id)
        with lock:
            return jsonable(plan_assignment(model, pairings, allow_partial=body.allow_partial))

    @app.post('/api/runs/{run_id}/export', dependencies=[api])
    def start_export(run_id: str, body: ExportRequest):
        folder = run_dir(run_id)
        pairings = resolve_pairings(folder)
        output = Path(body.output).expanduser().resolve()

        def work(job):
            model, lock = review(run_id)
            with lock:
                model.save_draft()
            # Plan from the same saved snapshot the export re-checks against, so the two can never disagree.
            plan = plan_assignment(saved_export_review(folder), pairings, allow_partial=body.allow_partial)
            if plan['status'] not in {'ready', 'partial'}:
                raise ValueError('Assignment is not ready: ' + plan['status'])

            def notify(event):
                job.done, job.total = event['completed'], event['total']
                job.emit(event)
            result = export_native(folder, pairings, plan, body.overrides, output, output_size=body.output_size,
                                   notify=notify, cancelled=job.cancel.is_set, selected=body.selected)
            job.result = jsonable(result if isinstance(result, dict) else {'destination': str(result)})
        return jobs.start_thread('export', work).public()

    wizard_routes.register(app, data / 'wizard', api, user_presets)

    # The built frontend (npm run build in frontend/) is served at the site root.
    dist = Path(__file__).resolve().parents[2] / 'frontend' / 'dist'
    if dist.is_dir():
        from fastapi.staticfiles import StaticFiles
        app.mount('/', StaticFiles(directory=dist, html=True), name='frontend')

    return app
