"""Captured walks own their metadata; native attempts publish accounting on success."""
import hashlib
import threading
import pytest
from ldr import fingerprint as fp


@pytest.mark.parametrize('native', [False, True])
def test_walk_owns_metadata_and_commits_additive_facts_atomically(monkeypatch, native):
    class Complete:
        def capture(self, value, budget, partial_ok):
            walk = fp._Walk(budget, partial_ok)
            out = hashlib.blake2b(digest_size=16)
            walk.encode(value, out)
            return dict(status='complete', visited=walk.visited, partial=False,
                        immutable=walk.immutable, normalized=0, digest=out.hexdigest())
    monkeypatch.setattr(fp, '_native_reader', Complete() if native else None)
    actual = fp._stats_lock
    class Count:
        count = 0
        snapshots = []
        def __enter__(self):
            self.count += 1
            return actual.__enter__()
        def __exit__(self, *args):
            self.snapshots.append((fp.STATS.nodes, fp.STATS.walks))
            return actual.__exit__(*args)
        def _is_owned(self): return actual._is_owned()
    counted = Count()
    monkeypatch.setattr(fp, '_stats_lock', counted)
    before = fp.STATS.nodes, fp.STATS.walks
    result = fp._fingerprint_details([1, 2], fp.Budget(), True)
    assert result.visited == 3
    assert (fp.STATS.nodes, fp.STATS.walks) == (before[0] + 3, before[1] + 1)
    assert result.value_type is list and result.normalized == 0
    assert all(pair in (before, (before[0] + 3, before[1] + 1)) for pair in counted.snapshots)
    if native:
        assert counted.count == 1


def test_failed_attempt_is_never_published_to_another_thread(monkeypatch):
    ready, proceed = threading.Event(), threading.Event()
    class Broken:
        def capture(self, value, budget, partial_ok):
            fp.STATS.add(nodes=999, tmp_normalized=17)
            ready.set()
            proceed.wait()
            raise ValueError('injected failed attempt')
    monkeypatch.setattr(fp, '_native_reader', Broken())
    monkeypatch.setattr(fp, '_native_failure_counts', {})
    before = fp.STATS.nodes, fp.STATS.tmp_normalized
    results = []
    thread = threading.Thread(target=lambda: results.append(
        fp._fingerprint_details([1, 2], fp.Budget(), True)))
    thread.start()
    try:
        ready.wait()
        observed = fp.STATS.nodes, fp.STATS.tmp_normalized
    finally:
        proceed.set()
        thread.join()
    assert observed == before
    assert results[0].visited == 3
    assert (fp.STATS.nodes, fp.STATS.tmp_normalized) == (before[0] + 3, before[1])
    assert fp.native_failures()['total'] == 1


def test_raw_native_capture_keeps_its_original_neutral_counters():
    import tempfile
    from ldr.native_bridge import Reader
    from test_native_v2 import native
    reader = Reader(native())
    before = fp.STATS.tmp_normalized
    result = reader.capture(tempfile.gettempdir() + '/r1-cold-capture')
    assert result['normalized'] == 1
    assert fp.STATS.tmp_normalized == before


def test_python_interrupt_keeps_the_work_already_performed(monkeypatch):
    monkeypatch.setattr(fp, '_native_reader', None)
    def interrupt(walk, value, out):
        walk.visited = 3
        raise KeyboardInterrupt()
    monkeypatch.setattr(fp._Walk, 'encode', interrupt)
    before = fp.STATS.nodes, fp.STATS.walks
    with pytest.raises(KeyboardInterrupt):
        fp._fingerprint_details([1, 2], fp.Budget(), True)
    assert (fp.STATS.nodes, fp.STATS.walks) == (before[0] + 3, before[1] + 1)


def test_result_packaging_failure_keeps_completed_walk_accounting(monkeypatch):
    monkeypatch.setattr(fp, '_native_reader', None)
    def unavailable(*args, **kwargs):
        raise MemoryError('injected result allocation failure')
    monkeypatch.setattr(fp.WalkResult, '__new__', staticmethod(unavailable))
    before = fp.STATS.nodes, fp.STATS.walks
    with pytest.raises(MemoryError, match='injected result allocation failure'):
        fp._fingerprint_details([1, 2], fp.Budget(), True)
    assert (fp.STATS.nodes, fp.STATS.walks) == (before[0] + 3, before[1] + 1)


def test_native_system_exit_is_not_retried_or_treated_as_a_failure(monkeypatch):
    class Exit:
        def capture(self, *args):
            fp.STATS.add(nodes=5, walks=1, tmp_normalized=2)
            raise SystemExit(7)
    monkeypatch.setattr(fp, '_native_reader', Exit())
    before = fp.STATS.nodes, fp.STATS.walks, fp.STATS.tmp_normalized
    failures = fp.native_failures()['total']
    with pytest.raises(SystemExit) as caught:
        fp._fingerprint_details([], fp.Budget(), True)
    assert caught.value.code == 7
    assert (fp.STATS.nodes, fp.STATS.walks, fp.STATS.tmp_normalized) == (
        before[0] + 5, before[1] + 1, before[2] + 2)
    assert fp.native_failures()['total'] == failures


def test_python_reader_does_not_depend_on_native_accounting(monkeypatch):
    monkeypatch.setattr(fp, '_native_reader', None)
    value = [1, 2]
    expected = fp._fingerprint_details(value, fp.Budget(), True)
    class Unavailable:
        def __enter__(self): raise AssertionError('native accounting entered by Python reader')
        def __exit__(self, *args): raise AssertionError('native accounting exited by Python reader')
    monkeypatch.setattr(fp, '_Accounting', Unavailable)
    before = fp.STATS.nodes, fp.STATS.walks
    observed = fp._fingerprint_details(value, fp.Budget(), True)
    assert observed == expected
    assert observed.visited == 3 and observed.value_type is list
    assert (fp.STATS.nodes, fp.STATS.walks) == (before[0] + 3, before[1] + 1)
