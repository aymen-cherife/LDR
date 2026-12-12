"""A full result disk cannot be the only route for its own diagnostic."""
import errno
import os
from pathlib import Path
import pytest
from ldr import supervisor


def test_full_log_disk_reports_and_forwards_every_unwritten_output_byte(tmp_path,monkeypatch):
    import io
    content=b'first line\nsecond line\n'
    r,w=os.pipe();os.write(w,content);os.close(w)
    messages=[]
    def fail(*args,**kwargs):raise OSError(errno.ENOSPC,'No space left on device')
    monkeypatch.setattr('builtins.open',fail)
    with os.fdopen(r,'rb') as stream:
        supervisor._pump(stream,str(tmp_path/'stdout.log'),messages.append)
    assert 'No space left on device' in messages[0][1]
    assert 'stdout.log' in messages[0][1]
    assert b''.join(message[2] for message in messages if message[0]=='output')==content


def test_full_state_disk_reports_in_memory_before_reraising(tmp_path,monkeypatch):
    messages=[]
    state=supervisor.State(str(tmp_path),diagnostic=messages.append)
    def fail(*args,**kwargs):raise OSError(errno.ENOSPC,'No space left on device')
    monkeypatch.setattr('builtins.open',fail)
    with pytest.raises(OSError,match='No space left'):
        state.update(state='finished',exit_code=7)
    assert state.fields['exit_code']==7
    assert 'No space left on device' in messages[0][1]
    assert 'state.json' in messages[0][1]


@pytest.mark.parametrize('kind',['log','state'])
def test_waiting_command_receives_full_disk_error_and_program_exit_code(tmp_path,kind):
    import sys
    from ldr import processes
    repo=Path(__file__).parents[1]
    hook=tmp_path/'hook';hook.mkdir()
    (hook/'sitecustomize.py').write_text(f'''import sys,os
if sys.orig_argv[1:4]==['-m','ldr.supervisor','--run']:
 import builtins,errno
 from ldr import supervisor
 original=builtins.open
 def disk_open(path,*args,**kwargs):
  text=os.fspath(path) if not isinstance(path,int) else ''
  frame=sys._getframe(1)
  owner=frame.f_locals.get('self')
  state=getattr(owner,'fields',{{}})
  if ({kind!r}=='log' and text.endswith('stdout.log')) or ({kind!r}=='state' and 'state.json.' in text and state.get('state')=='finished'):
   raise OSError(errno.ENOSPC,'No space left on device',text)
  return original(path,*args,**kwargs)
 builtins.open=disk_open
''')
    (tmp_path/'app.py').write_text("print('unwritten program output',flush=True)\nraise SystemExit(7)\n")
    result=processes.run([sys.executable,'-m','ldr','run','app.py','--timeout=0'],cwd=tmp_path,
        env=dict(os.environ,PYTHONPATH=os.pathsep.join((str(hook),str(repo)))),capture_output=True,text=True)
    assert result.returncode==7,result.stdout+result.stderr
    assert result.stdout.count('unwritten program output')==1
    assert 'No space left on device' in result.stderr
    assert ('stdout.log' if kind=='log' else 'state.json') in result.stderr


def test_waiter_drains_final_status_to_eof_after_supervisor_is_gone(tmp_path,monkeypatch):
    """Winsock delivery can trail the process-exit observation; poll is not EOF."""
    import json
    from types import SimpleNamespace
    from ldr import waiter,machine,processes
    messages=iter([('status',{'state':'finished','exit_code':7})])
    class LateConnection:
        def poll(self): return False
        def recv(self):
            try:return next(messages)
            except StopIteration:raise EOFError
        def close(self):pass
    diagnostics=object.__new__(waiter._Diagnostics)
    diagnostics.connection=LateConnection()
    diagnostics.listener=SimpleNamespace(close=lambda:None)
    diagnostics.token='test only'
    monkeypatch.setattr(waiter,'_Diagnostics',lambda:diagnostics)
    monkeypatch.setattr(waiter,'spawn_detached',lambda *args:processes.subprocess.CompletedProcess([],0,b'{"pid":123}',b''))
    monkeypatch.setattr(waiter,'read_state',lambda *args:{'state':'running','pid':123})
    monkeypatch.setattr(waiter,'_supervisor_alive',lambda *args:False)
    monkeypatch.setattr(machine,'Background',lambda *args:SimpleNamespace(printed=False,ready=lambda:False,print_once=lambda *args:None,finish=lambda *args:None))
    monkeypatch.chdir(tmp_path)
    assert waiter.run(['run','app.py'],str(tmp_path))==7
