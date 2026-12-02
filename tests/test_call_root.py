"""Entry roots avoid address parsing without changing legacy comparisons."""
from ldr import previous


def test_previous_accepts_the_entry_root_without_parsing_the_address(monkeypatch):
    reference = previous.Previous('before', {}, roots={'tests/test_a.py::test_a'})
    def unexpected(address):
        raise AssertionError('explicit entry root was parsed again')
    monkeypatch.setattr(previous, 'root_of', unexpected)
    assert reference.covers('tests/test_a.py::test_a/program.py:child#1',
                            'tests/test_a.py::test_a')
    assert not reference.covers('tests/test_b.py::test_b/program.py:child#1',
                                'tests/test_b.py::test_b')


def test_comparison_uses_transported_entry_root_without_parsing(monkeypatch):
    comparison = previous.Comparison(previous.Previous('before', {}), {}, {'test_a'})
    def unexpected(address):
        raise AssertionError('transported entry root was parsed again')
    monkeypatch.setattr(previous, 'root_of', unexpected)
    comparison.record([(1, 'test_a/child#1', None, 'child', None, [], None,
                        b'digest', 'same', 'test_a')])
    assert comparison.counts == {'test_a': {('child', 'same'): 1}}
    assert comparison.seen == {'test_a/child#1'}


def test_legacy_previous_and_fingerprint_rows_keep_address_parsing():
    root = 'tests/test_a.py::test_a'
    address = root + '/program.py:child#1'
    reference = previous.Previous('before', {}, roots={root})
    assert reference.covers(address)
    assert not reference.covers('tests/test_b.py::test_b/program.py:child#1')
    comparison = previous.Comparison(reference, {}, {'tests/test_a.py::test_a'})
    comparison.record([(1, address, None, 'child', None, [], None, b'digest', 'same')])
    assert comparison.counts == {root: {('child', 'same'): 1}}


def test_stack_retains_entry_root_through_copied_contexts_threads_and_resume():
    import contextvars
    import threading
    from ldr import tracer
    token = tracer._stack.set(())
    observed = []
    try:
        tracer._push_stack('creator', 'tests/a.py::test_a/creator#1', ())
        inherited = contextvars.copy_context()
        tracer._stack.set(())
        tracer._push_stack('later', 'tests/b.py::test_b/later#1', ())
        def child():
            tracer._push_stack('child', 'tests/a.py::test_a/creator#1/child#1', tracer._stack.get())
            observed.append(tracer._stack.get()[0][2])
        inherited.copy().run(child)
        thread = threading.Thread(target=inherited.copy().run, args=(child,))
        thread.start(); thread.join()
        # A suspended generator restores its entry root, not the resumer's root.
        tracer._push_stack('generator', 'tests/a.py::test_a/generator#1',
                           tracer._stack.get(), 'tests/a.py::test_a')
        observed.append(tracer._stack.get()[0][2])
        assert observed == ['tests/a.py::test_a'] * 3
    finally:
        tracer._stack.reset(token)


import pytest


@pytest.mark.parametrize('mode', ['generator', 'detached', 'copied', 'thread', 'isolated'])
def test_real_recording_preserves_entry_context_root(tmp_path, monkeypatch, mode):
    import asyncio
    import contextvars
    import threading
    from ldr import tracer
    space = dict(asyncio=asyncio, contextvars=contextvars)
    exec(compile('def child(): return 3\ndef generator():\n yield 1\n return child()\ndef copied(): return contextvars.copy_context()\nasync def delayed():\n await asyncio.sleep(0)\n return child()\nasync def creator(): return asyncio.create_task(delayed())\n', str(tmp_path/'program.py'), 'exec'), space)
    seen = []
    push = tracer._push_stack
    def observed(*args):
        push(*args)
        seen.append(tracer._stack.get()[0][1:])
    monkeypatch.setattr(tracer, '_push_stack', observed)
    recorder = tracer.Recorder([str(tmp_path)])
    recorder.begin_test('tests/a.py::test_a')
    recorder.start()
    try:
        if mode == 'generator':
            it = space['generator'](); assert next(it) == 1
            recorder.begin_test('tests/b.py::test_b')
            with pytest.raises(StopIteration) as stopped: next(it)
            assert stopped.value.value == 3
        elif mode == 'detached':
            async def run():
                job = await space['creator']()
                recorder.begin_test('tests/b.py::test_b')
                assert await job == 3
            asyncio.run(run())
        else:
            ctx = space['copied']()
            recorder.begin_test('tests/b.py::test_b')
            if mode == 'thread':
                thread = threading.Thread(target=ctx.run, args=(space['child'],))
                thread.start(); thread.join()
            elif mode == 'isolated': contextvars.Context().run(space['child'])
            else: assert ctx.run(space['child']) == 3
    finally: recorder.stop()
    assert recorder.callback_failures()['total'] == 0, recorder.callback_failures()
    children = [(address, root) for address, root in seen if ':child#' in address]
    assert children
    expected = 'tests/b.py::test_b' if mode == 'isolated' else 'tests/a.py::test_a'
    assert all(root == expected and address.startswith(expected) for address,root in children)
