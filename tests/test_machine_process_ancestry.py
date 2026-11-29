"""A reused process ID must not turn an unrelated process into LDR's child."""
import json
from ldr import machine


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
