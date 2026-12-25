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


def test_caller_is_labelled_without_a_stop_command():
    report = machine.Report()
    report.processes = [dict(pid=10, name='agent', started='now', percent_of_one_core=20, ldr=False, caller=True),
                        dict(pid=20, name='worker', started='now', percent_of_one_core=10, ldr=False, caller=False)]
    lines = report.process_lines()
    assert 'caller' in lines[0]
    assert 'stop:' not in lines[0]
    assert 'stop:' in lines[1]


def test_stop_command_uses_the_current_platform(monkeypatch):
    report = machine.Report()
    report.processes = [dict(pid=20, name='worker', started='now', percent_of_one_core=10, ldr=False)]
    monkeypatch.setattr(machine, 'WINDOWS', False)
    line, = report.process_lines()
    assert 'kill 20' in line and 'taskkill' not in line
    monkeypatch.setattr(machine, 'WINDOWS', True)
    line, = report.process_lines()
    assert 'taskkill /PID 20 /F' in line and 'Linux' not in line


def test_locked_database_problem_does_not_offer_to_stop_the_caller(monkeypatch):
    import os
    monkeypatch.setattr(machine, 'list_processes', lambda: [(os.getpid(),100,'ldr'),(100,1,'shell')])
    report = machine.Report(problems=[machine.Problem('database_locked','held by shell',100,'taskkill /PID 100 /F','kill 100')])
    report.finalize()
    line = report.problems[0].line()
    assert 'caller' in line and 'stop:' not in line
