"""Conservative cleanup of app-owned work; source PDFs and exports are retained."""
import json
import os
from pathlib import Path
import shutil


def default_output_folder():
    configured = os.environ.get('SSO_OUTPUT_DIR')
    if configured:
        return Path(configured)
    documents = Path.home() / 'Documents'
    return (documents if documents.is_dir() else Path.home()) / 'ScoresheetOrganizer'


def move_working_run(directory, output_folder):
    """Move a selected run without merging or overwriting another run."""
    source = Path(directory).resolve()
    output = Path(output_folder).resolve()
    destination = output / source.name
    if destination == source:
        return source
    if output.is_relative_to(source):
        raise ValueError('Choose an output folder outside the selected run.')
    if not (source / 'run.json').is_file():
        raise ValueError('The selected run is missing run.json.')
    report = json.loads((source / 'run.json').read_text(encoding='utf-8'))
    if any(Path(item['path']).resolve().is_relative_to(source) for item in report.get('inputs', [])):
        raise ValueError('Move source PDFs outside the run before moving its working files.')
    if destination.exists():
        raise ValueError('The output folder already contains a run with this name.')
    # Detection and review assets use relative paths. The pairing pointer is
    # absolute, so prepare its replacement before moving anything.
    pointer = source / 'desktop_pairings.json'
    replacement = None
    if pointer.exists():
        data = json.loads(pointer.read_text(encoding='utf-8'))
        pairing = Path(data['path'])
        if pairing.is_absolute() and pairing.resolve().is_relative_to(source):
            data['path'] = str(destination / pairing.resolve().relative_to(source))
            replacement = json.dumps(data, ensure_ascii=False)
    output.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source), str(destination))
    try:
        if replacement is not None:
            pending = destination / 'desktop_pairings.move.tmp'
            pending.write_text(replacement, encoding='utf-8')
            pending.replace(destination / pointer.name)
    except OSError:
        shutil.move(str(destination), str(source))
        raise
    return destination


def cleanup_intermediates(directory):
    """Remove unused debug derivatives, preserving everything needed to reopen.

    Normalized/manual crops, metadata, pairing evidence, page overlays and review
    decisions remain. Source pages are rendered on demand, not stored as caches.
    """
    root = Path(directory).resolve()
    report = json.loads((root / 'run.json').read_text(encoding='utf-8'))
    removed = []
    for page in report.get('pages', []):
        folder = (root / page['metadata']).resolve().parent
        if not folder.is_relative_to(root) or folder == root:
            raise ValueError('Working file path is outside the detection run')
        for path in [folder / 'lines.png', *folder.glob('sheet_*_overlay.png')]:
            if path.is_file() and not path.is_symlink():
                path.unlink()
                removed.append(path.relative_to(root).as_posix())
    return removed


def delete_working_run(directory):
    root = Path(directory).resolve()
    if not root.name.startswith('detection_') or Path(directory).is_symlink():
        raise ValueError('Choose an app-created detection run')
    report = json.loads((root / 'run.json').read_text(encoding='utf-8'))
    if report.get('stage') not in (2, 3) or 'inputs' not in report:
        raise ValueError('This is not a detection run')
    if any(Path(item['path']).resolve().is_relative_to(root) for item in report['inputs']):
        raise ValueError('This folder contains a source PDF; move it before deleting working files')
    if any(root.rglob('export.json')) or any(p.is_symlink() or p.is_junction() for p in root.rglob('*')):
        raise ValueError('This folder contains exports or linked folders; keep it and choose a new run')
    shutil.rmtree(root)
