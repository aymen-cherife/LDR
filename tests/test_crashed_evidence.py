"""Committed evidence survives an owner killed before final publication."""
import json
import os
from pathlib import Path
import sys
import pytest
from ldr import machine,previous,processes
from ldr.call_stream import CallStream
from ldr.sqlite_store import TraceStore

REPO=Path(__file__).parents[1]


def test_killed_recording_keeps_committed_prefix_and_compares_next_run(tmp_path):
    script=tmp_path/'owner.py'
    script.write_text('''import json,os,sys
sys.modules['ldr._native']=None
from ldr.sqlite_store import TraceStore
from ldr.call_stream import CallStream
from ldr.tracer import Recorder
from ldr import machine
from pathlib import Path
root=Path.cwd()
store=TraceStore.start(root/'.ldr',{'runner':'run','target':'app.py'},1,1)
stream=CallStream(store,'main')
space={}
exec(compile('def work(x): return x+1\\n',str(root/'app.py'),'exec'),space)
recorder=Recorder([str(root)],build_tree=False)
recorder.call_stream=stream
recorder.start()
space['work'](1)
recorder.stop()
stream.flush()
rundir=root/'.ldr/runs/killed'
rundir.mkdir(parents=True)
identity=machine.process_identity(os.getpid())
(rundir/'state.json').write_text(json.dumps({'state':'running','pid':os.getpid(),'pid_start':identity[0] if identity else None,'store_run_id':store.run_id}))
print(json.dumps({'id':store.run_id}),flush=True)
sys.stdin.buffer.read()
''')
    process=processes.Popen([sys.executable,str(script)],cwd=tmp_path,
        env=dict(os.environ,PYTHONPATH=str(REPO)),stdin=__import__('subprocess').PIPE,
        stdout=__import__('subprocess').PIPE,stderr=__import__('subprocess').PIPE,text=True)
    try:
        line=process.stdout.readline()
        assert line,process.stderr.read()
        old_id=json.loads(line)['id']
        process.kill();process.wait()
    finally:
        if process.poll() is None: process.kill();process.wait()
    store=TraceStore(str(tmp_path/'.ldr/traces.sqlite3'),old_id,1,1)
    with store._connect() as connection:
        staged=connection.execute('SELECT frame_id,signature,parts FROM call_records_stage WHERE run_id=?',(old_id,)).fetchall()
    assert len(staged)==1
    report=machine.check(str(tmp_path/'.ldr'),keep=2,sample=False,python_start=False)
    with store._connect() as connection:
        kept=connection.execute('SELECT frame_id,signature,parts FROM call_records WHERE run_id=?',(old_id,)).fetchall()
        status=json.loads(connection.execute('SELECT status FROM runs WHERE id=?',(old_id,)).fetchone()[0])
        assert connection.execute('PRAGMA integrity_check').fetchone()==('ok',)
    assert kept==staged
    assert status['died'] and status['last_address']==staged[0][0]
    new=TraceStore.start(tmp_path/'.ldr',{'runner':'run','target':'app.py'},1,1)
    with new._connect() as connection:
        new.reference_run=previous.script_run(connection,new.run_id)
    assert new.reference_run==old_id
    stream=CallStream(new,'main')
    assert stream._compare(staged[0][0],staged[0][1],True)=='same'
    assert stream._compare('app.py:work#2',b'new-tail',True)=='not compared'
    snapshot=new.comparison_snapshot()
    comparison=previous.Comparison(previous.Previous(*snapshot),{},None)
    comparison.record([(1,staged[0][0],None,'app.py:work',None,[],None,staged[0][1],'same'),
                       (2,'app.py:work#2',None,'app.py:work',None,[],None,b'new-tail','not compared')])
    result,_=comparison.result({},set())
    assert result['same']==result['not_compared']==1
    assert result['new']==result['different']==0
    assert 'previous run died at' in result['not_compared_reasons'][0]['reason']


def test_dead_last_address_is_completion_order_not_entry_ordinal(tmp_path):
    store=TraceStore.start(tmp_path/'.ldr',{'runner':'run','target':'app.py'},100,1)
    # The outer call entered first and completed last.
    def row(ordinal,name):
        return (ordinal,f'app.py:{name}#{ordinal}',None,'app.py:'+name,None,[],None,b'signature',None)
    store.append_stream('main',[],[row(2,'inner'),row(1,'outer')])
    directory=tmp_path/'.ldr/runs/dead';directory.mkdir(parents=True)
    (directory/'state.json').write_text(json.dumps({'state':'running','pid':0,'store_run_id':store.run_id}))
    machine.check(str(tmp_path/'.ldr'),keep=2,sample=False,python_start=False)
    with store._connect() as connection:
        status=json.loads(connection.execute('SELECT status FROM runs WHERE id=?',(store.run_id,)).fetchone()[0])
    assert status['last_address']=='app.py:outer#1'
