"""The comparison walk must not invoke program hooks."""
import datetime as dt
import functools
import hashlib
import pytest
from ldr import fingerprint as fp


def encode(value, native):
    if native:
        from test_native_v2 import reader
        return reader().walk(value)
    out = hashlib.blake2b(digest_size=16)
    walk = fp._Walk(fp.DEFAULT_BUDGET, True)
    walk.encode(value, out)
    return {'digest':out.hexdigest(), 'visited':walk.visited, 'status':'complete', 'partial':walk.partial}


@pytest.mark.parametrize('native', [False, True])
@pytest.mark.parametrize('raises', [False, True])
def test_custom_timezone_is_state_not_a_callback(native, raises):
    class Zone(dt.tzinfo):
        def __init__(self): self.offset=7; self.calls=0
        def utcoffset(self, value):
            self.calls += 1
            if raises: raise RuntimeError('program timezone ran')
            return dt.timedelta(hours=self.offset)
    zone=Zone()
    value=dt.datetime(2026,1,2,tzinfo=zone)
    before=encode(value,native)
    assert zone.calls == 0
    zone.offset=8
    assert encode(value,native)['digest'] != before['digest']
    assert zone.calls == 0


@pytest.mark.parametrize('native', [False, True])
@pytest.mark.parametrize('position', ['dispatch', 'slot-declaration', 'slot-object', 'function-module', 'partial-key', 'dict-key', 'class'])
def test_walk_does_not_run_program_hooks(native, position):
    calls=[]
    class Meta(type):
        def __eq__(self, other): calls.append('meta equality'); return False
        def __hash__(self): calls.append('meta hash'); return type.__hash__(self)
        def __getattribute__(self,name):
            calls.append('meta lookup')
            return type.__getattribute__(self,name)
    class Trap(metaclass=Meta):
        def __getattribute__(self, name): calls.append('lookup'); return object.__getattribute__(self,name)
        def __str__(self): calls.append('str'); return 'trap'
        def __repr__(self): calls.append('repr'); return 'trap'
        def __hash__(self): calls.append('hash'); return 12345
        def __eq__(self, other): calls.append('equality'); return False
        def __lt__(self, other): calls.append('less'); return False
    trap=Trap()
    if position == 'dispatch': value=trap
    elif position in ('slot-declaration', 'slot-object'):
        class Slots: __slots__=('x',)
        Slots.__slots__=[trap] if position == 'slot-declaration' else trap
        value=Slots()
        encode(value,native) # populate and exercise subsequent validation
    elif position == 'function-module':
        def value(): pass
        value.__module__=trap
    elif position == 'partial-key':
        value=functools.partial(pow,2)
        value.keywords[trap]=1;value.keywords['exp']=3
    elif position == 'dict-key': value={trap:1}
    else: value=Trap
    calls.clear()
    encode(value,native)
    encode(value,native)
    assert calls == []


@pytest.mark.parametrize('native',[False,True])
def test_exact_timezone_with_subclassed_offset_does_not_call_properties(native):
    class Offset(dt.timedelta):
        @property
        def days(self): raise AssertionError('user days')
        @property
        def seconds(self): raise AssertionError('user seconds')
        @property
        def microseconds(self): raise AssertionError('user microseconds')
    offset=Offset(hours=2)
    actual=encode(dt.datetime(2026,1,1,tzinfo=dt.timezone(offset)),native)
    expected=encode(dt.datetime(2026,1,1,tzinfo=dt.timezone(dt.timedelta(hours=2))),native)
    assert actual['digest']==expected['digest']
    assert actual['status']==expected['status']=='complete'
