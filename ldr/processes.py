"""Every process LDR, its harness and its tests start goes through here.

On Windows a process started from a program without a console opens a console window of its own
(a black box that flashes, or stays). CREATE_NO_WINDOW prevents that. Elsewhere nothing changes.
tests/test_processes.py fails if anything in ldr/, evaluation/ or tests/ starts a process any
other way.
"""

from __future__ import annotations

import os
import subprocess
import sys

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _options(kwargs: dict, skip: tuple = ()) -> dict:
    if CREATE_NO_WINDOW:
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | CREATE_NO_WINDOW
        # A process made with CREATE_NO_WINDOW gets a console of its own, and a stream that is not
        # given explicitly would go to that hidden console and be lost: pass this process's own.
        for name, stream in (("stdin", sys.__stdin__), ("stdout", sys.__stdout__), ("stderr", sys.__stderr__)):
            if name not in kwargs and name not in skip and not kwargs.get("capture_output") and not (name == "stdin" and "input" in kwargs):
                try:
                    stream.fileno()
                except (AttributeError, OSError, ValueError):
                    continue  # no such stream (a program without a console)
                kwargs[name] = stream
    return kwargs


class _CpuPopen(subprocess.Popen):
    """Keep OS CPU accounting at the same operation that reaps the child."""
    def __init__(self, *args, **kwargs):
        import time
        self._cpu_started = time.monotonic()
        self.cpu_usage = {"cpu_seconds": None, "reason": "process has not been reaped"}
        super().__init__(*args, **kwargs)

    def _record_cpu(self, seconds, reason=None):
        import time
        self.cpu_usage = {"pid": self.pid, "cpu_seconds": seconds, "reason": reason,
                          "elapsed_s": time.monotonic() - self._cpu_started,
                          "window": "process creation request to reap",
                          "source": "GetProcessTimes" if os.name == "nt" else "wait4"}

    if os.name != "nt":
        def _wait4(self, pid, flags):
            if not hasattr(os, "wait4"):
                result = os.waitpid(pid, flags)
                if result[0]:
                    self._record_cpu(None, "os.wait4 is unavailable")
                return result
            found, status, usage = os.wait4(pid, flags)
            if found:
                self._record_cpu(usage.ru_utime + usage.ru_stime)
            return found, status

        def _try_wait(self, wait_flags):
            try:
                return self._wait4(self.pid, wait_flags)
            except ChildProcessError:
                self._record_cpu(None, "child was reaped elsewhere or SIGCHLD is ignored")
                return self.pid, 0

        def _internal_poll(self, _deadstate=None):
            import errno
            if self.returncode is None and self._waitpid_lock.acquire(False):
                try:
                    if self.returncode is None:
                        pid, status = self._wait4(self.pid, os.WNOHANG)
                        if pid == self.pid:
                            self._handle_exitstatus(status)
                except OSError as error:
                    if _deadstate is not None:
                        self.returncode = _deadstate
                    elif error.errno == errno.ECHILD:
                        self.returncode = 0
                    if self.returncode is not None:
                        self._record_cpu(None, str(error))
                finally:
                    self._waitpid_lock.release()
            return self.returncode

    def wait(self, timeout=None):
        code = super().wait(timeout=timeout)
        if os.name == "nt" and self.cpu_usage["cpu_seconds"] is None:
            import ctypes
            from ctypes import wintypes
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
            created, exited, system, user = (wintypes.FILETIME() for _ in range(4))
            if kernel.GetProcessTimes(wintypes.HANDLE(int(self._handle)),
                                      *map(ctypes.byref, (created, exited, system, user))):
                ticks = sum((part.dwHighDateTime << 32) | part.dwLowDateTime
                            for part in (system, user))
                self._record_cpu(ticks / 10_000_000)
            else:
                self._record_cpu(None, str(ctypes.WinError(ctypes.get_last_error())))
        return code


def Popen(command, **kwargs) -> subprocess.Popen:  # noqa: N802 (the name of what it replaces)
    kind = _CpuPopen if kwargs.pop("measure_cpu", False) else subprocess.Popen
    return kind(command, **_options(kwargs))


def run(command, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(command, **_options(kwargs))


def call(command, **kwargs) -> int:
    return subprocess.call(command, **_options(kwargs))


def check_call(command, **kwargs) -> int:
    return subprocess.check_call(command, **_options(kwargs))


def check_output(command, **kwargs):
    return subprocess.check_output(command, **_options(kwargs, skip=("stdout",)))


def execv(path, args):
    """Replace a POSIX fork child through the common process boundary."""
    return os.execv(path, args)
