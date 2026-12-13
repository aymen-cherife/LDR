"""Failure disclosure reads class identity without metaclass callbacks."""
from ldr import fingerprint as fp


def test_native_failure_disclosure_never_calls_a_program_metaclass(monkeypatch):
    calls = []
    class Meta(type):
        def __getattribute__(self, name):
            calls.append(name)
            return type.__getattribute__(self, name)
    class Value(metaclass=Meta):
        def __init__(self): self.x = 1
    class Error(ValueError, metaclass=Meta): pass
    class Broken:
        def capture(self, *args): raise Error('injected native failure')
    monkeypatch.setattr(fp, '_native_reader', None)
    value = Value()
    expected = fp._fingerprint_details(value, fp.Budget(), True)
    calls.clear()
    monkeypatch.setattr(fp, '_native_reader', Broken())
    observed = fp._fingerprint_details(value, fp.Budget(), True)
    assert observed == expected
    assert calls == []
