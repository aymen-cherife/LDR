"""Child coverage fields say what their hooks can actually measure."""
import json
import os
from pathlib import Path
import shutil
import sys
import pytest
from ldr import processes
from ldr.tracer import Recorder


def test_child_counter_contract_names_its_observations():
    counts=Recorder([]).child_processes()
    assert counts['fork_calls']==0
    assert counts['launch_attempts_seen']==0
    assert 'forked_children' not in counts and 'other_launch_attempts' not in counts
    assert 'includes failed forks' in counts['note']
    assert 'a failed fork raises in your program' in counts['note']
    assert 'an earlier audit hook can block a launch before LDR sees it' in counts['note']
    assert 'may be missing' in counts['note']


def test_failed_fork_is_one_fork_call_not_a_child_claim(tmp_path):
    if sys.platform!='linux':
        # LD_PRELOAD is Linux-only. Exercise the same parent notification
        # contract here; real supported fork/spawn paths are tested separately.
        from ldr.tracer import _after_fork_parent
        recorder=Recorder([]);recorder.start()
        try: _after_fork_parent()
        finally: recorder.stop()
        counts=recorder.child_processes()
        assert counts['fork_calls']==1 and counts['launch_attempts_seen']==0
        assert 'includes failed forks' in counts['note']
        return
    compiler=shutil.which('cc')
    assert compiler,'cc is required for the isolated failed-fork reproduction'
    source=tmp_path/'fork.c';binary=tmp_path/'fork.so'
    source.write_text('#include <errno.h>\n#include <unistd.h>\npid_t fork(void){errno=EAGAIN;return -1;}\n')
    processes.run([compiler,'-shared','-fPIC',str(source),'-o',str(binary)],check=True,capture_output=True)
    code='''import json,os
from ldr.tracer import Recorder
r=Recorder([]);r.start()
try:
 try: os.fork()
 except BlockingIOError as error: assert error.errno==11
 else: raise AssertionError('fork unexpectedly succeeded')
finally:r.stop()
print(json.dumps(r.child_processes()))
'''
    result=processes.run([sys.executable,'-c',code],env=dict(os.environ,LD_PRELOAD=str(binary)),capture_output=True,text=True,check=True)
    counts=json.loads(result.stdout)
    assert counts['fork_calls']==1 and counts['launch_attempts_seen']==0
    assert 'includes failed forks' in counts['note']


def test_denied_earlier_audit_hook_is_an_explicit_blind_spot():
    code='''import sys,json
from ldr import processes
def deny(event,args):
 if event=='subprocess.Popen':raise PermissionError('earlier audit hook denied launch')
sys.addaudithook(deny)
from ldr.tracer import Recorder
r=Recorder([]);r.start()
try:
 try:processes.run([sys.executable,'-c','pass'])
 except PermissionError:pass
 else:raise AssertionError('launch was not denied')
finally:r.stop()
print(json.dumps(r.child_processes()))
'''
    result=processes.run([sys.executable,'-c',code],capture_output=True,text=True,check=True)
    counts=json.loads(result.stdout)
    assert counts['fork_calls']==0 and counts['launch_attempts_seen']==0
    assert 'an earlier audit hook can block a launch before LDR sees it' in counts['note']
