"""A fork child disables inherited recording before touching locks."""
import os
import pytest

from ldr import processes
from ldr.tracer import Recorder


def test_child_disables_inherited_recorder_and_parent_keeps_it():
    if not hasattr(os, "fork"):
        test_inherited_transport_rejects_before_any_lock()
        return
    recorder = Recorder([])
    read_fd, write_fd = os.pipe()
    recorder.start()
    try:
        pid = os.fork()
        if pid == 0:
            os.close(read_fd)
            os.write(write_fd, b"1" if recorder._active else b"0")
            os._exit(0)
        os.close(write_fd)
        result = os.read(read_fd, 1)
        _, status = os.waitpid(pid, 0)
        assert os.waitstatus_to_exitcode(status) == 0
        assert result == b"0"
        assert recorder._active
        assert recorder.child_processes()["forked_children"] == 1
    finally:
        os.close(read_fd)
        recorder.stop()


def test_inherited_transport_rejects_before_any_lock():
    from ldr.sink import _Client
    class ForbiddenLock:
        def __enter__(self):
            raise AssertionError("inherited lock touched")
        def __exit__(self, *args):
            pass
    client = object.__new__(_Client)
    client.owner_pid = os.getpid() + 1
    client.lock = client._requests = ForbiddenLock()
    for operation in (client.send, client.request):
        with pytest.raises(OSError, match="forked child"):
            operation(lambda: None)


def test_queued_fork_child_finishes_without_writing_parent_records(tmp_path):
    if not hasattr(os, "fork"):
        test_inherited_transport_rejects_before_any_lock()
        return
    import sqlite3
    from test_child_process import launch
    (tmp_path / "app.py").write_text(
        "import os\ndef target(n): return n\n"
        "for n in range(999): target(n)\n"
        "pid=os.fork()\n"
        "if pid == 0:\n"
        " for n in range(1500): target(n)\n"
        "else:\n"
        " os.waitpid(pid,0)\n"
        " target(9999)\n")
    launch(tmp_path, "run", "app.py", "--timeout=0")
    with sqlite3.connect(tmp_path / ".ldr/traces.sqlite3") as connection:
        assert connection.execute(
            "SELECT count(*) FROM call_records WHERE function='app.py:target'").fetchone()[0] == 1000


def test_launch_attempts_include_failures_and_deduplicate_nested_events():
    import sys
    from ldr import processes
    recorder = Recorder([])
    recorder.start()
    try:
        processes.run([sys.executable, "-c", "pass"], check=True)
        with pytest.raises(OSError):
            processes.run(["c1-program-that-does-not-exist"])
    finally:
        recorder.stop()
    assert recorder.child_processes()["other_launch_attempts"] == 2
    assert recorder.child_processes()["forked_children"] == 0


def test_direct_spawn_attempts_are_not_suppressed_by_an_old_popen():
    if not hasattr(os, "posix_spawn"):
        test_launch_attempts_include_failures_and_deduplicate_nested_events()
        return
    import sys
    from ldr import processes
    recorder = Recorder([])
    recorder.start()
    try:
        processes.run([sys.executable, "-c", "pass"], check=True)
        for _ in range(2):
            pid = os.posix_spawn(sys.executable, [sys.executable, "-c", "pass"], dict(os.environ))
            os.waitpid(pid, 0)
    finally:
        recorder.stop()
    assert recorder.child_processes()["other_launch_attempts"] == 3


def test_fork_then_exec_is_one_forked_child():
    if not hasattr(os, "fork"):
        test_inherited_transport_rejects_before_any_lock()
        return
    import sys
    recorder = Recorder([])
    recorder.start()
    try:
        pid = os.fork()
        if pid == 0:
            processes.execv(sys.executable, [sys.executable, "-c", "pass"])
        _, status = os.waitpid(pid, 0)
        assert os.waitstatus_to_exitcode(status) == 0
    finally:
        recorder.stop()
    counts = recorder.child_processes()
    assert counts["forked_children"] == 1
    assert counts["other_launch_attempts"] == 0


def test_spawn_child_is_disclosed_with_the_platform_blind_spot(tmp_path):
    import json
    import sys
    from test_child_process import launch
    (tmp_path / "app.py").write_text(
        "import multiprocessing\n"
        "def child(): pass\n"
        "if __name__ == '__main__':\n"
        " p=multiprocessing.get_context('spawn').Process(target=child)\n"
        " p.start()\n p.join()\n assert p.exitcode == 0\n")
    out, _ = launch(tmp_path, "run", "app.py", "--timeout=0")
    counts = json.loads((tmp_path / ".ldr/last.json").read_text())["status"]["child_processes"]
    assert counts["forked_children"] == 0
    assert counts["other_launch_attempts"] == (1 if os.name == "nt" else 2 if sys.version_info >= (3, 14) else 0)
    assert "3.12/3.13" in counts["note"] and "may be missing" in out
