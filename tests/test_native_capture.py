"""Native call preparation matches Python without committing partial results."""
import pytest
from hypothesis import given, strategies as st

from test_native_v2 import native as native_module
from ldr.call_stream import call_signature
from ldr.fingerprint import STATUSES, is_digest


def oracle(inputs, exits, output, error):
    tokens = [*inputs.values(), *exits.values()]
    if error is None:
        tokens.append(output)
    comparable = all(is_digest(token) and not token.endswith(('+', '~')) for token in tokens)
    redacted = sum(token == 'redacted' for token in inputs.values()) + (output == 'redacted')
    parts = [('in', name, token) for name, token in inputs.items()]
    parts.extend(('out', name, token) for name, token in exits.items() if inputs.get(name) != token)
    if error is None:
        parts.append(('ret', '', output))
    error_type = error.split(':', 1)[0] if error else None
    return comparable, redacted, parts, error_type, call_signature(parts, error_type)


TOKENS = st.sampled_from([None, '', 'a'*32, 'b'*32, 'c'*32+'+', 'd'*32+'~', *STATUSES])


@given(st.dictionaries(st.text(alphabet='abcé漢', max_size=5), TOKENS, max_size=8),
       st.dictionaries(st.text(alphabet='abcé漢', max_size=5), TOKENS, max_size=8),
       TOKENS, st.sampled_from([None, '', 'ValueError: failure', 'Erroré: details']))
def test_native_preparation_matches_python(inputs, exits, output, error):
    module = native_module()
    assert module.prepare_call(inputs, exits, output, error, STATUSES) == oracle(inputs, exits, output, error)


def test_native_preparation_reads_current_statuses():
    module = native_module()
    args = ({'x': 'custom'}, {}, None, 'Error: details')
    prepared = module.prepare_call(*args, (*STATUSES, 'custom'))
    assert prepared[0] is False
    assert prepared[2:] == oracle(*args)[2:]


def test_native_preparation_preserves_surrogates():
    module = native_module()
    args = ({'name\ud800': 'a' * 32}, {'name\ud800': 'b' * 32}, 'c' * 32, 'Err\udfff: details')
    assert module.prepare_call(*args, STATUSES) == oracle(*args)


@pytest.mark.parametrize('mode', ('exception', 'panic'))
def test_capture_failure_falls_back_without_partial_updates(monkeypatch, mode):
    from ldr import call_capture
    from ldr import fingerprint as fp
    class PanicException(BaseException): pass
    PanicException.__module__ = 'pyo3_runtime'
    calls = []
    def failure(*args):
        partial = [False, 99, [('in', 'wrong', 'partial')], None, b'wrong']
        raise PanicException('capture panic') if mode == 'panic' else ValueError('capture exception')
    monkeypatch.setattr(call_capture, 'native', failure)
    monkeypatch.setattr(call_capture, '_failure_counts', {})
    def reference(*args):
        calls.append(args)
        return oracle(*args)
    args = ({'x': 'a' * 32}, {'x': 'b' * 32}, 'c' * 32, None)
    before = fp.STATS.nodes, fp.STATS.tmp_normalized
    assert call_capture.prepare(reference, *args) == oracle(*args)
    assert calls == [args]
    assert (fp.STATS.nodes, fp.STATS.tmp_normalized) == before
    assert call_capture.failures()['total'] == 1


def test_capture_self_check_rejects_a_mismatch(monkeypatch):
    from types import SimpleNamespace
    from ldr import call_capture
    monkeypatch.setattr(call_capture, '_eligibility_reason', lambda: None)
    module = SimpleNamespace(watcher_count=lambda: 1, prepare_call=lambda *args: (False, 0, [], None, b'wrong'))
    selected, reason = call_capture.select_capture(oracle, module)
    assert selected is None
    assert 'self-check' in reason


def test_capture_selection_rejects_unsupported_builds(monkeypatch):
    from ldr import call_capture
    monkeypatch.setattr(call_capture.sys, 'version_info', (3, 14))
    assert '3.12 or 3.13' in call_capture._eligibility_reason()
    monkeypatch.setattr(call_capture.sys, 'version_info', (3, 12))
    monkeypatch.setattr(call_capture, 'python_build', lambda: 'free-threaded')
    assert 'free-threaded' in call_capture._eligibility_reason()


def test_native_capture_failure_is_disclosed_and_call_is_kept_once(tmp_path):
    import json, os, sys, sqlite3
    from pathlib import Path
    from ldr import processes
    native_module()
    hook = tmp_path / 'hook'
    hook.mkdir()
    (hook / 'sitecustomize.py').write_text('''
import os
if os.environ.get('LDR_RUN_CHILD') == '1':
    from ldr import call_stream, call_capture
    original = call_capture.native
    injected = False
    def prepare(*args):
        global injected
        if not injected and 'inject_me' in args[0]:
            injected = True
            raise ValueError('injected capture failure')
        return original(*args)
    call_capture.native = prepare
''')
    (tmp_path / 'app.py').write_text('def target(inject_me):\n return inject_me + 1\nassert target(40) == 41\n')
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ, PYTHONPATH=os.pathsep.join((str(hook), str(root))), PYTHONHASHSEED='0')
    result = processes.run([sys.executable, '-m', 'ldr', 'run', 'app.py', '--timeout=0'],
                           cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    observed = json.loads((tmp_path / '.ldr' / 'last.json').read_text())
    assert observed['capture_reader']['name'] == 'native'
    assert observed['capture_versions']['native']
    failures = observed['status']['native_capture_failures']
    assert failures['total'] == 1
    assert failures['entries'] == [{'exception': 'builtins.ValueError', 'message': 'injected capture failure',
                                    'function': 'target', 'count': 1}]
    assert observed['status']['callback_failures']['total'] == 0
    assert 'Python capture was used' in result.stdout
    with sqlite3.connect(tmp_path / '.ldr' / 'traces.sqlite3') as db:
        assert db.execute('SELECT COUNT(*) FROM call_records').fetchone() == (1,)


def test_native_capture_avoids_python_call_signature(monkeypatch):
    from ldr import call_capture, call_stream
    module = native_module()
    monkeypatch.setattr(call_capture, 'native', module.prepare_call)
    args = ({'x': 'a' * 32}, {}, 'b' * 32, None)
    expected = oracle(*args)
    def forbidden(*args):
        raise AssertionError('native preparation ran Python signature assembly')
    monkeypatch.setattr(call_stream, 'call_signature', forbidden)
    assert call_capture.prepare(call_stream._prepare_call_python, *args) == expected
