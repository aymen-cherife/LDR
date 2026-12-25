"""Test-only entry points exercising the retained storage and verified-rerun APIs."""
import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from ldr import processes
from ldr.sqlite_store import TraceStore

REPO = Path(__file__).resolve().parents[1]


def detail_result(project, address, *, expected=None, expected_exit=None):
    source = ('import os\nfrom ldr.rerun import run_detail\nfrom ldr.interpreter import run_in_child\n'
              f'raise SystemExit(run_detail({address!r}, ".ldr", lambda args, seed: run_in_child(args, os.getcwd(), seed)))\n')
    result = processes.run([sys.executable, '-c', source], cwd=project,
                           env=dict(os.environ, PYTHONPATH=str(REPO)), capture_output=True, text=True)
    code = expected if expected is not None else expected_exit
    if code is not None:
        assert result.returncode == code, result.stdout + result.stderr
    return result


def read_saved(project, frame=None, *, run_id=None, environment=False, boundaries=False, offset=0, limit=20, expected=None, expected_exit=None):
    directory = Path(project)/'.ldr'
    with closing(sqlite3.connect(directory/'traces.sqlite3')) as c:
        if run_id is None:
            row = c.execute('SELECT id FROM runs ORDER BY started_ns DESC LIMIT 1').fetchone()
            run_id = row[0] if row else None
    error = ''
    if environment:
        owner, data = TraceStore.read_environment(directory, run_id)
        document = {'run_id':owner, 'environment':data}
        if data is None:error=f'No environment was recorded for run {owner}'
    elif boundaries:
        owner, data = TraceStore.read_boundaries(directory, run_id, offset=offset, limit=limit)
        document = {'run_id':owner, 'boundaries':data}
    else:
        owner, data = TraceStore.read_deep(directory, run_id, frame, offset=offset, limit=limit)
        document = {'run_id':owner, 'frames' if frame is None else 'frame':data}
        if frame is not None and data is None:
            state, detail = TraceStore.read_call(directory, run_id, frame)
            document={'run_id':run_id, 'address':frame, 'state':state, 'call':detail}
            if detail is None:error=f'Detail was not kept for {frame} in run {run_id}'
    return SimpleNamespace(returncode=2 if error else 0, stdout=json.dumps(document), stderr=error)


def frame_values(project, run_id, address):
    path = (Path(project)/'.ldr/traces.sqlite3').resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(path, uri=True)) as connection:
        from contextlib import nullcontext
        source = SimpleNamespace(_connect=lambda: nullcontext(connection))
        return TraceStore.frame_values(source, run_id, address)
