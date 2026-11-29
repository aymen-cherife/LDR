"""The Windows CPU sample must not depend on macOS imports."""
import ctypes
from ctypes import wintypes
from types import SimpleNamespace

from ldr import machine


def test_windows_system_cpu_times_with_windows_platform(monkeypatch):
    monkeypatch.setattr(machine, 'WINDOWS', True)
    monkeypatch.setattr(machine, 'ctypes', ctypes, raising=False)
    monkeypatch.setattr(machine, 'wintypes', wintypes, raising=False)
    monkeypatch.setattr(machine, '_k32', SimpleNamespace(GetSystemTimes=lambda *args: True), raising=False)
    monkeypatch.setattr(machine, '_seconds', lambda ft: 0.0, raising=False)
    assert machine._system_times() == (0.0, 0.0)
