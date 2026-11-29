"""Mac process checks must work without Linux procfs."""
from types import SimpleNamespace

from ldr import machine


def test_macos_processes_and_identity_use_system_process_table(monkeypatch):
    monkeypatch.setattr(machine, 'DARWIN', True, raising=False)
    monkeypatch.setattr(machine, 'WINDOWS', False)
    def run(args, **kwargs):
        if '-p' in args:
            return SimpleNamespace(returncode=0, stdout='Mon Jan  1 00:00:00 2024 /usr/bin/python3\n')
        return SimpleNamespace(returncode=0, stdout=' 123 1 /usr/bin/python3 00:03.50\n')
    monkeypatch.setattr(machine.processes, 'run', run)
    assert machine.list_processes() == [(123, 1, 'python3')]
    assert machine.process_identity(123)[1] == 'python3'
    assert machine._cpu_seconds(123) == 3.5


def test_macos_cpu_sample_uses_batched_process_times(monkeypatch):
    monkeypatch.setattr(machine, 'DARWIN', True, raising=False)
    monkeypatch.setattr(machine, 'WINDOWS', False)
    snapshots = iter([[(123, 1, 'python', 3.0)], [(123, 1, 'python', 5.0)]])
    monkeypatch.setattr(machine, '_darwin_processes', lambda: next(snapshots), raising=False)
    times = iter([(20, 100), (25, 110)])
    monkeypatch.setattr(machine, '_system_times', lambda: next(times))
    clock = iter([10.0, 12.0])
    monkeypatch.setattr(machine.time, 'perf_counter', lambda: next(clock))
    monkeypatch.setattr(machine.time, 'sleep', lambda _: None)
    sample = machine.sample_cpu(2)
    assert sample['percent'] == 50.0
    assert sample['processes'] == {123: 100.0}


def test_macos_open_file_holders_use_lsof(monkeypatch):
    monkeypatch.setattr(machine, 'DARWIN', True, raising=False)
    monkeypatch.setattr(machine, 'WINDOWS', False)
    monkeypatch.setattr(machine.processes, 'run', lambda *a, **k: SimpleNamespace(stdout='p123\n', returncode=0))
    monkeypatch.setattr(machine, 'process_identity', lambda pid: (0, 'python'))
    assert machine.holders('/tmp/database') == [(123, 'python')]
