"""Native audit dispatch keeps irrelevant events outside Python."""
import sys
import pytest


from test_native_v2 import native


@pytest.mark.parametrize('event', ['builtins.id', 'sys._getframe', 'open', 'non-ascii-\u00e9', '\ud800'])
def test_irrelevant_events_never_enter_python_observer(event):
    seen = []
    observer = native()._child_audit_filter(lambda *args: seen.append(args))
    assert observer(event, ()) is None
    assert seen == []


@pytest.mark.parametrize('event', ['ldr.child_launch_probe', 'subprocess.Popen', 'os.posix_spawn', '_winapi.CreateProcess', '_posixsubprocess.fork_exec'])
def test_launch_events_preserve_arguments_and_python_caller(event):
    seen = []
    def observe(got_event, args):
        seen.append((got_event, args, sys._getframe(1).f_code))
    observer = native()._child_audit_filter(observe)
    args = (object(),)
    observer(event, args)
    assert seen == [(event, args, test_launch_events_preserve_arguments_and_python_caller.__code__)]
    assert seen[0][1] is args


def test_launch_observer_exception_is_not_hidden():
    def observe(event, args):
        raise PermissionError('denied')
    observer = native()._child_audit_filter(observe)
    with pytest.raises(PermissionError, match='denied'):
        observer('subprocess.Popen', ())


def test_registration_probe_and_blocked_registration_are_preserved(monkeypatch):
    from ldr import tracer
    from types import SimpleNamespace
    module = native()
    monkeypatch.setattr(tracer._fingerprint_module, '_native_reader', SimpleNamespace(module=module))
    for blocked in (False, True):
        monkeypatch.setattr(tracer, '_launch_audit_installed', False)
        monkeypatch.setattr(tracer, '_launch_audit_ready', False)
        monkeypatch.setattr(tracer, '_launch_audit_error', None)
        hooks = []
        monkeypatch.setattr(sys, 'addaudithook', lambda hook: None if blocked else hooks.append(hook))
        def dispatch(event, *args):
            for hook in hooks:
                hook(event, args)
        monkeypatch.setattr(sys, 'audit', dispatch)
        tracer._install_child_audit()
        assert tracer._launch_audit_ready is (not blocked)
        if blocked:
            assert tracer._launch_audit_error == 'an existing audit hook prevented registration'
        else:
            assert len(hooks) == 1
            assert hooks[0].__module__ == 'ldr._native'
            assert type(hooks[0]) is type(len)
            assert tracer._launch_audit_error is None


def test_bad_direct_calls_raise_instead_of_reading_invalid_arguments():
    observer = native()._child_audit_filter(lambda *args: None)
    for args in [(), ('open',), (1, ()), ('open', [])]:
        with pytest.raises(TypeError):
            observer(*args)
    with pytest.raises(TypeError, match='callable'):
        native()._child_audit_filter(1)


def test_missing_extension_uses_the_existing_native_test_contract(monkeypatch):
    import importlib
    from pathlib import Path
    from types import SimpleNamespace
    original_import = importlib.import_module
    original_exists = Path.exists
    monkeypatch.setattr(importlib, 'import_module', lambda name, *args, **kwargs:
                        SimpleNamespace() if name == 'ldr._native'
                        else original_import(name, *args, **kwargs))
    monkeypatch.setattr(Path, 'exists', lambda path:
                        False if path.name == 'lib_native.so' else original_exists(path))
    with pytest.raises(pytest.skip.Exception, match='native module not built'):
        native()


def test_missing_audit_filter_disables_stale_native_extension(monkeypatch):
    from ldr import native_bridge as bridge
    module = native()
    monkeypatch.delattr(module, '_child_audit_filter')
    reader, reason = bridge.select_reader(module)
    assert reader is None
    assert 'native load/self-check failed' in reason
    assert '_child_audit_filter' in reason
