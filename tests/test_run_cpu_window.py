"""The run's CPU interval uses snapshots, including explicit missing exit data."""
from ldr import machine


def test_cpu_window_has_no_fixed_sleep_and_checks_process_identity(monkeypatch):
    ticks = iter([1.0, 3.0])
    systems = iter([(10, 100), (30, 200)])
    cpus = iter([0.1, 0.4])
    monkeypatch.setattr(machine.time, "perf_counter", lambda: next(ticks))
    monkeypatch.setattr(machine.time, "sleep", lambda seconds: (_ for _ in ()).throw(AssertionError("fixed sleep")))
    monkeypatch.setattr(machine, "_system_times", lambda: next(systems))
    monkeypatch.setattr(machine, "list_processes", lambda: [(42, 1, "python")])
    monkeypatch.setattr(machine, "process_identity", lambda pid: (100.0, "python"))
    monkeypatch.setattr(machine, "_cpu_seconds", lambda pid: next(cpus))
    # Test interval arithmetic at the snapshot boundary on every OS. macOS
    # collects one batched ps result instead of calling per-PID readers.
    monkeypatch.setattr(machine.RunCpu, "_snapshot", staticmethod(
        lambda: {42: (machine.process_identity(42), machine._cpu_seconds(42))}))
    window = machine.RunCpu()
    sample, facts = window.finish({})
    assert sample["processes"][42] == 15.0
    assert sample["percent"] == 20.0
    assert facts["elapsed_s"] == 2.0
    assert facts["exited"] == []


def test_cpu_window_discloses_exited_processes_and_pid_reuse(monkeypatch):
    monkeypatch.setattr(machine, "list_processes", lambda: [(42, 1, "python")])
    identity = [100.0]
    monkeypatch.setattr(machine, "process_identity", lambda pid: (identity[0], "python"))
    monkeypatch.setattr(machine, "_cpu_seconds", lambda pid: 10.0)
    # Test interval arithmetic at the snapshot boundary on every OS. macOS
    # collects one batched ps result instead of calling per-PID readers.
    monkeypatch.setattr(machine.RunCpu, "_snapshot", staticmethod(
        lambda: {42: (machine.process_identity(42), machine._cpu_seconds(42))}))
    window = machine.RunCpu()
    identity[0] = 200.0
    sample, facts = window.finish({"program_pid": 99})
    assert 42 not in sample["processes"]
    assert {item["pid"] for item in facts["exited"]} == {42, 99}
    assert all(item["cpu_seconds"] is None for item in facts["exited"])


def test_run_background_check_does_not_request_a_sleeping_cpu_sample(monkeypatch):
    calls = []
    def check(directory, **kwargs):
        calls.append(kwargs)
        return machine.Report(context="run")
    monkeypatch.setattr(machine, "check", check)
    background = object.__new__(machine.Background)
    background.ldr_dir = "."
    background.keep = 2
    background._work()
    assert calls[0].get("sample", True) is False
    assert calls[0].get("python_start", True) is False


def test_cpu_burning_child_keeps_cpu_after_reaping():
    import sys
    from ldr import processes
    child = processes.Popen(
        [sys.executable, "-c", "total=0\nfor n in range(500000): total += n*n\n"],
        measure_cpu=True)
    assert child.wait() == 0
    assert child.cpu_usage["cpu_seconds"] > 0
    assert child.cpu_usage["reason"] is None
    assert child.cpu_usage["pid"] == child.pid
    assert child.cpu_usage["elapsed_s"] > 0


def test_recorded_program_cpu_reaches_the_run_fact(tmp_path):
    import json
    import os
    import sys
    from pathlib import Path
    from ldr import processes
    repo = Path(__file__).resolve().parents[1]
    (tmp_path / "app.py").write_text("total=0\nfor n in range(500000): total += n*n\n")
    run = processes.run(
        [sys.executable, "-m", "ldr", "run", "app.py", "--timeout=0"],
        cwd=tmp_path, env=dict(os.environ, PYTHONPATH=str(repo)),
        capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    result = json.loads((tmp_path / ".ldr/last.json").read_text())
    program = result["status"]["machine"]["facts"]["cpu_window"]["program"]
    assert program["cpu_seconds"] > 0
    assert program["reason"] is None
    state = next(json.loads(path.read_text()) for path in
                 (tmp_path / ".ldr/runs").glob("*/state.json"))
    assert program == state["program_cpu"]
    assert program["pid"] == state["program_pid"]
    assert program["identity"] == state["program_identity"]


def test_macos_cpu_snapshot_is_one_query_with_birth_identity(monkeypatch):
    from types import SimpleNamespace
    calls = []
    monkeypatch.setattr(machine, "DARWIN", True)
    def run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(stdout="42 1 Wed Dec 09 10:00:00 2026 00:01.25 /usr/bin/python\n")
    monkeypatch.setattr(machine.processes, "run", run)
    monkeypatch.setattr(machine, "list_processes", lambda: [(42, 1, "python")])
    monkeypatch.setattr(machine, "process_identity", lambda pid: (_ for _ in ()).throw(AssertionError("per-process ps")))
    snapshot = machine.RunCpu._snapshot()
    assert len(calls) == 1
    assert snapshot[42][0][1] == "python"
    assert snapshot[42][1] == 1.25


def test_linux_snapshot_does_not_label_preexisting_zombies_as_run_exits(monkeypatch):
    import builtins
    import io
    monkeypatch.setattr(machine, "DARWIN", False)
    monkeypatch.setattr(machine, "WINDOWS", False)
    monkeypatch.setattr(machine, "list_processes", lambda: [(42, 1, "dead"), (43, 1, "alive")])
    monkeypatch.setattr(machine, "process_identity", lambda pid: None if pid == 42 else (100.0, "alive"))
    monkeypatch.setattr(machine, "_cpu_seconds", lambda pid: 1.0)
    original = builtins.open
    def opened(path, *args, **kwargs):
        if str(path) in ("/proc/42/stat", "/proc/43/stat"):
            return io.BytesIO(b"42 (dead) Z 1" if "42" in str(path) else b"43 (alive) S 1")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(builtins, "open", opened)
    snapshot = machine.RunCpu._snapshot()
    assert 42 not in snapshot
    assert snapshot[43] == ((100.0, "alive"), 1.0)
