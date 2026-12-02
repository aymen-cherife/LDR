"""A task inherits its causal trace address even after its creator returns."""
import asyncio
import sqlite3
import pytest
from ldr.call_stream import CallStream
from ldr.sqlite_store import TraceStore
from ldr.tracer import Recorder


@pytest.mark.parametrize('failure', [False, True])
def test_streaming_detached_task_keeps_its_inherited_address(tmp_path, failure):
    functions = {'asyncio': asyncio}
    ending = ' raise ValueError("detached")\n' if failure else ' return 3\n'
    source = ('async def child():\n await asyncio.sleep(0)\n' + ending +
              'async def parent():\n return asyncio.create_task(child())\n'
              'async def main():\n job=await parent()\n return await job\n')
    exec(compile(source, str(tmp_path / 'program.py'), 'exec'), functions)
    recorder = Recorder([str(tmp_path)], project_root=str(tmp_path), build_tree=False)
    store = TraceStore.start(tmp_path / '.ldr', {'runner': 'run', 'target': 'program.py'}, 1000, 30)
    recorder.call_stream = CallStream(store, 'main')
    recorder.start()
    try:
        if failure:
            with pytest.raises(ValueError, match='detached'):
                asyncio.run(functions['main']())
        else:
            assert asyncio.run(functions['main']()) == 3
    finally:
        recorder.stop()
    recorder.call_stream.finish()
    store.finish({})
    with sqlite3.connect(store.path) as connection:
        rows = connection.execute('SELECT frame_id,function,error FROM call_records ORDER BY ordinal').fetchall()
    store.close()
    assert recorder.callback_failures()['total'] == 0, recorder.callback_failures()
    assert recorder._addresses == {}
    assert [row[1] for row in rows] == ['program.py:main', 'program.py:parent', 'program.py:child']
    assert rows[2][0] == 'program.py:main#1/program.py:parent#1/program.py:child#1'

    assert [row[2] for row in rows] == (['ValueError', None, 'ValueError'] if failure else [None, None, None])
