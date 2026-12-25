"""One end-to-end provenance chain across overlap, loss, death and publication failure."""
import json
import os
from pathlib import Path
import sqlite3
import sys
from ldr import processes
from ldr.store import read_result


def test_overlapping_lost_interrupted_runs_keep_the_right_provenance(tmp_path):
    repo=Path(__file__).parents[1]
    (tmp_path/'app.py').write_text("import sys\nprint('TARGET READY',flush=True)\nsys.stdin.readline()\ndef work(x): return x+1\nwork(1)\nwork(2)\n")
    hook=tmp_path/'hook';hook.mkdir()
    (hook/'sitecustomize.py').write_text('''import sys,os
if os.environ.get('LDR_RUN_CHILD')=='1':
 from ldr.tracer import Recorder
 from ldr.sink import RemoteStore
 original_scope=Recorder._in_scope
 injected=False
 def scope(self,filename):
  global injected
  caller=sys._getframe(1);code=caller.f_locals.get('code')
  if not injected and caller.f_code.co_name=='_on_start' and code is not None and code.co_name=='work':
   injected=True
   raise RuntimeError('provenance callback loss')
  return original_scope(self,filename)
 Recorder._in_scope=scope
 def interrupted(self,status,**kwargs):
  from ldr.cli import _write_result
  original=os.replace
  def replace(source,destination):
   if os.path.abspath(destination)==os.path.join(os.getcwd(),'.ldr','latest','result.json'):
    raise PermissionError('injected interrupted publication')
   return original(source,destination)
  os.replace=replace
  _write_result('interrupted result',{'status':status,'findings':[],'failures':[]},os.path.join(os.getcwd(),'.ldr'),self)
  os._exit(7)
 RemoteStore.finish=interrupted
''')
    active=[]
    def start(paths):
        process=processes.Popen([sys.executable,'-m','ldr','run','app.py'],cwd=tmp_path,
            env=dict(os.environ,PYTHONHASHSEED='0',PYTHONPATH=os.pathsep.join(map(str,paths))),
            stdin=processes.subprocess.PIPE,stdout=processes.subprocess.PIPE,stderr=processes.subprocess.PIPE,text=True)
        active.append(process)
        lines=[]
        for line in process.stdout:
            lines.append(line)
            if 'TARGET READY' in line: return process,lines
        raise AssertionError('target did not reach handshake: '+''.join(lines)+process.stderr.read())
    def finish(process,lines,expected):
        out,err=process.communicate(input='finish\n')
        assert process.returncode==expected,''.join(lines)+out+err
        return ''.join(lines)+out,err
    def all_runs():
        with sqlite3.connect(tmp_path/'.ldr/traces.sqlite3') as connection:
            return [row[0] for row in connection.execute('SELECT id FROM runs ORDER BY started_ns,id')]
    try:
        first,first_lines=start([repo]);first_id,=all_runs()
        second,second_lines=start([hook,repo]);assert len(all_runs())==2
        second_id=all_runs()[1]
        finish(first,first_lines,0)
        second_out,second_err=finish(second,second_lines,7)
        assert 'interrupted publication' in second_err
        assert 'died' in second_out+second_err
        owned=[read_result(tmp_path/'.ldr/runs'/run/'result.json') for run in (first_id,second_id)]
        assert [item['status']['run_id'] for item in owned]==[first_id,second_id]
        dead=owned[1]['status']
        assert dead['died']
        assert dead['callback_failures']['total']==1
        for run,payload in zip((first_id,second_id),owned):
            states=[json.loads(p.read_text()) for p in (tmp_path/'.ldr/runs').glob('*/state.json')]
            state,=[state for state in states if state.get('store_run_id')==run]
            assert payload['status']['machine']['facts']['cpu_window']['program']['identity']==state['program_identity']
        third,third_lines=start([repo]);third_id=all_runs()[-1]
        third_out,_=finish(third,third_lines,0)
        latest=read_result(tmp_path/'.ldr/latest/result.json')
        assert latest['status']['run_id']==third_id
        assert json.loads((tmp_path/'.ldr/latest/result.json').read_text())['status']['run_id']==third_id
        reference=latest['status']['reference']
        assert reference['run_id']==second_id
        assert reference['new']==reference['different']==reference['missing']==0
        assert reference['not_compared']>0
        reasons=reference['not_compared_reasons']
        assert any('lost capture' in gap['reason'] and gap['count']>0 for gap in reasons)
        assert any('died at' in gap['reason'] for gap in reasons)
    finally:
        for process in active:
            if process.poll() is None:
                process.kill();process.wait()
