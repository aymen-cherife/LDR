"""Timing evidence is materialized for retained calls, including late failures."""
import sqlite3
import pytest
from ldr.call_stream import CallStream
from ldr.sqlite_store import TraceStore
from ldr.tracer import Recorder
from ldr.timing import CallTiming


@pytest.mark.parametrize('failure', [False, True])
def test_only_kept_calls_build_timing_dictionaries(tmp_path, monkeypatch, failure):
    functions = {}
    source = 'def f(n):\n'
    if failure:
        source += ' if n == 9: raise ValueError("late")\n'
    source += ' return n\n'
    exec(compile(source, str(tmp_path / 'program.py'), 'exec'), functions)
    store = TraceStore.start(tmp_path / '.ldr', {'runner': 'run', 'target': 'program.py'}, 1000, 30, first_calls=1)
    recorder = Recorder([str(tmp_path)], project_root=str(tmp_path), build_tree=False)
    recorder.call_stream = CallStream(store, 'main')
    snapshots = []
    original = CallTiming.snapshot
    def snapshot(self, at, *, complete):
        result = original(self, at, complete=complete)
        snapshots.append(result)
        return result
    monkeypatch.setattr(CallTiming, 'snapshot', snapshot)
    recorder.start()
    try:
        for n in range(10):
            try:
                functions['f'](n)
            except ValueError:
                assert failure and n == 9
    finally:
        recorder.stop()
    recorder.call_stream.finish()
    store.finish({})
    with sqlite3.connect(store.path) as connection:
        kept, = connection.execute('SELECT COUNT(*) FROM stream_calls').fetchone()
        recorded, = connection.execute('SELECT COUNT(*) FROM call_records').fetchone()
    store.close()
    assert recorded == 10
    assert kept == (2 if failure else 1)
    assert len(snapshots) == kept
    assert all(value['complete'] for value in snapshots)
