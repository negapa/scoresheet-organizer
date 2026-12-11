"""Loads built-in and user presets; resolves legacy form_format ids."""
import json
import os
from pathlib import Path
from .models import preset_from_dict
from .validate import validate_preset

ROOT = Path(__file__).resolve().parents[2] / 'presets'
LEGACY_IDS = {'rcf': 'rcf-60', 'notch': 'asian-youth', 'ascc': 'asian-youth'}


class PresetError(ValueError):
    pass


def user_dir():
    return Path(os.environ.get('SSO_PRESET_DIR') or Path.home() / '.scoresheet-organizer' / 'presets')


def load_preset_folder(folder, builtin=False):
    folder = Path(folder)
    data = json.loads((folder / 'preset.json').read_text(encoding='utf-8'))
    data['builtin'] = builtin
    errors = validate_preset(data, folder)
    if errors:
        raise PresetError(f'{folder.name}: ' + '; '.join(errors))
    return preset_from_dict(data, folder)


def all_presets(user_root=None):
    """Return ({id: Preset}, {folder: problem}). Built-ins win; a broken user preset is skipped, never fatal."""
    found, problems = {}, {}
    for builtin, root in ((True, ROOT / 'builtin'), (False, Path(user_root) if user_root else user_dir())):
        if not root.is_dir():
            continue
        for folder in sorted(p for p in root.iterdir() if (p / 'preset.json').is_file()):
            try:
                preset = load_preset_folder(folder, builtin)
            except (PresetError, ValueError, OSError) as exc:
                if builtin:
                    raise
                problems[folder.name] = str(exc)
                continue
            if preset.id in found:
                problems[folder.name] = f'duplicate id {preset.id}; built-in wins'
                continue
            found[preset.id] = preset
    return found, problems


def get_preset(preset_id, user_root=None):
    presets, _ = all_presets(user_root)
    preset_id = LEGACY_IDS.get(preset_id, preset_id)
    if preset_id not in presets:
        raise PresetError(f'Unknown sheet preset: {preset_id}')
    return presets[preset_id]


def preset_for_format(form_format):
    """Legacy `form_format` ('rcf', 'notch', 'ascc') -> its built-in preset."""
    return get_preset(form_format)
