"""Per-thread work rows preserve publication, call association and totals."""
import gc
import threading
import weakref
from types import SimpleNamespace
import pytest
from ldr import call_stream as cs


def make_stream():
    batches=[]
    def append(worker,rows,fingerprints,sizes):
        batches.append((list(rows),list(fingerprints),list(sizes)))
        return len(rows)
    store=SimpleNamespace(reference_run=None,capture_boundaries=False,capture_deep=False,capture_lines=False,
                          remote=False,first_calls=8,last_calls=1,batch_size=1000,
                          finish_stream=lambda worker,summary:None,append_stream=append)
    return cs.CallStream(store,'main'),batches


def test_append_after_prefix_copy_stays_for_the_next_drain():
    take=cs._take_rows
    copied=threading.Event();appended=threading.Event()
    class Rows(list):
        def __getitem__(self,key):
            prefix=super().__getitem__(key)
            copied.set();appended.wait()
            return prefix
    rows=Rows([('first',1)])
    def publish():
        copied.wait();rows.append(('later',2));appended.set()
    thread=threading.Thread(target=publish);thread.start()
    prefix=take(rows);thread.join()
    assert prefix==[('first',1)]
    assert rows==[('later',2)]


@pytest.mark.parametrize('kind',['cost','sizes'])
def test_publication_never_acquires_the_stream_lock(kind):
    stream,_=make_stream();lock=stream.lock
    class Rejected:
        def __enter__(self): raise AssertionError('publication acquired CallStream.lock')
        def __exit__(self,*args): pass
    stream.lock=Rejected()
    try:
        if kind=='cost': stream.add_cost('function',7)
        else: stream.add_sizes(3,[('exit','return','','int',1)])
    finally: stream.lock=lock
    with stream.lock: stream._collect_rows()
    if kind=='cost': assert stream.finish()['fingerprint']['cost']=={'function':7}
    else: assert stream.sizes==[(3,'exit','return','','int',1)]


def test_size_rows_follow_call_completion_order_across_threads():
    stream,batches=make_stream()
    frames=[SimpleNamespace(f_back=None,f_locals={}) for _ in range(3)]
    for index,frame in enumerate(frames,1):
        stream.start(frame,f'call-{index}','function',{},None,detail=False)
    def close(index):
        stream.close(frames[index-1],f'call-{index}',{},'unknown',None,None,None,
                     sizes=[('exit','return','','int',index)])
    close(3)
    thread=threading.Thread(target=close,args=(1,));thread.start();thread.join()
    close(2);stream.flush()
    assert len(batches)==1
    _,fingerprints,sizes=batches[0]
    assert [row[0] for row in fingerprints]==[3,1,2]
    assert sizes==[(i,'exit','return','','int',i) for i in (3,1,2)]


def test_costs_survive_repeated_drains_from_several_producers():
    stream,_=make_stream();collect=stream._collect_rows
    rounds=threading.Barrier(5)
    def publish(index):
        for _ in range(20):
            for _ in range(10):stream.add_cost(str(index),1)
            rounds.wait();rounds.wait()
    threads=[threading.Thread(target=publish,args=(i,)) for i in range(4)]
    for thread in threads:thread.start()
    for _ in range(20):
        rounds.wait()
        with stream.lock:collect()
        rounds.wait()
    for thread in threads:thread.join()
    assert stream.finish()['fingerprint']['cost']=={str(i):200 for i in range(4)}


def test_freed_stream_cannot_leave_a_live_owner_or_stale_registry_entry():
    registry=cs._row_buffers
    stream,_=make_stream();stream.add_cost('old',7)
    key=id(stream);reference=weakref.ref(stream)
    del stream;gc.collect()
    assert reference() is None
    assert key not in registry
    stream,_=make_stream();stream.add_cost('new',11)
    assert stream.finish()['fingerprint']['cost']=={'new':11}


def test_size_publication_snapshots_mutable_metadata_before_the_caller_reuses_it():
    stream,batches=make_stream()
    frame=SimpleNamespace(f_back=None,f_locals={})
    stream.start(frame,'call','function',{},None,detail=False)
    rows=[['exit','return','','int',1]]
    stream.close(frame,'call',{},'unknown',None,None,None,sizes=rows)
    rows[0][-1]=999
    rows.append(('exit','argument','other','int',2))
    stream.flush()
    assert batches[0][2]==[(1,'exit','return','','int',1)]


def test_size_iterators_run_on_the_publishing_thread_before_close_returns():
    stream,batches=make_stream()
    frame=SimpleNamespace(f_back=None,f_locals={})
    stream.start(frame,'call','function',{},None,detail=False)
    read=[]
    def rows():
        read.append(threading.get_ident())
        yield ('exit','return','','int',1)
    stream.close(frame,'call',{},'unknown',None,None,None,sizes=rows())
    assert read==[threading.get_ident()]
    stream.flush()
    assert batches[0][2]==[(1,'exit','return','','int',1)]
