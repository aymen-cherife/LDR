"""Recording callback failures leave the program's values and control flow intact."""
import json
import os
import sys
from pathlib import Path

import pytest

from ldr import processes

REPO = Path(__file__).resolve().parents[1]
EVENTS = ('start', 'return', 'yield', 'resume', 'throw', 'unwind', 'line')
PROGRAM = '''
import json

def target(mode):
    if mode == 'normal':
        return 17
    if mode == 'error':
        raise ValueError('expected')
    try:
        yield 3
        yield 5
    except LookupError:
        yield 7
    return 11

outcome = []
try:
    next(target('normal'))
except StopIteration as stop:
    outcome.append(stop.value)
try:
    next(target('error'))
except ValueError as error:
    outcome.append(type(error).__name__)
generator = target('generator')
outcome.append(next(generator))
outcome.append(generator.send(None))
outcome.append(generator.throw(LookupError()))
try:
    next(generator)
except StopIteration as stop:
    outcome.append(stop.value)
with open('outcome.json', 'w') as file:
    json.dump(outcome, file)
'''


@pytest.mark.parametrize('event', EVENTS)
@pytest.mark.parametrize('mode', ('exception', 'panic'))
def test_callback_failure_preserves_program_and_discloses_loss(tmp_path, event, mode):
    (tmp_path / 'app.py').write_text(PROGRAM)
    (tmp_path / 'pyproject.toml').write_text('[tool.ldr.storage]\ncapture_lines = true\n')
    plain = processes.run([sys.executable, 'app.py'], cwd=tmp_path, capture_output=True, text=True)
    assert plain.returncode == 0, plain.stderr
    expected = json.loads((tmp_path / 'outcome.json').read_text())
    assert expected == [17, 'ValueError', 3, 5, 7, 11]
    (tmp_path / 'outcome.json').unlink()
    hook = tmp_path / 'hook'
    hook.mkdir()
    (hook / 'sitecustomize.py').write_text(f'''
import os, sys
if os.environ.get('LDR_RUN_CHILD') == '1':
    from ldr.tracer import Recorder
    class PanicException(BaseException): pass
    PanicException.__module__ = 'pyo3_runtime'
    original = Recorder._in_scope
    injected = False
    def in_scope(self, filename):
        global injected
        caller = sys._getframe(1)
        code = caller.f_locals.get('code')
        if (not injected and caller.f_code.co_name == {'_on_' + event!r}
                and code is not None and code.co_name == 'target'):
            injected = True
            error = PanicException if {mode!r} == 'panic' else RuntimeError
            raise error('injected {event} capture failure')
        return original(self, filename)
    Recorder._in_scope = in_scope
''')
    env = dict(os.environ, PYTHONPATH=os.pathsep.join((str(hook), str(REPO))), PYTHONHASHSEED='0')
    recorded = processes.run([sys.executable, '-m', 'ldr', 'run', 'app.py', '--timeout=0'],
                             cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
    assert recorded.returncode == plain.returncode, recorded.stdout + recorded.stderr
    assert json.loads((tmp_path / 'outcome.json').read_text()) == expected
    result = json.loads((tmp_path / '.ldr' / 'last.json').read_text())
    failures = result['status']['callback_failures']
    assert failures['total'] == 1
    entry, = failures['entries']
    assert entry['function'] == 'target'
    assert entry['event'] == ('LINE' if event == 'line' else 'PY_' + event.upper())
    assert entry['count'] == 1
    assert entry['message'] == f'injected {event} capture failure'
    assert entry['loss'] == 'remaining capture for this call'
    assert 'status.callback_failures' in recorded.stdout


@pytest.mark.parametrize('control', (KeyboardInterrupt, SystemExit))
def test_callback_guard_preserves_program_control_flow(monkeypatch, control):
    from ldr.tracer import Recorder
    recorder = Recorder([])
    def fail(*args):
        raise control()
    monkeypatch.setattr(recorder, '_in_scope', fail)
    def target(): pass
    with pytest.raises(control):
        recorder._on_return(target.__code__, 0, None)
    assert recorder.callback_failures() == {'total': 0, 'entries': []}


def test_no_callback_failure_has_zero_count():
    from ldr.tracer import Recorder
    assert Recorder([]).callback_failures() == {'total': 0, 'entries': []}
