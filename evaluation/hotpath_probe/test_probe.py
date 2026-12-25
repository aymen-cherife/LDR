import os
from ldr import processes
import sys
from pathlib import Path
import pytest


def test_exclusive_nested_timers(monkeypatch):
    sys.path.insert(0, str(Path(__file__).parent))
    import timers
    ticks = iter([0, 10, 30, 50])
    clock = timers.Exclusive(lambda: next(ticks))
    with clock.measure('parent'):
        with clock.measure('child'):
            pass
    assert clock.rows['child'] == [1, 20]
    assert clock.rows['parent'] == [1, 30]


def test_off_does_not_import_or_patch_ldr():
    root = Path(__file__).resolve().parent
    env = dict(os.environ, PYTHONPATH=str(root))
    env.pop('LDR_HOTPATH_OUT', None)
    result = processes.run([sys.executable, '-c', 'import sys; print("ldr.tracer" in sys.modules)'],
                            env=env, capture_output=True, text=True, check=True)
    assert result.stdout.strip() == 'False'


def test_machine_check_finishes_before_recording(tmp_path, monkeypatch):
    import json
    import runpy
    from types import SimpleNamespace
    from evaluation import overhead

    root = tmp_path / 'rich'
    (root / '.ldr' / 'latest').mkdir(parents=True)
    (root / '.ldr' / 'latest/result.json').write_text(json.dumps({
        'status': {'timing': {'execution_seconds': 1}, 'recorded_nodes': 1},
    }))
    monkeypatch.setitem(sys.modules, 'overhead', overhead)
    monkeypatch.setattr(overhead, 'build', lambda *_: (
        root, [], [sys.executable, '-m', 'ldr', 'run', 'tests/test_text.py', '--'],
    ))
    monkeypatch.setattr(overhead, 'environment', lambda *_: {'PYTHONPATH': ''})
    monkeypatch.setattr(overhead, 'clean', lambda *_: None)
    monkeypatch.setattr(sys, 'argv', ['run_probe.py', 'P', 'native', str(tmp_path / 'out')])
    completed = []

    def run(command, **kwargs):
        if command[-1] == 'check_machine':
            completed.append('machine')
        else:
            assert completed == ['machine'], 'machine check still running when recording starts'
            completed.append('recording')
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(processes, 'run', run)
    monkeypatch.setattr(processes, 'Popen', lambda *a, **k: SimpleNamespace())
    runpy.run_path(str(Path(__file__).with_name('run_probe.py')))
    assert completed == ['machine', 'recording']


@pytest.mark.parametrize('depth', [1, 2])
def test_condition_release_is_not_counted_as_lock_hold(tmp_path, depth):
    import textwrap
    probe = Path(__file__).with_name('sitecustomize.py').resolve()
    script = f'''import runpy
from contextlib import ExitStack
space=runpy.run_path({str(probe)!r})
kind=space['TimedLock']
clock=kind.__init__.__globals__['clock']
ticks=[0]
clock.clock=lambda:ticks[0]
lock=kind()
with ExitStack() as held:
 for _ in range({depth}): held.enter_context(lock)
 ticks[0]+=1
 state=lock._release_save()
 ticks[0]+=100
 lock._acquire_restore(state)
 ticks[0]+=2
assert clock.rows['recording.lock.hold'][1]==3,clock.rows
'''
    env = dict(os.environ, LDR_RUN_CHILD='1', LDR_HOTPATH_OUT=str(tmp_path),
               PYTHONPATH=str(probe.parent))
    result = processes.run([sys.executable, '-c', textwrap.dedent(script)],
                           env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_supervisor_probe_times_size_inserts_separately(tmp_path):
    probe = Path(__file__).with_name('sitecustomize.py').resolve()
    script = f'''import sys,runpy,sqlite3
sys.orig_argv=['python','-m','ldr.supervisor','--run']
space=runpy.run_path({str(probe)!r})
with sqlite3.connect(':memory:') as connection:
 connection.execute('CREATE TABLE value_sizes (nodes INTEGER)')
 connection.executemany('INSERT INTO value_sizes VALUES (?)',[(1,),(2,)])
assert space['clock'].rows['supervisor.insert.value_sizes'][0]==1
'''
    env = dict(os.environ, LDR_HOTPATH_OUT=str(tmp_path), PYTHONPATH=str(probe.parent))
    env.pop('LDR_RUN_CHILD', None)
    result = processes.run([sys.executable, '-c', script], env=env,
                           capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_probe_times_timing_dictionary_materialization(tmp_path):
    probe = Path(__file__).with_name('sitecustomize.py').resolve()
    script = f'''import runpy
space=runpy.run_path({str(probe)!r})
from ldr.timing import CallTiming
value=CallTiming(0)
value.resume(0,None)
value.pause(100)
assert value.snapshot(100,complete=True)['complete'] is True
assert space['clock'].rows['recording.timing.snapshot'][0]==1
'''
    env = dict(os.environ, LDR_RUN_CHILD='1', LDR_HOTPATH_OUT=str(tmp_path),
               PYTHONPATH=str(probe.parent))
    result = processes.run([sys.executable, '-c', script], env=env,
                           capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_probe_times_stack_push_without_wrapping_a_callback(tmp_path):
    probe = Path(__file__).with_name('sitecustomize.py').resolve()
    script = f'''import runpy
space=runpy.run_path({str(probe)!r})
from ldr import tracer
from ldr.node import Node
frame=object()
entry=Node(name='recorded')
entry.__dict__['_fid']=id(frame)
tracer._push_stack(entry,'address',())
assert tracer.Recorder([])._matching_stack(frame)==((),entry,None)
assert space['clock'].rows['recording.stack.push'][0]==1
tracer._stack.set(())
'''
    env = dict(os.environ, LDR_RUN_CHILD='1', LDR_HOTPATH_OUT=str(tmp_path),
               PYTHONPATH=str(probe.parent))
    result = processes.run([sys.executable, '-c', script], env=env,
                           capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_stream_start_lock_body_is_separate_from_other_lock_bodies(tmp_path):
    probe=Path(__file__).with_name('sitecustomize.py').resolve()
    script=f'''import runpy
from types import SimpleNamespace
space=runpy.run_path({str(probe)!r})
from ldr.call_stream import CallStream
store=SimpleNamespace(reference_run=None,capture_boundaries=False,capture_lines=False,remote=False)
stream=CallStream(store,'main')
stream.start(SimpleNamespace(f_back=None),1,'function',{{}},None,detail=False)
assert space['clock'].rows['recording.start.lock.hold'][0]==1
assert space['clock'].rows.get('recording.lock.hold',[0])[0]==0
with stream.lock: pass
assert space['clock'].rows['recording.lock.hold'][0]==1
'''
    env=dict(os.environ,LDR_RUN_CHILD='1',LDR_HOTPATH_OUT=str(tmp_path),PYTHONPATH=str(probe.parent))
    result=processes.run([sys.executable,'-c',script],env=env,capture_output=True,text=True)
    assert result.returncode==0,result.stderr


def test_cost_and_size_publication_lock_bodies_are_partitioned(tmp_path):
    probe=Path(__file__).with_name('sitecustomize.py').resolve()
    script=f'''import runpy
from types import SimpleNamespace
space=runpy.run_path({str(probe)!r})
from ldr import call_stream as cs
exec("def add_cost(self, function, nodes):\\n with self.lock: self.cost[function]=self.cost.get(function,0)+nodes\\ndef add_sizes(self, ordinal, rows):\\n with self.lock: self.sizes.extend((ordinal,*row) for row in rows)\\n",vars(cs))
cs.CallStream.add_cost=cs.add_cost
cs.CallStream.add_sizes=cs.add_sizes
space['wrap'](cs.CallStream,'add_cost','CallStream.add_cost')
space['wrap'](cs.CallStream,'add_sizes','CallStream.add_sizes')
store=SimpleNamespace(reference_run=None,capture_boundaries=False,capture_lines=False,remote=False)
stream=cs.CallStream(store,'main')
stream.add_cost('fn',1)
stream.add_sizes(1,[('exit','return','','int',1)])
assert space['clock'].rows['recording.cost.lock.hold'][0]==1
assert space['clock'].rows['recording.sizes.lock.hold'][0]==1
assert space['clock'].rows.get('recording.lock.hold',[0])[0]==0
'''
    env=dict(os.environ,LDR_RUN_CHILD='1',LDR_HOTPATH_OUT=str(tmp_path),PYTHONPATH=str(probe.parent))
    result=processes.run([sys.executable,'-c',script],env=env,capture_output=True,text=True)
    assert result.returncode==0,result.stderr


def test_lock_attribution_does_not_materialize_python_frames(tmp_path):
    probe=Path(__file__).with_name('sitecustomize.py').resolve()
    script=f'''import runpy,sys
space=runpy.run_path({str(probe)!r})
lock=space['TimedLock']()
original=sys._getframe
seen=[]
def inspect(depth=0):
 caller=original(1)
 if caller.f_code.co_name=='acquire' and caller.f_code.co_filename=={str(probe)!r}: seen.append(True)
 return original(depth+1)
sys._getframe=inspect
try:
 with lock: pass
finally: sys._getframe=original
assert not seen,seen
'''
    env=dict(os.environ,LDR_RUN_CHILD='1',LDR_HOTPATH_OUT=str(tmp_path),PYTHONPATH=str(probe.parent))
    result=processes.run([sys.executable,'-c',script],env=env,capture_output=True,text=True)
    assert result.returncode==0,result.stderr


@pytest.mark.parametrize('supervisor', [False, True])
def test_probe_times_root_comparison_in_its_own_process(tmp_path, supervisor):
    probe = Path(__file__).with_name('sitecustomize.py').resolve()
    setup = "sys.orig_argv=['python','-m','ldr.supervisor','--run']" if supervisor else ''
    call = "Comparison(Previous('old',{}),{},None).record([(1,'address',None,'f',None,[],None,b'x','same')])" if supervisor else "Previous('old',{},roots={'root'}).covers('root/child')"
    label = 'supervisor.Comparison.record' if supervisor else 'recording.Previous.covers'
    script = f"import sys,runpy\n{setup}\nspace=runpy.run_path({str(probe)!r})\nfrom ldr.previous import Previous,Comparison\n{call}\nassert space['clock'].rows[{label!r}][0]==1\n"
    env = dict(os.environ, LDR_HOTPATH_OUT=str(tmp_path), PYTHONPATH=str(probe.parent))
    if supervisor: env.pop('LDR_RUN_CHILD', None)
    else: env['LDR_RUN_CHILD']='1'
    result = processes.run([sys.executable,'-c',script],env=env,capture_output=True,text=True)
    assert result.returncode == 0, result.stderr
