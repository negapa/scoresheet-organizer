"""Isolated PDF worker; JSON lines keep native work outside the UI process."""
import json
from pathlib import Path
import sys

from .processing import run_detection
from .selection import SelectedPdf


def main():
    job = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
    def emit(event):
        print(json.dumps(event, ensure_ascii=True), flush=True)
    try:
        run, report = run_detection([SelectedPdf(**p) for p in job['pdfs']], job['output'],
            category_links=job['links'], analyze_fullness=True,
            notify=emit, cancelled=lambda: Path(job['cancel_file']).exists(), dpi=job.get('dpi', 150),
            form_format=job.get('form_format', 'notch'))
        emit(dict(kind='finished', run=str(run), status=report['status']))
    except Exception as exc:
        emit(dict(kind='failed', error=str(exc)))
        raise SystemExit(1)


if __name__ == '__main__':
    main()
