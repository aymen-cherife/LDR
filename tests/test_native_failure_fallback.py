import pytest
from ldr import fingerprint as fp


class Failing:
    def __init__(self, mode): self.mode = mode
    def capture(self, value, budget, partial_ok):
        fp.STATS.tmp_normalized += 17
        if self.mode == 'exception': raise ValueError('native exploded')
        if self.mode == 'panic': raise PanicException('native panicked')
        return {'status':self.mode, 'visited':99, 'partial':False, 'immutable':False,
                'normalized':17, 'digest':'a'*32}

class PanicException(BaseException): pass
PanicException.__module__ = "pyo3_runtime"

@pytest.mark.parametrize('mode',['exception','panic','failed'])
def test_native_failure_uses_python_counters_and_reports(monkeypatch,mode):
    monkeypatch.setattr(fp,'_native_reader',None)
    before=fp.STATS.tmp_normalized
    expected=fp._fingerprint_details(['/tmp/native-test'],fp.Budget(),True)
    wanted=fp.STATS.tmp_normalized-before
    monkeypatch.setattr(fp,'_native_reader',Failing(mode))
    before=fp.STATS.tmp_normalized
    observed=fp._fingerprint_details(['/tmp/native-test'],fp.Budget(),True)
    assert observed==expected
    assert fp.STATS.tmp_normalized-before==wanted
    assert fp.native_failures()['total'] >= 1


def test_failed_python_remains_failed(monkeypatch):
    monkeypatch.setattr(fp,'_native_reader',Failing('failed'))
    monkeypatch.setattr(fp._Walk,'encode',lambda *args: (_ for _ in ()).throw(ValueError('python failed')))
    assert fp._fingerprint_details([],fp.Budget(),True)[0]=='failed'


def test_redacted_not_retried(monkeypatch):
    monkeypatch.setattr(fp,'_native_reader',Failing('redacted'))
    monkeypatch.setattr(fp._Walk,'encode',lambda *args: (_ for _ in ()).throw(AssertionError('retried')))
    assert fp._fingerprint_details([],fp.Budget(),True)[0]=='redacted'


def test_partial_and_control_flow_do_not_fallback(monkeypatch):
    class Partial:
        def capture(self, value, budget, partial_ok):
            return {'status':'complete', 'visited':1, 'partial':True, 'immutable':False,
                    'normalized':0, 'digest':'a'*32}
    monkeypatch.setattr(fp, '_native_reader', Partial())
    monkeypatch.setattr(fp._Walk, 'encode', lambda *a: (_ for _ in ()).throw(AssertionError('fallback')))
    assert fp._fingerprint_details([], fp.Budget(), True)[0] == 'a'*32+'+'
    class Interrupt:
        def capture(self, *a): raise KeyboardInterrupt()
    monkeypatch.setattr(fp, '_native_reader', Interrupt())
    with pytest.raises(KeyboardInterrupt): fp._fingerprint_details([], fp.Budget(), True)


def test_injected_failure_is_visible_in_result_and_output(tmp_path):
    import json, os, sys
    from pathlib import Path
    from ldr import processes
    if fp._native_reader is None: pytest.skip('native module not built')
    root=Path(__file__).resolve().parents[1]
    hook=tmp_path/'hook';hook.mkdir()
    (hook/'sitecustomize.py').write_text('''import os
if os.environ.get("LDR_RUN_CHILD") == "1":
 from ldr import fingerprint
 from ldr.native_bridge import Reader
 old=Reader.capture
 def capture(self,value,*args,**kwargs):
  if value == "LDR_INJECTED_FAILURE" and type(value) is str: raise ValueError("injected failure")
  return old(self,value,*args,**kwargs)
 Reader.capture=capture
''')
    (tmp_path/'app.py').write_text('def sample(value):\n return value\nsample("LDR_INJECTED_FAILURE")\n')
    env=dict(os.environ,PYTHONPATH=os.pathsep.join((str(hook),str(root))),PYTHONHASHSEED='0')
    p=processes.run([sys.executable,'-m','ldr','run','app.py','--timeout=0'],cwd=tmp_path,env=env,capture_output=True,text=True)
    assert p.returncode==0, p.stderr
    result=json.loads((tmp_path/'.ldr/last.json').read_text())
    failures=result['status']['native_failures']
    assert failures['total'] >= 1
    assert any(e['exception']=='builtins.ValueError' and e['message']=='injected failure' and e['function']=='sample' for e in failures['entries'])
    assert 'Python was used' in p.stdout



def test_failed_attempt_restores_cache_and_policy(monkeypatch):
    original_policy = fp._cache_policy
    monkeypatch.setattr(fp, '_value_cache', {'keep': ('unchanged', True)})
    monkeypatch.setattr(fp, '_identity_cache', {})
    class Mutating:
        def capture(self, value, budget, partial_ok):
            fp._value_cache.clear()
            fp._value_cache['bad'] = ('failed', False)
            fp._cache_policy = 'corrupted'
            fp.SKETCH_TYPES['bad'] = 'bad'
            raise ValueError('failed after mutation')
    monkeypatch.setattr(fp, '_native_reader', Mutating())
    assert fp._fingerprint_details(3,fp.Budget(),True)[0] not in fp.STATUSES
    assert fp._value_cache == {'keep': ('unchanged', True)}
    assert fp._cache_policy is original_policy
    assert 'bad' not in fp.SKETCH_TYPES


def test_no_failure_has_zero_count(monkeypatch):
    monkeypatch.setattr(fp, '_native_failure_counts', {})
    assert fp.native_failures() == {'total': 0, 'entries': []}


def test_failure_context_recognizes_windows_tracer_path(monkeypatch):
    import sys
    monkeypatch.setattr(fp, '_native_failure_counts', {})
    namespace = {'fp': fp}
    exec(compile('def capture(frame, name):\n fp._record_native_failure(ValueError("injected"), 1)\n',
                 r'C:\checkout\ldr\tracer.py', 'exec'), namespace)
    namespace['capture'](sys._getframe(), 'value')
    entry = fp.native_failures()['entries'][0]
    assert entry['function'] == test_failure_context_recognizes_windows_tracer_path.__qualname__
    assert entry['role'] == 'argument'


def test_success_path_does_not_copy_caches(monkeypatch):
    class NoCopy(dict):
        def copy(self): raise AssertionError('success copied a cache')
    class Success:
        def capture(self, value, budget, partial_ok):
            return {'status':'complete', 'visited':1, 'partial':False, 'immutable':True,
                    'normalized':0, 'digest':'a'*32}
    monkeypatch.setattr(fp, '_value_cache', NoCopy({'existing':(1,True)}))
    monkeypatch.setattr(fp, '_identity_cache', NoCopy())
    monkeypatch.setattr(fp, '_native_reader', Success())
    assert fp._fingerprint_details(1,fp.Budget(),True)[0] == 'a'*32


def test_undo_restores_cache_order_and_nested_success(monkeypatch):
    cache = fp._JournalDict({'first': 1, 'second': 2, 'third': 3})
    monkeypatch.setattr(fp, '_value_cache', cache)
    monkeypatch.setattr(fp, '_identity_cache', fp._JournalDict())
    class Nested:
        def __init__(self): self.depth = 0
        def capture(self, value, budget, partial_ok):
            if not self.depth:
                self.depth += 1
                cache.pop('second')
                assert fp._fingerprint_details('inner', budget, partial_ok)[0] == 'b'*32
                raise ValueError('outer failure')
            cache['new'] = 4
            return {'status':'complete','visited':1,'partial':False,'immutable':True,'normalized':0,'digest':'b'*32}
    monkeypatch.setattr(fp, '_native_reader', Nested())
    fp._fingerprint_details('outer',fp.Budget(),True)
    assert list(cache.items()) == [('first',1),('second',2),('third',3)]


def test_failed_walk_rollback_preserves_another_threads_committed_counter(monkeypatch):
    import concurrent.futures
    import threading
    import tempfile
    native = fp._native_reader
    ready, completed = threading.Event(), threading.Event()
    sentinel = object()
    class InterleavedFailure:
        def capture(self, value, budget, partial_ok):
            if value is sentinel:
                fp.STATS.tmp_normalized += 17
                ready.set()
                completed.wait()
                raise ValueError("failed after concurrent walk")
            if native is not None:
                return native.capture(value, budget, partial_ok)
            import hashlib
            out = hashlib.blake2b(digest_size=fp.DIGEST_BYTES)
            walk = fp._Walk(budget, partial_ok)
            before = fp.STATS.tmp_normalized
            walk.encode(value, out)
            normalized = fp.STATS.tmp_normalized - before
            fp.STATS.tmp_normalized -= normalized
            return dict(status="complete", visited=walk.visited,
                        partial=walk.partial, immutable=walk.immutable,
                        normalized=normalized, digest=out.hexdigest())
    monkeypatch.setattr(fp, "_native_reader", InterleavedFailure())
    before = fp.STATS.tmp_normalized
    def failing():
        return fp._fingerprint_details(sentinel, fp.Budget(), True)
    def successful():
        ready.wait()
        try:
            return fp._fingerprint_details(
                [tempfile.gettempdir() + "/c1-counter"], fp.Budget(), True)
        finally:
            completed.set()
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        failed = pool.submit(failing)
        success = pool.submit(successful)
        success.result()
        failed.result()
    assert fp.STATS.tmp_normalized - before == 1


@pytest.mark.parametrize("broken_string", (False, True))
def test_reader_failure_message_is_safe_and_redacted(monkeypatch, broken_string):
    secret = "ghp_" + "a" * 36
    class BrokenMessage(ValueError):
        def __str__(self):
            if broken_string:
                raise RuntimeError("cannot stringify")
            return secret
    monkeypatch.setattr(fp, "_native_failure_counts", {})
    fp._record_native_failure(BrokenMessage(), [])
    message = fp.native_failures()["entries"][0]["message"]
    assert secret not in message
    assert message
