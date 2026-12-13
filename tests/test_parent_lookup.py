"""Own-stack parents are used only after proof against the physical caller."""
from types import SimpleNamespace
from ldr import tracer
from ldr.call_stream import CallStream
from ldr.timing import CallTiming


def test_one_proof_supplies_the_three_streaming_parent_lookups(tmp_path):
    shared = object()
    parent = SimpleNamespace(f_back=None)
    scope = {}
    exec(compile('def child(self): pass\n',str(tmp_path/'program.py'),'exec'), scope)
    class Frame:
        f_code = scope['child'].__code__
        f_locals = {'self':shared}
        reads = 0
        @property
        def f_back(self):
            self.reads += 1
            return parent
    frame = Frame()
    recorder = tracer.Recorder([str(tmp_path)], build_tree=False)
    store = SimpleNamespace(reference_run=None,first_calls=8,capture_lines=False,
                            capture_boundaries=False,remote=False)
    stream = recorder.call_stream = CallStream(store,'main')
    timing = CallTiming(0);timing.resume(0,None)
    recorder._invocation(id(parent)).timing = timing
    recorder._invocation(id(parent)).receiver = (parent,shared,False)
    stream.active[id(parent)] = (7,None,'parent','parent',{},None,None,True,None)
    entry = tracer._Shadow(None,id(parent),0)
    token = tracer._stack.set(((entry,'parent'),()))
    try:
        recorder._start_capture(frame.f_code,frame,1,'program.py:child',100)
    finally:
        tracer._stack.reset(token)
    assert recorder._invocations[id(frame)].timing.parent is timing
    assert recorder._invocations[id(frame)].receiver == (frame,shared,True)
    assert stream.active[id(frame)][1] == 7
    assert frame.reads == 1


import asyncio
import contextvars
import threading
import pytest


@pytest.mark.parametrize('mode', ['direct','isolated','copied','different_copy','thread','detached','generator','bridge'])
def test_proven_parents_match_physical_walks_in_each_context(tmp_path, monkeypatch, mode):
    observed = []
    def physical(mapping, frame, select=lambda value:True):
        caller = frame.f_back
        while caller is not None:
            value = mapping.get(id(caller))
            if value is not None and select(value): return value
            caller = caller.f_back
    arguments = tracer.Recorder._argument_fingerprints
    def captured(recorder, code, frame, entering=False, parent_fid=None):
        receiver = physical({fid: state.receiver for fid, state in recorder._invocations.items() if state.receiver is not None}, frame)
        result = arguments(recorder, code, frame, entering, parent_fid)
        if entering:
            name = code.co_varnames[0] if code.co_argcount else None
            held = frame.f_locals.get(name) if name in ('self','cls') else None
            expected = held is not None and receiver is not None and held is receiver[1]
            assert recorder._invocations[id(frame)].receiver[2] == expected
        return result
    monkeypatch.setattr(tracer.Recorder, '_argument_fingerprints', captured)
    start = CallStream.start
    def started(stream, frame, *args, **kwargs):
        expected = physical(stream.active, frame)
        fid = kwargs.get('parent_fid', args[4] if len(args)>4 else None)
        if fid is not None:
            assert fid == id(frame.f_back)
            assert expected is stream.active.get(fid)
        timing = physical({fid: state.timing for fid, state in recorder._invocations.items() if state.timing is not None},frame,lambda value:value.active_since is not None)
        assert recorder._invocations[id(frame)].timing.parent is timing
        observed.append((frame.f_code.co_name,fid is not None))
        result = start(stream, frame, *args, **kwargs)
        assert stream.active[id(frame)][1] == (expected[0] if expected is not None else None)
        return result
    monkeypatch.setattr(CallStream, 'start', started)
    namespace = dict(asyncio=asyncio,contextvars=contextvars,threading=threading)
    outside = {}
    exec(compile('def bridge(call): return call()\n',str(tmp_path.parent/'outside.py'),'exec'),outside)
    namespace['bridge'] = outside['bridge']
    source = '''
class Box:
 def child(self): return 1
 def direct(self): return self.child()
 def isolated(self): return contextvars.Context().run(self.child)
 def copied(self): return contextvars.copy_context().run(self.child)
 def prepare(self): return contextvars.copy_context()
 def different_copy(self, ctx): return ctx.run(self.child)
 def thread(self):
  ctx=contextvars.copy_context()
  job=threading.Thread(target=ctx.run,args=(self.child,))
  job.start()
  job.join()
 def generator(self):
  yield self.child()
  yield self.child()
 def first(self,it): return next(it)
 def second(self,it): return next(it)
 async def async_child(self):
  await asyncio.sleep(0)
  return self.child()
 async def detached(self): return asyncio.create_task(self.async_child())
 def bridged(self): return bridge(self.child)
async def main(box):
 job=await box.detached()
 return await job
'''
    exec(compile(source,str(tmp_path/'program.py'),'exec'),namespace)
    recorder=tracer.Recorder([str(tmp_path)],build_tree=False)
    store=SimpleNamespace(reference_run=None,first_calls=8,capture_lines=False,
                          capture_boundaries=False,remote=False,batch_size=1000)
    recorder.call_stream=CallStream(store,'main')
    box=namespace['Box']()
    recorder.start()
    try:
        if mode=='different_copy': box.different_copy(box.prepare())
        elif mode=='detached': assert asyncio.run(namespace['main'](box))==1
        elif mode=='generator':
            it=box.generator();assert box.first(it)==1;assert box.second(it)==1
            it.close()
        elif mode=='bridge': assert box.bridged()==1
        else: getattr(box,mode)()
    finally: recorder.stop()
    assert recorder.callback_failures()['total']==0,recorder.callback_failures()
    children=[fast for name,fast in observed if name=='child']
    assert children
    if mode in ('isolated','different_copy','thread','bridge'): assert not any(children)
    else: assert all(children)


def test_parent_is_looked_up_after_argument_code_can_change_active_calls(tmp_path, monkeypatch):
    recorder=tracer.Recorder([str(tmp_path)],build_tree=False)
    store=SimpleNamespace(reference_run=None,first_calls=8,capture_lines=False,
                          capture_boundaries=False,remote=False)
    stream=recorder.call_stream=CallStream(store,'main')
    parent=SimpleNamespace(f_back=None)
    namespace={};exec(compile('def child(): pass\n',str(tmp_path/'program.py'),'exec'),namespace)
    frame=SimpleNamespace(f_code=namespace['child'].__code__,f_locals={},f_back=parent)
    timing=CallTiming(0);timing.resume(0,None)
    recorder._invocation(id(parent)).timing=timing
    recorder._invocation(id(parent)).receiver=(parent,None,False)
    stream.active[id(parent)]=(7,None,'parent','parent',{},None,None,True,None)
    original=recorder._argument_fingerprints
    def changed(*args,**kwargs):
        result=original(*args,**kwargs)
        stream.active.pop(id(parent))
        return result
    monkeypatch.setattr(recorder,'_argument_fingerprints',changed)
    token=tracer._stack.set(((tracer._Shadow(None,id(parent),0),'parent'),()))
    try: recorder._start_capture(frame.f_code,frame,1,'program.py:child',100)
    finally: tracer._stack.reset(token)
    assert stream.active[id(frame)][1] is None


def test_receiver_is_looked_up_when_argument_capture_begins(tmp_path, monkeypatch):
    recorder=tracer.Recorder([str(tmp_path)],build_tree=False)
    store=SimpleNamespace(reference_run=None,first_calls=8,capture_lines=False,
                          capture_boundaries=False,remote=False)
    stream=recorder.call_stream=CallStream(store,'main')
    parent=SimpleNamespace(f_back=None);shared=object()
    namespace={};exec(compile('def child(self): pass\n',str(tmp_path/'program.py'),'exec'),namespace)
    frame=SimpleNamespace(f_code=namespace['child'].__code__,f_locals={'self':shared},f_back=parent)
    timing=CallTiming(0);timing.resume(0,None)
    recorder._invocation(id(parent)).timing=timing
    recorder._invocation(id(parent)).receiver=(parent,shared,False)
    stream.active[id(parent)]=(7,None,'parent','parent',{},None,None,True,None)
    original=recorder._argument_fingerprints
    def changed(*args,**kwargs):
        recorder._invocation(id(parent)).receiver=(parent,None,False)
        return original(*args,**kwargs)
    monkeypatch.setattr(recorder,'_argument_fingerprints',changed)
    token=tracer._stack.set(((tracer._Shadow(None,id(parent),0),'parent'),()))
    try: recorder._start_capture(frame.f_code,frame,1,'program.py:child',100)
    finally: tracer._stack.reset(token)
    assert recorder._invocations[id(frame)].receiver[2] is False
    assert 'self' in stream.active[id(frame)][4]


def test_stale_context_and_missing_or_inactive_parent_maps_keep_physical_fallback(tmp_path):
    recorder=tracer.Recorder([str(tmp_path)],build_tree=False)
    store=SimpleNamespace(reference_run=None,first_calls=8,capture_lines=False,
                          capture_boundaries=False,remote=False)
    stream=recorder.call_stream=CallStream(store,'main')
    ancestor=SimpleNamespace(f_back=None)
    caller=SimpleNamespace(f_back=ancestor)
    shared=object();other=object()
    namespace={};exec(compile('def child(self): pass\n',str(tmp_path/'program.py'),'exec'),namespace)
    frame=SimpleNamespace(f_code=namespace['child'].__code__,f_locals={'self':shared},f_back=caller)
    timing=CallTiming(0);timing.resume(0,None)
    recorder._invocation(id(caller)).timing=CallTiming(0)  # not active
    recorder._invocation(id(ancestor)).timing=timing
    recorder._invocation(id(caller)).receiver=(other,None,False)  # stale frame identity
    recorder._invocation(id(ancestor)).receiver=(ancestor,shared,False)
    stream.active[id(ancestor)]=(7,None,'ancestor','ancestor',{},None,None,True,None)
    # A copied context may outlive its original frame; only the actual
    # caller's live maps may determine any of the three parents.
    token=tracer._stack.set(((tracer._Shadow(None,id(caller),0),'old-address'),()))
    try: recorder._start_capture(frame.f_code,frame,1,'program.py:child',100)
    finally: tracer._stack.reset(token)
    assert recorder._invocations[id(frame)].timing.parent is timing
    assert recorder._invocations[id(frame)].receiver==(frame,shared,True)
    assert stream.active[id(frame)][1]==7


def test_reused_caller_id_cannot_supply_a_stream_or_timing_parent(tmp_path):
    recorder = tracer.Recorder([str(tmp_path)], build_tree=False)
    store = SimpleNamespace(reference_run=None, first_calls=8, capture_lines=False,
                            capture_boundaries=False, remote=False)
    stream = recorder.call_stream = CallStream(store, 'main')
    caller = SimpleNamespace(f_back=None)
    old_frame = object()
    namespace = {}
    exec(compile('def child(): pass\n', str(tmp_path / 'program.py'), 'exec'), namespace)
    frame = SimpleNamespace(f_code=namespace['child'].__code__, f_locals={}, f_back=caller)
    stale = CallTiming(0)
    stale.resume(0, None)
    recorder._invocation(id(caller)).timing = stale
    recorder._invocation(id(caller)).receiver = (old_frame, None, False)
    stream.active[id(caller)] = (99, None, 'dead-parent', 'dead-parent', {}, None, None, True, None)
    token = tracer._stack.set(((tracer._Shadow(None, id(caller), 0), 'dead-parent'), ()))
    try:
        recorder._start_capture(frame.f_code, frame, 1, 'program.py:child', 100)
    finally:
        tracer._stack.reset(token)
    assert recorder._invocations[id(frame)].timing.parent is None
    assert stream.active[id(frame)][1] is None
