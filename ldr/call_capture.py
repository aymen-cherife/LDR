"""Optional stateless native preparation; Python commits results after success."""
import importlib
import sys

from . import fingerprint as fp
from .native_bridge import python_build
from .node import capture_error

native = None
_module = None
_reason = 'capture has not been initialized'
_configured = False
_failure_counts = {}


def _eligibility_reason():
    if sys.implementation.name != 'cpython' or sys.version_info[:2] not in ((3, 12), (3, 13)):
        return 'native capture requires CPython 3.12 or 3.13'
    if python_build() != 'normal':
        return 'native capture does not support a free-threaded Python build'
    return None


def select_capture(oracle, module=None):
    reason = _eligibility_reason()
    if reason:
        return None, reason
    try:
        if module is None:
            module = importlib.import_module('ldr._native')
        if not hasattr(module, 'prepare_call'):
            return None, 'native capture module not built'
        if module.watcher_count() != 1:
            return None, 'native type watcher unavailable'
        cases = [
            ({}, {}, None, None),
            ({'x': 'a'*32, 'other': 'b'*32}, {'x': 'c'*32}, 'd'*32, None),
            ({'secret': 'redacted'}, {'secret': 'redacted'}, None, 'ValueError: details'),
            ({'partial': 'a'*32+'+', 'sketch': 'b'*32+'~'}, {}, 'redacted', None),
            ({'é\ud800': 'failed'}, {'é\ud800': None}, 'unknown', 'Err\udfff: details'),
            ({'x': ''}, {'missing': None}, '', ''),
        ]
        for args in cases:
            if module.prepare_call(*args, fp.STATUSES) != oracle(*args):
                raise ValueError('native capture self-check differs from Python')
        return module, None
    except BaseException as error:
        if isinstance(error, (KeyboardInterrupt, SystemExit, GeneratorExit)):
            raise
        return None, 'native capture load/self-check failed: ' + capture_error(error)


def configure(oracle):
    global native, _module, _reason, _configured
    _module, _reason = select_capture(oracle)
    native = _module.prepare_call if _module is not None else None
    _configured = True


def failures():
    entries = [dict(zip(('exception', 'message', 'function'), key), count=count)
               for key, count in _failure_counts.items()]
    return {'total': sum(entry['count'] for entry in entries), 'entries': entries}


def prepare(oracle, inputs, exits, output, error, frame=None):
    if native is not None:
        try:
            # The native function only constructs local output. It cannot change
            # STATS, caches, recorder state or transport before returning.
            return native(inputs, exits, output, error, fp.STATUSES)
        except BaseException as failure:
            kind = type(failure)
            if not isinstance(failure, Exception) and not (kind.__name__ == 'PanicException' and kind.__module__ == 'pyo3_runtime'):
                raise
            text = capture_error(failure)
            prefix = kind.__name__ + ': '
            message = text[len(prefix):] if text.startswith(prefix) else text
            key = (kind.__module__ + '.' + kind.__qualname__, message,
                   frame.f_code.co_qualname if frame is not None else 'unknown')
            _failure_counts[key] = _failure_counts.get(key, 0) + 1
    return oracle(inputs, exits, output, error)


def capture_metadata():
    if not _configured:
        from . import call_stream  # initializes against the same Python oracle
    from . import __version__
    return {
        'capture_reader': {'name': 'native' if native is not None else 'python',
                           **({'reason': _reason} if native is None else {})},
        'capture_versions': {'ldr': __version__, 'native': getattr(_module, '__version__', None)},
        'python_build': python_build(),
    }
