"""Old layouts are rejected before journal policy or schema writes."""
import sqlite3
import pytest
from ldr.sqlite_store import TraceStore, storage_settings


def test_old_layout_is_never_modified(tmp_path):
    store = tmp_path/'.ldr'
    store.mkdir()
    path = store/'traces.sqlite3'
    with sqlite3.connect(path) as c:
        c.execute('CREATE TABLE runs (id TEXT, started_ns INTEGER)')
        c.execute("INSERT INTO runs VALUES ('evidence', 1)")
    before = path.read_bytes()
    with pytest.raises(ValueError, match='old database layout.*new .ldr'):
        TraceStore.start(store, {'runner':'run','target':'app.py'}, *storage_settings(tmp_path))
    assert path.read_bytes() == before


def test_machine_check_does_not_maintain_an_old_database(tmp_path):
    from ldr import machine
    store = tmp_path/'.ldr'
    store.mkdir()
    path = store/'traces.sqlite3'
    with sqlite3.connect(path) as c:
        c.execute('CREATE TABLE runs (id TEXT, started_ns INTEGER)')
        c.execute("INSERT INTO runs VALUES ('evidence', 1)")
    before = path.read_bytes()
    report = machine.check(str(store), keep=2, sample=False, python_start=False)
    assert any('old database layout' in p.text for p in report.problems)
    assert path.read_bytes() == before
