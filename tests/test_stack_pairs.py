"""The logical trace stack stores one immutable pair per call and isolates tasks."""
import asyncio
from ldr import tracer
from recorded_calls import Recorder


def test_deep_calls_use_constant_size_contextvar_updates(tmp_path, monkeypatch):
    context = tracer._stack
    lengths = []
    class Observed:
        def get(self):
            return context.get()
        def set(self, value):
            lengths.append(len(value))
            return context.set(value)
    monkeypatch.setattr(tracer, '_stack', Observed())
    functions = {}
    exec(compile('def descend(n):\n if n: return descend(n-1)\n return n\n',
                 str(tmp_path / 'program.py'), 'exec'), functions)
    recorder = Recorder([str(tmp_path)])
    recorder.start()
    try:
        assert functions['descend'](40) == 0
    finally:
        recorder.stop()
    assert recorder.callback_failures()['total'] == 0
    assert set(lengths) == {0, 2}
    nodes = []
    children = recorder.roots
    while children:
        assert len(children) == 1
        nodes.append(children[0])
        children = children[0].children
    assert len(nodes) == 41


def test_two_tasks_keep_separate_logical_trace_stacks(tmp_path):
    functions = {'asyncio': asyncio}
    exec(compile('async def child(name):\n await asyncio.sleep(0)\n return name\n'
                 'async def parent():\n return await asyncio.gather(child("a"), child("b"))\n',
                 str(tmp_path / 'program.py'), 'exec'), functions)
    recorder = Recorder([str(tmp_path)])
    recorder.start()
    try:
        assert asyncio.run(functions['parent']()) == ['a', 'b']
    finally:
        recorder.stop()
    assert recorder.callback_failures()['total'] == 0
    assert len(recorder.roots) == 1
    parent = recorder.roots[0]
    assert len(parent.children) == 2
    assert {child.in_['name'] for child in parent.children} == {"'a'", "'b'"}
    assert len({child.frame_id for child in parent.children}) == 2
    assert all(not child.children for child in parent.children)
