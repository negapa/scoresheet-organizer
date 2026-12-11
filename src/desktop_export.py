"""Export native review geometry with independently saved name corrections."""
from copy import deepcopy
import json
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import cv2
import numpy as np
import pymupdf

from .desktop_assignment import plan_assignment
from .desktop_review import DesktopReview, atomic_json
from .export import name_limit, packet_filename, safe_name
from .png_encoding import encode_sheet_png, OUTPUT_SIZES
from .manual_crop import trim_warp_padding


def corrected_packets(plan, overrides):
    packets = deepcopy(plan['assignments'])
    for packet in packets:
        change = overrides.get(packet['sheet_ids'][0], {})
        if change:
            if type(change.get('board')) is not int or change['board'] < 1:
                raise ValueError('Board number must be positive')
            if any(not isinstance(change.get(name), str) or not change[name].strip() for name in ('white', 'black')):
                raise ValueError('Both player names are required')
            packet.update(board=change['board'], white=change['white'].strip(), black=change['black'].strip())
        packet['sheets'] = packet['sheet_ids']  # Existing filename format counts sheets.
    return packets


def natural_image(model, sheet):
    """Rectify at source resolution, honoring edited corner orientation."""
    points = np.asarray(sheet['corners'], dtype=np.float32)
    width = round(max(np.linalg.norm(points[1]-points[0]), np.linalg.norm(points[2]-points[3])))
    height = round(max(np.linalg.norm(points[3]-points[0]), np.linalg.norm(points[2]-points[1])))
    if min(width, height) < 2:
        raise ValueError('Sheet crop is too small to export')
    target = np.float32([[0, 0], [width-1, 0], [width-1, height-1], [0, height-1]])
    transform = cv2.getPerspectiveTransform(points, target)
    source = model.page_image(sheet['page'])
    image = cv2.warpPerspective(source, transform, (width, height),
                               flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT,
                               borderValue=(255, 255, 255))
    return trim_warp_padding(image, source.shape, points)


def saved_export_review(directory):
    model = DesktopReview(directory)
    if model.disk is not None:
        # Export the committed decisions. Opening the editor can migrate or
        # infer markings; those are not edits to the saved export snapshot.
        state = json.loads(model.disk)['state']
        model.validate(state)
        model.state = state
    return model


def export_native(directory, pairings, plan, overrides, output, *, output_size='small', notify=lambda event: None, cancelled=lambda: False, selected=None):
    if output_size not in OUTPUT_SIZES:
        raise ValueError('Output size must be compact, small or original')
    model = saved_export_review(directory)
    if plan_assignment(model, pairings,allow_partial=plan.get('allow_partial',False)) != plan or plan['status'] not in {'ready','partial'}:
        raise ValueError('Review or assignment changed. Return to Assign before exporting.')
    packets = corrected_packets(plan, overrides)
    # selected: the first sheet id of each file the person ticked; None exports every ready file.
    wanted = None if selected is None else set(selected)
    real = [packet for packet in packets if not packet['empty'] and (wanted is None or packet['sheet_ids'][0] in wanted)]
    if not real:
        raise ValueError('There are no physical sheets to export' if wanted is None else 'None of the ticked files can be exported. Tick at least one file.')
    destination = Path(output).expanduser().resolve() / ('organized_' + datetime.now().strftime('%Y%m%d_%H%M%S') + '_' + uuid4().hex[:8])
    jobs, used = [], set()
    for packet in real:
        folder = destination / safe_name(packet['category'], 40) / f"R{packet['round']}"
        filename = packet_filename(packet, name_limit(folder, packet))
        target = folder / filename
        counter = 2
        while str(target).casefold() in used:
            target = folder / f'{Path(filename).stem}_{counter}{Path(filename).suffix}'
            counter += 1
        used.add(str(target).casefold())
        jobs.append((packet, target))
    destination.mkdir(parents=True, exist_ok=False)
    manifest = dict(format='scoresheet-desktop-export-v1', status='running',
                    assignment=plan, corrections=overrides, files=[], errors=[],
                    confirmed_empty=[p for p in packets if p['empty']], output_size=output_size,
                    skipped_boards=deepcopy(plan.get('skipped_boards',[])),
                    encoding={'compact': 'gray4-optimized', 'small': 'gray8-optimized', 'original': 'rgb8'}.get(output_size))
    dpi = model.report.get('dpi', 150)
    if type(dpi) is not int or dpi <= 0:
        raise ValueError('Detection DPI must be positive')
    try:
        for index, (packet, target) in enumerate(jobs):
            if cancelled():
                manifest['status'] = 'cancelled'
                break
            target.parent.mkdir(parents=True, exist_ok=True)
            images = []
            for identity in packet['sheet_ids']:
                rgb = natural_image(model, model.state['sheets'][identity])
                encoded = encode_sheet_png(rgb, dpi, output_size)
                images.append((encoded.data, encoded.width, encoded.height))
            if len(images) == 1:
                with target.open('xb') as handle:
                    handle.write(images[0][0])
            else:
                with pymupdf.open() as document:
                    for data, width, height in images:
                        page = document.new_page(width=width*72/dpi, height=height*72/dpi)
                        page.insert_image(page.rect, stream=data)
                    with target.open('xb') as handle:
                        handle.write(document.tobytes(deflate=True))
            manifest['files'].append(dict(file=target.relative_to(destination).as_posix(),
                                         sheet_ids=packet['sheet_ids'], page_count=len(images), **({'unresolved_ownership':True} if packet.get('unresolved_ownership') else {})))
            atomic_json(destination / 'export.json', manifest)
            notify(dict(completed=index+1, total=len(jobs), file=target.name))
        else:
            if plan_assignment(saved_export_review(directory), pairings,allow_partial=plan.get('allow_partial',False)) != plan:
                raise ValueError('Review changed during export. Recheck these outputs before using them.')
            manifest['status'] = 'complete'
    except Exception as exc:
        manifest['status'] = 'failed'
        manifest['errors'].append(str(exc))
        raise
    finally:
        atomic_json(destination / 'export.json', manifest)
    return destination, manifest
