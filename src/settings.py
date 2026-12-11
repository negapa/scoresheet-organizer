"""Where the app keeps its files. Edit settings.json (next to run.py) to put them on another drive.

    {"data_dir": "D:/ScoresheetOrganizer/data", "output_dir": "D:/ScoresheetOrganizer/output"}

Use forward slashes (or doubled backslashes) in the paths: a single backslash is not valid JSON.

data_dir    runs index, wizard samples, background jobs, the problems log and your sheet types
output_dir  the suggested folder for detection working files and exported files
Environment variables (SSO_DATA_DIR, SSO_PRESET_DIR, SSO_OUTPUT_DIR) take precedence.
"""
import json
import os
from pathlib import Path

FILE = Path(__file__).resolve().parents[1] / 'settings.json'


def load(path=FILE):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ValueError(f'settings.json could not be read ({exc}). Fix or delete it.') from exc
    if not isinstance(data, dict):
        raise ValueError('settings.json must contain a JSON object.')
    return data


def apply_environment(path=FILE, environ=os.environ):
    """Turn settings into the environment variables the rest of the app already reads."""
    data = load(path)
    mapping = {'SSO_DATA_DIR': data.get('data_dir'), 'SSO_PRESET_DIR': data.get('preset_dir'),
               'SSO_OUTPUT_DIR': data.get('output_dir')}
    if data.get('data_dir') and not data.get('preset_dir'):
        mapping['SSO_PRESET_DIR'] = str(Path(data['data_dir']) / 'presets')
    for name, value in mapping.items():
        if value and not environ.get(name):
            environ[name] = str(value)
    return {k: environ.get(k) for k in mapping}
