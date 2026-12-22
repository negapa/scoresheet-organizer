"""HTTP endpoints for the preset wizard. State lives in <data>/wizard/<sample id>/."""
import base64
import shutil
import tempfile
import time
from pathlib import Path
from uuid import uuid4

import cv2
import numpy as np
import pymupdf
from fastapi import HTTPException, Response

from ..pdf_io import render_pdf
from ..presets import get_preset
from ..presets.io import save_user_preset
from ..rcf_detection import RCFProfile
from ..wizard import (analyze_table, build_preset, draft_preset, find_board_box, find_table_quads, orientation_scores,
                      rotate, run_detection_on_pages)

MAX_TEST_PAGES = 12
SESSION_MAX_AGE = 24 * 3600


def _jpeg(rgb, width, quality=80):
    h = max(1, round(rgb.shape[0] * width / rgb.shape[1]))
    small = cv2.resize(rgb, (width, h), interpolation=cv2.INTER_AREA)
    return cv2.imencode('.jpg', cv2.cvtColor(small, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, quality])[1].tobytes()


def _b64(rgb, width):
    return 'data:image/jpeg;base64,' + base64.b64encode(_jpeg(rgb, width)).decode()


def register(app, root, guard, user_presets):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)

    def prune():
        for folder in root.iterdir():
            if folder.is_dir() and time.time() - folder.stat().st_mtime > SESSION_MAX_AGE:
                shutil.rmtree(folder, ignore_errors=True)

    def session(sid):
        folder = (root / sid).resolve()
        if folder.parent != root.resolve() or not (folder / 'sample.png').is_file():
            raise HTTPException(404, 'Unknown wizard sample.')
        return folder

    def sample_image(sid, turns=0):
        bgr = cv2.imread(str(session(sid) / 'sample.png'))
        return rotate(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB), int(turns))

    def build(sid, body):
        spec = dict(body.get('spec') or {})
        turns = int(body.get('turns', 0))
        image = sample_image(sid, turns)
        data, assets = build_preset(spec, image)
        preset = draft_preset(data, assets, session(sid) / 'draft')
        return image, data, assets, preset

    @app.post('/api/wizard/sample', dependencies=[guard])
    def new_sample(body: dict):
        prune()
        path, page = Path(str(body.get('pdf', '')).strip('"')), int(body.get('page', 1))
        with pymupdf.open(path) as doc:
            count = len(doc)
        if not 1 <= page <= count:
            raise ValueError(f'Choose a page between 1 and {count}.')
        image = next(render_pdf(path, dpi=150, pages=[page])).image
        sid = uuid4().hex[:12]
        (root / sid).mkdir()
        cv2.imwrite(str(root / sid / 'sample.png'), cv2.cvtColor(image, cv2.COLOR_RGB2BGR))
        return {'id': sid, 'width': image.shape[1], 'height': image.shape[0], 'pages': count}

    @app.get('/api/wizard/{sid}/image', dependencies=[guard])
    def sample_view(sid: str, turns: int = 0, w: int = 1400):
        image = sample_image(sid, turns)
        return Response(_jpeg(image, min(max(w, 200), image.shape[1]), 85), media_type='image/jpeg',
                        headers={'Cache-Control': 'no-store'})

    @app.post('/api/wizard/{sid}/tables', dependencies=[guard])
    def tables(sid: str, body: dict):
        image = sample_image(sid, int(body.get('turns', 0)))
        return {'quads': find_table_quads(image), 'width': image.shape[1], 'height': image.shape[0]}

    @app.post('/api/wizard/{sid}/analyze', dependencies=[guard])
    def analyze(sid: str, body: dict):
        image = sample_image(sid, int(body.get('turns', 0)))
        return analyze_table(image, body['table'])

    @app.post('/api/wizard/{sid}/draft', dependencies=[guard])
    def draft(sid: str, body: dict):
        image, data, _, preset = build(sid, body)
        profile = RCFProfile.from_preset(preset)
        scores = orientation_scores(image, body['spec']['table'], profile)
        return {'preset': data, 'orientation_scores': scores,
                'template': _b64(cv2.cvtColor(cv2.imread(str(preset.directory / 'template.png')), cv2.COLOR_BGR2RGB), 160)
                if scores is not None else None}

    @app.post('/api/wizard/{sid}/find-board', dependencies=[guard])
    def find_board(sid: str, body: dict):
        """The board-number box found by itself on the sample page and the pages after it."""
        _, _, _, preset = build(sid, body)
        pdf, page = Path(str(body['pdf']).strip('"')), int(body.get('page', 1))
        with pymupdf.open(pdf) as doc:
            count = len(doc)
        last = min(count, page + MAX_TEST_PAGES - 1)
        pages = list(range(max(1, last - MAX_TEST_PAGES + 1), last + 1))
        images = [(r.page_number, r.image) for r in render_pdf(pdf, dpi=150, pages=pages)]
        return find_board_box(images, RCFProfile.from_preset(preset), body['spec'])

    @app.post('/api/wizard/{sid}/test', dependencies=[guard])
    def test(sid: str, body: dict):
        _, data, _, preset = build(sid, body)
        pages = [int(p) for p in body.get('pages', [])][:MAX_TEST_PAGES]
        if not pages:
            raise ValueError('Choose at least one page to test.')
        images = [(r.page_number, r.image) for r in render_pdf(Path(str(body['pdf']).strip('"')), dpi=150, pages=pages)]
        records = run_detection_on_pages(images, RCFProfile.from_preset(preset), preset.grid)
        out, found, oriented = [], 0, 0
        for r in records:
            sheets = []
            for s in r['sheets']:
                found += 1
                oriented += int(s['header_verified'])
                sheets.append({**{k: v for k, v in s.items() if k not in ('normalized', 'board')},
                               'sheet_image': _b64(s['normalized'], 260), 'board_image': _b64(s['board'], 260)})
            out.append({'page': r['page'], 'sheets': sheets, 'error': r.get('error'),
                        'rejected': r.get('candidates_rejected', 0), 'warnings': r.get('warnings', [])})
        return {'pages': out, 'summary': {'pages': len(records), 'sheets_found': found, 'verified': oriented,
                                           'pages_without_sheets': sum(1 for r in out if not r['sheets'])}}

    @app.post('/api/wizard/{sid}/save', dependencies=[guard])
    def save(sid: str, body: dict):
        _, data, assets, _ = build(sid, body)
        preset = save_user_preset(data, assets, user_presets)
        return {'id': preset.id, 'name': preset.name, 'revision': preset.revision, 'total_moves': preset.total_moves}
