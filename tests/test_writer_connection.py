"""Writer lifetime, durability settings and P2 evidence compatibility."""
import json
import marshal
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from ldr import sqlite_store


def invocation():
    return {'runner': 'run', 'target': 'app.py', 'args': [], 'signature_version': sqlite_store.SIGNATURE_VERSION}


def start(tmp_path):
    return sqlite_store.TraceStore.start(tmp_path / '.ldr', invocation(), 1000, 30)


def test_one_connection_for_all_batches_and_explicit_close(tmp_path, monkeypatch):
    original = sqlite3.connect
    opened = []
    def connect(*args, **kwargs):
        result = original(*args, **kwargs)
        opened.append(result)
        return result
    monkeypatch.setattr(sqlite3, 'connect', connect)
    store = start(tmp_path)
    for _ in range(3):
        store.append_stream('main', [], [], [])
    assert len(opened) == 1
    store.close()
    with pytest.raises(sqlite3.ProgrammingError):
        opened[0].execute('SELECT 1')


def test_dropped_writer_owner_closes_its_handle(tmp_path):
    import gc
    import weakref
    store = start(tmp_path)
    with store._connect() as connection:
        reference = weakref.ref(store)
    del store
    gc.collect()
    assert reference() is None
    with pytest.raises(sqlite3.ProgrammingError):
        connection.execute('SELECT 1')


@pytest.mark.parametrize('version,mode,sync', [
    ((3, 51, 2), 'truncate', 2), ((3, 51, 3), 'wal', 1),
    ((3, 50, 6), 'truncate', 2), ((3, 50, 7), 'wal', 1),
    ((3, 44, 5), 'truncate', 2), ((3, 44, 6), 'wal', 1),
    ((3, 52, 0), 'wal', 1),
])
def test_safe_journal_and_connection_local_sync(tmp_path, monkeypatch, version, mode, sync):
    monkeypatch.setattr(sqlite3, 'sqlite_version_info', version)
    store = start(tmp_path)
    try:
        with store._connect() as connection:
            assert connection.execute('PRAGMA journal_mode').fetchone() == (mode,)
            assert connection.execute('PRAGMA synchronous').fetchone() == (sync,)
    finally:
        if hasattr(store, 'close'):
            store.close()


def fingerprint(ordinal):
    return (ordinal, f'app.py:f#{ordinal}', None, 'f', None,
            [('ret', '', 'a' * 32)], None, b'abcdefgh', 'same')


def test_writer_ownership_does_not_change_record_visible_store_fields(tmp_path):
    from ldr.sink import RemoteStore
    expected = ['path', '_comparison', '_reference_selected', 'run_id', 'batch_size',
                'busy_timeout', 'capture_lines', 'capture_deep', 'capture_boundaries',
                'first_calls', 'last_calls', 'reference_run', 'reference_roots', 'walk_ceiling']
    store = sqlite_store.TraceStore(str(tmp_path/'db'), 'r', 1000, 30)
    remote = RemoteStore(str(tmp_path/'db'), 'r', 1000, 30)
    assert list(vars(store)) == expected
    assert list(vars(remote)) == expected + ['sink', '_client', '_connect_lock']
    store.close()


def test_writer_handoff_between_threads_keeps_every_row(tmp_path):
    store = start(tmp_path)
    def write(worker):
        for ordinal in range(1, 5):
            store.append_stream(worker, [], [fingerprint(ordinal)],
                                [(ordinal, 'exit', 'return', '', 'int', 1)])
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(write, ['one', 'two']))
    store.build_lookup()
    with store._connect() as connection:
        assert connection.execute('SELECT COUNT(*) FROM call_records').fetchone() == (8,)
        columns = [row[1] for row in connection.execute('PRAGMA table_info(value_sizes)')]
        assert 'ordinal' in columns and 'address' not in columns
        rows = sqlite_store.value_size_rows(connection, store.run_id)
        assert len(rows) == 8
        assert {row[1] for row in rows} == {f'app.py:f#{i}' for i in range(1, 5)}
        assert connection.execute('PRAGMA integrity_check').fetchone() == ('ok',)
    store.close()


def test_legacy_size_rows_and_previous_run_remain_readable(tmp_path, monkeypatch):
    directory = tmp_path / '.ldr'
    directory.mkdir()
    with sqlite3.connect(directory / 'traces.sqlite3') as connection:
        connection.execute('CREATE TABLE value_sizes (run_id TEXT, worker TEXT, address TEXT, '
                           'phase TEXT, role TEXT, name TEXT, type TEXT, nodes INTEGER)')
        connection.executescript(sqlite_store.SCHEMA)
        connection.execute('INSERT INTO runs VALUES (?, ?, ?, ?)',
                           ('old', 1, json.dumps(invocation()), json.dumps({'ok': True, 'files': {}})))
        connection.execute('INSERT INTO call_records VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                           ('old', 'main', 1, 'app.py:f#1', None, 'f', None, None,
                            b'abcdefgh', marshal.dumps([('ret', '', 'a'*32)]), 'same'))
        connection.execute('INSERT INTO value_sizes VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                           ('old', 'main', 'app.py:f#1', 'exit', 'return', '', 'int', 1))
    store = start(tmp_path)
    snapshot = store.comparison_snapshot('old')
    assert snapshot[0] == 'old' and 'app.py:f#1' in snapshot[1]
    store.append_stream('main', [], [fingerprint(1)], [(1, 'exit', 'return', '', 'int', 1)])
    store.build_lookup()
    with store._connect() as connection:
        old = sqlite_store.value_size_rows(connection, 'old')
        new = sqlite_store.value_size_rows(connection, store.run_id)
        assert old == new == [('main', 'app.py:f#1', 'exit', 'return', '', 'int', 1)]
        assert connection.execute('PRAGMA integrity_check').fetchone() == ('ok',)
    assert store.comparison_result({})['same'] == 1
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / 'evaluation'))
    from evaluation.same_records import raw_tables
    assert raw_tables(tmp_path)['value_sizes']['rows'] == [list(new[0])]
    store.close()


def test_walk_probe_keeps_call_paths_and_size_rows(tmp_path):
    import os
    import sys
    from pathlib import Path
    from ldr import processes
    repo = Path(__file__).resolve().parents[1]
    (tmp_path / 'app.py').write_text('def f(items):\n return len(items)\nf([1,2,3])\n')
    output = tmp_path / 'walks'
    env = dict(os.environ, PYTHONHASHSEED='0', LDR_PROBE_OUT=str(output),
               PYTHONPATH=os.pathsep.join((str(repo/'evaluation/walk_probe'), str(repo))))
    result = processes.run([sys.executable, '-m', 'ldr', 'run', 'app.py', '--timeout=0'],
                           cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert 'Error in sitecustomize' not in result.stderr
    rows = [json.loads(line) for path in tmp_path.glob('walks.*')
            for line in path.read_text().splitlines()]
    calls = [row for row in rows if row[0] == 'call']
    assert calls and {row[1] for row in calls} == {'app.py:f#1'}
    with sqlite3.connect(tmp_path / '.ldr/traces.sqlite3') as connection:
        sizes = sqlite_store.value_size_rows(connection,
                    connection.execute('SELECT id FROM runs').fetchone()[0])
    assert sum(row[-1] for row in sizes) == sum(row[3] for row in rows if type(row[0]) is int)


@pytest.mark.parametrize('victim', ['program', 'supervisor'])
def test_killed_process_keeps_database_integrity(tmp_path, victim):
    import os
    import signal
    import sys
    from pathlib import Path
    from ldr import processes
    repo = Path(__file__).resolve().parents[1]
    kill = int(getattr(signal, 'SIGKILL', signal.SIGTERM))
    (tmp_path / 'app.py').write_text(
        'import os\ndef f(value):\n return value\n'
        'for n in range(2500):\n f(n)\n'
        f'os.kill(os.get{("ppid" if victim == "supervisor" else "pid")}(), {kill})\n'
        'os._exit(17)\n')
    result = processes.run([sys.executable, '-m', 'ldr', 'run', 'app.py', '--timeout=0'],
                           cwd=tmp_path, env=dict(os.environ, PYTHONPATH=str(repo)),
                           capture_output=True, text=True)
    assert result.returncode != 0
    with sqlite3.connect(tmp_path / '.ldr/traces.sqlite3') as connection:
        assert connection.execute('PRAGMA integrity_check').fetchone() == ('ok',)
        run_id = connection.execute('SELECT id FROM runs').fetchone()[0]
        count = sum(connection.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                    for table in ('call_records', 'call_records_stage'))
        assert 1500 <= count <= 2500
        assert sqlite_store.value_size_rows(connection, run_id)


@pytest.mark.parametrize('legacy', [False, True])
def test_cleanup_deletes_every_present_size_representation(tmp_path, legacy):
    from ldr import machine, previous
    with sqlite3.connect(tmp_path / 'cleanup.sqlite3') as connection:
        connection.executescript(sqlite_store.SCHEMA)
        connection.executemany('INSERT INTO runs VALUES (?, ?, ?, ?)',
            [('dead', 1, '{}', '{}'), ('keep', 2, '{}', '{}')])
        if legacy:
            connection.execute('CREATE TABLE value_sizes_legacy AS SELECT run_id,worker,CAST(ordinal AS TEXT) AS address,phase,role,name,type,nodes FROM value_sizes')
            connection.executemany('INSERT INTO value_sizes_legacy VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                [(run, 'main', 'f#1', 'entry', 'argument', 'x', 'int', 1) for run in ['dead', 'keep']])
        machine.delete_rows(connection, ['dead'])
        assert connection.execute('SELECT id FROM runs').fetchall() == [('keep',)]
        tables = previous.run_tables(connection)
        assert ('value_sizes_legacy' in tables) is legacy
        for table in tables:
            assert connection.execute(f'SELECT count(*) FROM {table} WHERE run_id=?', ('dead',)).fetchone() == (0,)
        if legacy:
            assert connection.execute('SELECT run_id FROM value_sizes_legacy').fetchall() == [('keep',)]


def test_rollback_journal_is_selected_before_startup_can_write(tmp_path, monkeypatch):
    original = sqlite3.connect
    monkeypatch.setattr(sqlite3, 'sqlite_version_info', (3, 51, 2))
    class Checked(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            if sql.upper().startswith('PRAGMA AUTO_VACUUM ='):
                assert super().execute('PRAGMA journal_mode').fetchone() == ('truncate',)
            return super().execute(sql, *args, **kwargs)
    monkeypatch.setattr(sqlite3, 'connect', lambda *a, **kw: original(*a, factory=Checked, **kw))
    first = start(tmp_path)
    second = start(tmp_path)
    first.close()
    second.close()


def test_reopened_writer_keeps_the_rollback_journal_policy(tmp_path, monkeypatch):
    monkeypatch.setattr(sqlite3, 'sqlite_version_info', (3, 51, 2))
    store = start(tmp_path)
    store.close()
    store.append_stream('main', [])
    with store._connect() as connection:
        assert connection.execute('PRAGMA journal_mode').fetchone() == ('truncate',)
        assert connection.execute('PRAGMA synchronous').fetchone() == (2,)
    store.close()
