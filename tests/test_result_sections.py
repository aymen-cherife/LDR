"""SQLite-backed results retain complete canonical content and explicit failures."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
from unittest.mock import patch

import pytest

from ldr import cli, machine, store
from ldr.call_capture import capture_metadata
from ldr.native_bridge import reader_metadata
from ldr.sqlite_store import TraceStore
from ldr.summary import summarize


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode('ascii')


@pytest.fixture
def writer(tmp_path):
    value = TraceStore.start(tmp_path, {'runner': 'run', 'target': 'app.py', 'arguments': []}, 1000, 5)
    try:
        yield value
    finally:
        value.close()


def payload(writer):
    return {'status': {'run_id': writer.run_id, 'ok': False, 'exit_code': 1},
            'scope': {'label': '\ud800é', 'ratio': -0.0},
            'failures': [{'error': 'complete evidence ' * 10000, 'ordinal': 1}],
            'findings': [{'text': 'finding ' * 1000, 'ordinal': n} for n in range(30)]}


def published(tmp_path, writer):
    source = payload(writer)
    cli._write_result('result', source, str(tmp_path), store=writer)
    owned = tmp_path/'runs'/writer.run_id/'result.json'
    return source, owned, json.loads(owned.read_text())


def test_sections_are_stored_once_and_reconstruct_canonical_bytes(tmp_path, writer):
    source, owned, document = published(tmp_path, writer)
    refs = document['section_references']
    assert refs['run_id'] == writer.run_id
    assert refs['reader'] == 'ldr.store.read_result'
    assert (owned.parent/refs['database']).resolve() == tmp_path/'traces.sqlite3'
    assert set(refs['sections']) == {'failures', 'findings'}
    for name, info in refs['sections'].items():
        assert document[name] == {'sqlite_section': name}
        assert info['characters'] > 0
    expected = {**source, **reader_metadata(), **capture_metadata()}
    for path in (tmp_path/'latest/result.json', owned):
        assert hashlib.sha256(canonical(store.read_result(path))).digest() == hashlib.sha256(canonical(expected)).digest()
    assert source == payload(writer)
    assert owned.stat().st_size < len(canonical(source)) // 10
    expected_preview, _ = summarize(expected)
    actual_preview = json.loads((tmp_path/'latest/result.json').read_text())
    for name in ('failures', 'findings'):
        assert actual_preview[name] == expected_preview[name]
    assert len((tmp_path/'latest/result.json').read_text()) < 30_000


@pytest.mark.parametrize("failure", [sqlite3.OperationalError("disk is full"), OSError("disk error"), EOFError("section connection closed")])
def test_no_reference_is_published_until_every_section_write_succeeds(tmp_path, writer, failure):
    original = writer.save_section
    calls = []
    def save(name, text):
        calls.append(name)
        if len(calls) == 2:
            raise failure
        original(name, text)
    with patch.object(writer, 'save_section', save):
        source, owned, document = published(tmp_path, writer)
    assert len(calls) == 2
    assert 'section_references' not in document
    assert canonical(document) == canonical({**source, **reader_metadata(), **capture_metadata()})
    preview = json.loads((tmp_path/'latest/result.json').read_text())
    assert preview['summary']['whole_in']['stored'] is False
    assert 'complete result' in preview['summary']['whole_in']['note']
    assert canonical(store.read_result(tmp_path/'latest/result.json')) == canonical(document)


@pytest.mark.parametrize('missing', ['database', 'run', 'section'])
def test_unavailable_reference_names_run_and_never_returns_preview(tmp_path, writer, missing):
    _, owned, _ = published(tmp_path, writer)
    writer.close()
    if missing == 'database':
        (tmp_path/'traces.sqlite3').rename(tmp_path/'removed.sqlite3')
    else:
        with closing(sqlite3.connect(tmp_path/'traces.sqlite3')) as connection, connection:
            if missing == 'run':
                connection.execute('DELETE FROM runs WHERE id=?', (writer.run_id,))
            else:
                connection.execute('DELETE FROM run_sections WHERE run_id=?', (writer.run_id,))
    for path in (tmp_path/'latest/result.json', owned):
        with pytest.raises(ValueError, match=writer.run_id):
            store.read_result(path)
    if missing == 'database':
        assert not (tmp_path/'traces.sqlite3').exists()


def test_reference_cannot_load_another_runs_sections(tmp_path, writer):
    _, owned, document = published(tmp_path, writer)
    document['section_references']['run_id'] = 'another'
    owned.write_bytes(canonical(document))
    with pytest.raises(ValueError, match='another run'):
        store.read_result(tmp_path/'latest/result.json')


def test_machine_merge_preserves_reference_and_canonical_content(tmp_path, writer):
    source, owned, before = published(tmp_path, writer)
    report = machine.Report(facts={'python': {'version': 'test', 'venv': None}})
    machine.save(str(tmp_path), report, run_id=writer.run_id)
    after = json.loads(owned.read_text())
    assert before['section_references'] == after['section_references']
    expected = {**source, **reader_metadata(), **capture_metadata()}
    expected['status'] = {**source['status'], 'machine': report.data()}
    assert canonical(store.read_result(tmp_path/'latest/result.json')) == canonical(expected)
    short = json.loads((tmp_path/'latest/result.json').read_text())
    assert short['summary']['full_result']['characters'] == owned.stat().st_size


def test_retention_removes_sections_with_the_run(tmp_path, writer):
    from ldr.previous import prune
    _, owned, _ = published(tmp_path, writer)
    writer.finish({'ok': False, 'exit_code': 1})
    writer.close()
    assert prune(str(tmp_path), keep=0) == [writer.run_id]
    with closing(sqlite3.connect(tmp_path/'traces.sqlite3')) as connection:
        assert connection.execute('SELECT count(*) FROM run_sections WHERE run_id=?', (writer.run_id,)).fetchone() == (0,)
    with pytest.raises((ValueError, OSError), match=writer.run_id):
        store.read_result(tmp_path/'latest/result.json')


def test_incomplete_publication_preserves_sections_and_bounded_preview(tmp_path, writer, monkeypatch):
    from types import SimpleNamespace
    from ldr.sink import Sink
    source, owned, before = published(tmp_path, writer)
    failure = {'kind': 'write', 'message': 'disk full'}
    run = SimpleNamespace(store=writer, directory=str(tmp_path), recording_failure=failure,
                          status=source['status'])
    monkeypatch.setattr(Sink, '_stopped_comparison', staticmethod(lambda *args: ''))
    monkeypatch.setattr('ldr.sink.recording_failure_text', lambda value: 'recording incomplete')
    Sink._finish_incomplete(run, 1)
    after = json.loads(owned.read_text())
    assert after['section_references'] == before['section_references']
    assert after['failures'] == {'sqlite_section': 'failures'}
    full = store.read_result(tmp_path/'latest/result.json')
    assert full['failures'] == source['failures']
    assert full['status']['incomplete'] == failure
    assert len((tmp_path/'latest/result.json').read_text()) < 30_000


def test_rerun_discloses_unavailable_result_with_its_run_id(tmp_path, writer, capsys):
    from ldr import rerun
    cli._write_result('rerun', payload(writer), str(tmp_path), store=writer, name='rerun')
    writer.close()
    (tmp_path/'traces.sqlite3').rename(tmp_path/'removed.sqlite3')
    rerun._latest_status(str(tmp_path))
    assert writer.run_id in capsys.readouterr().err


def test_concurrent_runs_keep_sections_and_machine_facts_with_their_owner(tmp_path, writer):
    from concurrent.futures import ThreadPoolExecutor
    other = TraceStore.start(tmp_path, {'runner': 'run', 'target': 'other.py', 'arguments': []}, 1000, 5)
    def publish(value):
        source = payload(value)
        source['failures'][0]['owner'] = value.run_id
        cli._write_result('result', source, str(tmp_path), store=value)
        report = machine.Report(facts={'owner': value.run_id, 'python': {'version': 'test', 'venv': None}})
        machine.save(str(tmp_path), report, run_id=value.run_id)
        return source
    try:
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(publish, value) for value in (writer, other)]
            originals = [future.result() for future in futures]
        for value, source in zip((writer, other), originals):
            full = store.read_result(tmp_path/'runs'/value.run_id/'result.json')
            assert full['failures'] == source['failures']
            assert full['status']['machine']['facts']['owner'] == value.run_id
        assert store.read_result(tmp_path/'latest/result.json')['status']['run_id'] == other.run_id
    finally:
        other.close()


def test_remote_section_write_waits_for_commit_and_raises_storage_errors(tmp_path):
    from ldr.sink import RemoteStore
    class Client:
        def send(self, message):
            pytest.fail('section publication must wait for a committed reply')
        def request(self, message):
            assert message == ('section', 'failures', '[]')
            return ('read_error', 'disk full')
    remote = RemoteStore(str(tmp_path/'traces.sqlite3'), 'r', 1000, 5)
    remote._client = Client()
    with pytest.raises(sqlite3.OperationalError, match='disk full'):
        remote.save_section('failures', '[]')


@pytest.mark.parametrize('fails', [False, True])
def test_section_reply_follows_the_committed_write(tmp_path, writer, monkeypatch, fails):
    import marshal
    import threading
    from types import SimpleNamespace
    from ldr.sink import Sink
    completed = []
    original = writer.save_section
    def save(name, text):
        if fails:
            raise sqlite3.OperationalError('disk full')
        original(name, text)
        completed.append(name)
    monkeypatch.setattr(writer, 'save_section', save)
    run = SimpleNamespace(store=writer, write_lock=threading.Lock())
    sink = object.__new__(Sink)
    monkeypatch.setattr(sink, '_run_for', lambda settings: run)
    messages = iter([('attach', {}), ('section', 'failures', '[]')])
    replies = []
    class Connection:
        def recv_bytes(self):
            try:
                return marshal.dumps(next(messages))
            except StopIteration:
                raise EOFError
        def send_bytes(self, reply):
            reply = marshal.loads(reply)
            if not fails:
                assert completed == ['failures']
            replies.append(reply)
        def close(self): pass
    sink._serve(Connection())
    if fails:
        assert replies and replies[0][0] == 'read_error' and 'disk full' in replies[0][1]
    else:
        assert replies == [('ok', None)]
