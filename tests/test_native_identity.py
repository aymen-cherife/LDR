"""Internal pointer identities match id without replacing user id or audit hooks."""
import os,sys,json
from ldr import processes
from test_native_v2 import native


def test_native_identity_is_exact_and_does_not_call_object_hooks():
    module = native()
    class Value:
        def __hash__(self): raise AssertionError('hash')
        def __getattribute__(self, name): raise AssertionError('getattribute')
    values = [None, True, 1, 'é', [], {}, Value(), Value]
    assert [module._identity(x) for x in values] == [id(x) for x in values]


def test_user_id_audit_events_remain_visible():
    native()
    code = '''import sys,json
from ldr import _native
value=object()
events=[]
def observe(event,args):
 if event=='builtins.id':events.append(args[0])
sys.addaudithook(observe)
internal=_native._identity(value)
assert events==[]
external=id(value)
assert events==[external] and internal==external
print('identity audit contract passed')
'''
    result=processes.run([sys.executable,'-c',code],capture_output=True,text=True,check=True)
    assert 'identity audit contract passed' in result.stdout
