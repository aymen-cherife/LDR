"""Force legal concurrent increments and check the actual reported cost."""
import sys
import threading
import time
from types import SimpleNamespace
from ldr.call_stream import CallStream


def test_cost_increments_survive_threads_yielding_after_the_read():
    store=SimpleNamespace(reference_run=None,capture_boundaries=False,capture_deep=False,
                          remote=False,first_calls=8,last_calls=1,batch_size=1000,
                          finish_stream=lambda worker,summary:None)
    stream=CallStream(store,'main')
    target=CallStream.add_cost.__code__
    begin=threading.Barrier(4)
    yielded=set()
    returned=[]
    monitor=sys.monitoring
    tool=next((i for i in range(6) if monitor.get_tool(i) is None),None)
    assert tool is not None,'the concurrency test needs one spare monitoring tool id'
    def instruction(code,offset):
        yielded.add(threading.get_ident())
        time.sleep(0)  # scheduling only, not a deadline or timeout
    def complete(code,offset,value):
        returned.append(threading.get_ident())
    def work():
        begin.wait()
        for _ in range(200): stream.add_cost('same_function',1)
    monitor.use_tool_id(tool,'cost-write-interleaving')
    try:
        monitor.register_callback(tool,monitor.events.INSTRUCTION,instruction)
        monitor.register_callback(tool,monitor.events.PY_RETURN,complete)
        monitor.set_local_events(tool,target,monitor.events.INSTRUCTION|monitor.events.PY_RETURN)
        threads=[threading.Thread(target=work) for _ in range(4)]
        for thread in threads: thread.start()
        for thread in threads: thread.join()
    finally:
        monitor.set_local_events(tool,target,0)
        monitor.register_callback(tool,monitor.events.INSTRUCTION,None)
        monitor.register_callback(tool,monitor.events.PY_RETURN,None)
        monitor.free_tool_id(tool)
    assert len(returned)==800,'all 800 actual increments must complete'
    assert yielded=={thread.ident for thread in threads},'every worker must actually be preempted'
    summary=stream.finish()
    assert summary['fingerprint']['cost']=={'same_function':800},summary['fingerprint']['cost']
