"""Background jobs with progress and cancel. Detection runs in the existing isolated worker process."""
import json
import subprocess
import sys
import threading
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

REPO = Path(__file__).resolve().parents[2]
MAX_EVENTS = 500


@dataclass
class Job:
    id: str
    kind: str
    status: str = 'running'          # running | finished | failed | cancelled
    done: int = 0
    total: int = 0
    result: dict = field(default_factory=dict)
    error: str = ''
    events: deque = field(default_factory=lambda: deque(maxlen=MAX_EVENTS))
    sequence: int = 0                # total events ever emitted; lets clients resume
    cancel: threading.Event = field(default_factory=threading.Event)
    _process: object = None

    def emit(self, event):
        self.sequence += 1
        self.events.append((self.sequence, event))

    def public(self):
        return {'id': self.id, 'kind': self.kind, 'status': self.status, 'done': self.done,
                'total': self.total, 'result': self.result, 'error': self.error, 'events': self.sequence}

    def events_since(self, after):
        return [{'n': n, **e} for n, e in self.events if n > after]


class JobManager:
    def __init__(self, work_dir, on_run=None):
        self.on_run = on_run          # called with the run folder as soon as detection creates it
        self.work_dir = Path(work_dir)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.jobs = {}
        self._lock = threading.Lock()

    def get(self, job_id):
        job = self.jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        return job

    def _register(self, kind):
        job = Job(id=uuid4().hex[:12], kind=kind)
        with self._lock:
            self.jobs[job.id] = job
        return job

    def cancel(self, job_id):
        job = self.get(job_id)
        job.cancel.set()
        return job

    def start_detection(self, pdfs, output, links, form_format='notch', dpi=150):
        """Spawn src.detect_worker in its own process and stream its JSON lines."""
        job = self._register('detect')
        folder = self.work_dir / job.id
        folder.mkdir()
        spec = {'pdfs': pdfs, 'output': str(output), 'links': links, 'dpi': dpi, 'form_format': form_format,
                'cancel_file': str(folder / 'cancel')}
        (folder / 'job.json').write_text(json.dumps(spec), encoding='utf-8')
        job._process = subprocess.Popen([sys.executable, '-m', 'src.detect_worker', str(folder / 'job.json')],
                                        cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                        encoding='utf-8')
        threading.Thread(target=self._pump_detection, args=(job, folder), daemon=True).start()
        threading.Thread(target=self._watch_cancel, args=(job, folder), daemon=True).start()
        return job

    def _watch_cancel(self, job, folder):
        while job.status == 'running' and not job.cancel.wait(0.2):
            pass
        if job.status == 'running':
            (folder / 'cancel').write_text('1')

    def _pump_detection(self, job, folder):
        for line in job._process.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            kind = event.get('kind')
            if kind == 'started':
                job.total = event['total']
                job.result['run'] = event['run']
                if self.on_run:
                    self.on_run(Path(event['run']))
            elif kind == 'saved':
                job.done = event.get('completed', job.done)
            elif kind == 'finished':
                job.result.update(run=event['run'], run_status=event['status'])
            elif kind == 'failed':
                job.error = event['error']
            job.emit(event)
        code = job._process.wait()
        stderr = job._process.stderr.read()
        if job.cancel.is_set() and not job.error:
            job.status = 'cancelled'
        elif code == 0 and not job.error:
            job.status = 'finished'
        else:
            job.status = 'failed'
            tail = stderr.strip().splitlines()[-1] if stderr.strip() else ''
            job.error = job.error or tail or 'Worker failed.'
        job.emit({'kind': 'end', 'status': job.status})

    def start_thread(self, kind, target):
        """target(job) runs in a thread; it should poll job.cancel and set done/total/result."""
        job = self._register(kind)

        def runner():
            try:
                target(job)
                job.status = 'cancelled' if job.cancel.is_set() else 'finished'
            except Exception as exc:  # reported to the client, never crashes the server
                job.status, job.error = 'failed', str(exc)
            job.emit({'kind': 'end', 'status': job.status})
        threading.Thread(target=runner, daemon=True).start()
        return job
