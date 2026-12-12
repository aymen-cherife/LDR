"""A partial previous recording is evidence with explicit coverage gaps."""
import json
from ldr import previous
from ldr.call_stream import CallStream
from ldr.sqlite_store import TraceStore


def before_and_after(tmp_path, status):
    path=tmp_path/'.ldr'
    old=TraceStore.start(path, {'runner':'run','target':'app.py'},100,1)
    old.finish(status)
    new=TraceStore.start(path, {'runner':'run','target':'app.py'},100,1)
    with new._connect() as connection:
        new.reference_run=previous.script_run(connection,new.run_id)
    return old,new


def test_lost_capture_is_reference_with_no_false_new_calls(tmp_path):
    old,new=before_and_after(tmp_path, {'callback_failures':{'total':1,'entries':[
        {'function':'work','event':'PY_START','loss':'remaining capture for this call','address':None,'count':1}]}})
    assert new.reference_run == old.run_id
    stream=CallStream(new,"main")
    verdict=stream._compare('app.py:work#1', b'signature',True)
    assert verdict=='not compared'
    snapshot=new.comparison_snapshot()
    reference=previous.Previous(*snapshot)
    comparison=previous.Comparison(reference,{},None)
    comparison.record([(1,'app.py:work#1',None,'app.py:work',None,[],None,b'signature',verdict)])
    result,_=comparison.result({},set())
    assert result['new']==result['different']==0
    assert result['not_compared']==1
    assert 'previous run lost capture' in result['not_compared_reasons'][0]['reason']
    assert result['not_compared_reasons'][0]['count']==1


def test_successful_native_fallback_is_complete_reference(tmp_path):
    old,new=before_and_after(tmp_path, {'native_failures':{'total':1,'entries':[]},
                                      'native_capture_failures':{'total':1,'entries':[]}})
    assert new.reference_run==old.run_id
    assert CallStream(new,"main")._compare('app.py:work#1',b'signature',True)=='new'


def test_known_test_scope_loss_does_not_hide_other_test(tmp_path):
    old=TraceStore.start(tmp_path/'.ldr',{'runner':'pytest'},100,1)
    root='tests/a.py::test_a'
    old.finish({'callback_failures':{'total':1,'entries':[
        {'function':'work','event':'PY_RETURN','loss':'remaining capture for this call',
         'address':root+'/app.py:work#1','count':1}]}})
    with old._connect() as connection:
        reference=previous.load(connection,old.run_id,roots={root,'tests/b.py::test_b'})
    stream=object.__new__(CallStream);stream.previous=reference
    assert stream._compare(root+'/app.py:work#2',b'x',True,root)=='not compared'
    assert stream._compare('tests/b.py::test_b/app.py:work#1',b'x',True,'tests/b.py::test_b')=='new'


def test_real_callback_loss_in_run_one_is_not_a_new_call_in_run_two(tmp_path):
    import os,sys
    from pathlib import Path
    from ldr import processes
    repo=Path(__file__).parents[1]
    (tmp_path/'app.py').write_text('def work(x): return x+1\nwork(1)\nwork(2)\n')
    hook=tmp_path/'hook';hook.mkdir()
    (hook/'sitecustomize.py').write_text('''import os,sys
if os.environ.get('LDR_RUN_CHILD')=='1':
 from ldr.tracer import Recorder
 original=Recorder._in_scope
 injected=False
 def scope(self,filename):
  global injected
  caller=sys._getframe(1)
  code=caller.f_locals.get('code')
  if not injected and caller.f_code.co_name=='_on_start' and code is not None and code.co_name=='work':
   injected=True
   raise RuntimeError('lost callback')
  return original(self,filename)
 Recorder._in_scope=scope
''')
    def run(paths):
        result=processes.run([sys.executable,'-m','ldr','run','app.py','--timeout=0'],cwd=tmp_path,
            env=dict(os.environ,PYTHONHASHSEED='0',PYTHONPATH=os.pathsep.join(map(str,paths))),capture_output=True,text=True)
        assert result.returncode==0,result.stdout+result.stderr
        return json.loads((tmp_path/'.ldr/last.json').read_text()), result.stdout
    first,_=run([hook,repo])
    assert first['status']['callback_failures']['total']==1
    second,text=run([repo])
    reference=second['status']['reference']
    assert reference['run_id']==first['status']['run_id']
    assert reference['new']==reference['different']==reference['missing']==0
    assert reference['not_compared']>0
    assert 'previous run lost capture at' in text
