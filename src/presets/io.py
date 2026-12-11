"""Create, import and export user presets (.sspreset = zip of the preset folder)."""
import json
import shutil
import zipfile
from pathlib import Path
from .registry import PresetError, user_dir, load_preset_folder, all_presets
from .validate import validate_preset

MAX_BYTES = 20 * 1024 * 1024


def save_user_preset(data, assets=None, user_root=None):
    """Validate and write a preset (assets: {filename: bytes}). Revision bumps on overwrite."""
    root = Path(user_root) if user_root else user_dir()
    existing, _ = all_presets(root)
    if data.get('id') in existing and existing[data['id']].builtin:
        raise PresetError('Built-in presets cannot be overwritten; duplicate it under a new id.')
    data = dict(data, builtin=False)
    folder = root / str(data.get('id', ''))
    if (folder / 'preset.json').is_file():
        data['revision'] = max(data.get('revision', 1), load_preset_folder(folder).revision + 1)
    staging = root / f".{data.get('id', 'x')}.tmp"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    try:
        for name, blob in (assets or {}).items():
            if Path(name).name != name:
                raise PresetError('Asset names must not contain folders.')
            (staging / name).write_bytes(blob)
        errors = validate_preset(data, staging)
        if errors:
            raise PresetError('; '.join(errors))
        (staging / 'preset.json').write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
        shutil.rmtree(folder, ignore_errors=True)
        staging.rename(folder)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return load_preset_folder(folder)


def export_preset(preset, destination):
    destination = Path(destination)
    with zipfile.ZipFile(destination, 'w', zipfile.ZIP_DEFLATED) as z:
        for f in sorted(preset.directory.iterdir()):
            if f.is_file():
                z.write(f, f.name)
    return destination


def import_preset(archive, user_root=None):
    """Import a .sspreset. Unsafe member names, oversize archives and invalid presets are rejected."""
    try:
        z = zipfile.ZipFile(archive)
    except zipfile.BadZipFile as exc:
        raise PresetError('That file is not a valid preset archive.') from exc
    with z:
        infos = z.infolist()
        if sum(i.file_size for i in infos) > MAX_BYTES:
            raise PresetError('Preset archive is too large.')
        if any(Path(i.filename).name != i.filename or i.filename.startswith('.') for i in infos):
            raise PresetError('Preset archive must not contain folders or paths.')
        if 'preset.json' not in z.namelist():
            raise PresetError('Archive has no preset.json.')
        data = json.loads(z.read('preset.json'))
        assets = {i.filename: z.read(i) for i in infos if i.filename != 'preset.json'}
    return save_user_preset(data, assets, user_root)


def delete_user_preset(preset_id, user_root=None):
    """Soft delete: moves the folder to `trash/`."""
    root = Path(user_root) if user_root else user_dir()
    folder = root / preset_id
    if not (folder / 'preset.json').is_file():
        raise PresetError(f'No user preset {preset_id}.')
    trash = root / 'trash'
    trash.mkdir(exist_ok=True)
    target = trash / preset_id
    shutil.rmtree(target, ignore_errors=True)
    folder.rename(target)
