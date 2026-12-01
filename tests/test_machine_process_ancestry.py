"""A reused process ID must not turn an unrelated process into LDR's child."""
import json
from ldr import machine


def test_linux_zombie_has_no_live_process_identity(monkeypatch):
    import io
    monkeypatch.setattr(machine, 'WINDOWS', False)
    monkeypatch.setattr(machine, 'DARWIN', False)
    monkeypatch.setattr(machine.os, 'sysconf', lambda _: 100, raising=False)
    fields = [b'Z'] + [b'0'] * 18 + [b'500']
    files = {
        '/proc/123/stat': lambda: io.BytesIO(b'123 (python) ' + b' '.join(fields)),
        '/proc/123/comm': lambda: io.StringIO('python\n'),
        '/proc/stat': lambda: io.BytesIO(b'btime 1000\n'),
    }
    monkeypatch.setattr('builtins.open', lambda path, *a, **k: files[path]())
    assert machine.process_identity(123) is None


def test_old_process_with_reused_parent_pid_is_not_an_ldr_descendant(tmp_path, monkeypatch):
    directory = tmp_path / 'run'
    directory.mkdir()
    (directory / 'state.json').write_text(json.dumps({'pid': 200}))
    monkeypatch.setattr(machine, 'list_processes', lambda: [(100, 200, 'old'), (200, 1, 'supervisor'), (300, 200, 'child')])
    started = {100: 100.0, 200: 200.0, 300: 300.0}
    monkeypatch.setattr(machine, 'process_identity', lambda pid: (started[pid], 'python') if pid in started else None)
    family = machine._ldr_pids({'live': [str(directory)]})
    assert 200 in family and 300 in family
    assert 100 not in family


def test_unknown_process_identity_is_not_assumed_to_be_an_ldr_descendant(tmp_path, monkeypatch):
    directory = tmp_path / 'run'
    directory.mkdir()
    (directory / 'state.json').write_text(json.dumps({'pid': 200}))
    monkeypatch.setattr(machine, 'list_processes', lambda: [(200, 1, 'supervisor'), (300, 200, 'unknown')])
    monkeypatch.setattr(machine, 'process_identity', lambda pid: (200.0, 'python') if pid == 200 else None)
    assert 300 not in machine._ldr_pids({'live': [str(directory)]})
