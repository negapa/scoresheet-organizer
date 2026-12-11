"""Opens the operating system's own file or folder window on the computer running the app.

The browser cannot give a web page real file paths, but this app runs on the user's own
computer, so the server asks Windows (via Tk, part of Python) to show the usual picker.
It runs in its own process so a window problem can never freeze the app.

    python -m src.web.picker files [start_folder]   (several PDFs)
    python -m src.web.picker file [start_folder]    (one PDF)
    python -m src.web.picker folder [start_folder]
"""
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def show(kind, start=''):
    import tkinter as tk
    from tkinter import filedialog
    root = tk.Tk()
    root.withdraw()
    root.attributes('-topmost', True)   # appear above the browser instead of behind it
    root.update()
    initial = Path(start).expanduser() if start else None
    while initial is not None and not initial.is_dir():
        initial = initial.parent if initial.parent != initial else None
    initial = str(initial) if initial is not None else None
    try:
        kinds = [('PDF files', '*.pdf'), ('All files', '*.*')]
        if kind == 'files':
            chosen = list(filedialog.askopenfilenames(title='Choose scanned PDFs', initialdir=initial, filetypes=kinds))
        elif kind == 'file':
            one = filedialog.askopenfilename(title='Choose a PDF with a sample sheet', initialdir=initial, filetypes=kinds)
            chosen = [one] if one else []
        elif kind == 'output':
            folder = filedialog.askdirectory(title='Choose an output folder', initialdir=initial, mustexist=False)
            chosen = [folder] if folder else []
        else:
            folder = filedialog.askdirectory(title='Choose a folder of scanned PDFs', initialdir=initial, mustexist=True)
            chosen = [folder] if folder else []
    finally:
        root.destroy()
    return [str(Path(p)) for p in chosen]


def run_picker(kind, start=''):
    """Returns the chosen paths ([] if the person cancelled). Raises ValueError if no window can be shown."""
    if kind not in ('files', 'file', 'folder', 'output'):
        raise ValueError('Choose files or a folder.')
    try:
        done = subprocess.run([sys.executable, '-m', 'src.web.picker', kind, start], cwd=REPO,
                              capture_output=True, text=True, encoding='utf-8', timeout=1800)
    except subprocess.TimeoutExpired:
        return []
    if done.returncode != 0:
        raise ValueError('The file window could not be opened on this computer. Type or paste the paths instead.')
    return json.loads(done.stdout.strip().splitlines()[-1])


if __name__ == '__main__':
    print(json.dumps(show(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else '')))
