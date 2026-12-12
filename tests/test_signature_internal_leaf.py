import importlib
import types
import pytest
from ldr import fingerprint as fp
from test_walk_no_user_code import encode


@pytest.mark.parametrize('native',[False,True])
def test_internal_instance_is_a_stable_single_named_node(native):
    class Internal: pass
    Internal.__module__='ldr.tracer'
    value=Internal(); value.lock=object();value.data=list(range(50))
    before=encode(value,native)
    value.extra={'internal change':[1,2,3]};value.lock=None
    after=encode(value,native)
    assert before['digest']==after['digest']
    assert before['visited']==after['visited']==1
    assert before['status']==after['status']=='complete'


@pytest.mark.parametrize('native',[False,True])
def test_internal_module_is_a_named_leaf(native):
    module=types.ModuleType('ldr.example')
    module.data=[1,2]
    before=encode(module,native)
    module.data.append(3)
    after=encode(module,native)
    assert before['digest']==after['digest']
    assert before['visited']==after['visited']==1
    assert before['status']==after['status']=='complete'


@pytest.mark.parametrize('native',[False,True])
def test_package_prefix_does_not_hide_user_objects(native):
    class User: pass
    User.__module__='ldr_user'
    value=User();value.field=1
    before=encode(value,native)
    value.field=2
    assert encode(value,native)['digest']!=before['digest']


def test_real_native_objects_have_their_package_identity():
    from test_native_v2 import reader
    engine=reader();engine.refresh()
    assert type(engine.core).__module__=='ldr._native'
    expected=fp._Walk(fp.DEFAULT_BUDGET,True)
    import hashlib
    output=hashlib.blake2b(digest_size=16)
    expected.encode(engine.core,output)
    assert expected.visited==1 and not expected.partial
    actual=engine.walk(engine.core)
    assert actual['visited']==1 and not actual['partial']
    assert actual['digest']==output.hexdigest()
