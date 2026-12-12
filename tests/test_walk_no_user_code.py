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


@pytest.mark.parametrize('native',[False,True])
@pytest.mark.parametrize('collision',['__slots__','__module__','__dict__'])
def test_class_namespace_keys_cannot_run_comparison_hooks(native,collision):
    calls=[]
    class Key(str):
        def __hash__(self): return hash(collision)
        def __eq__(self,other): calls.append('namespace comparison');return str.__eq__(self,other)
    kind=type('Namespace',(),{Key('extra metadata'):17})
    value=kind();value.field=1
    calls.clear()
    before=encode(value,native)
    assert calls==[]
    value.field=2
    assert encode(value,native)['digest']!=before['digest']
    assert calls==[]
    assert before['partial']
    class_result=encode(kind,native)
    assert class_result['partial']
    assert calls==[]
    from signature_coverage import check
    assert check(value)['missing']==0
    assert calls==[]


@pytest.mark.parametrize('native',[False,True])
def test_internal_qualname_string_subclass_never_runs_encode(native):
    calls=[]
    class Text(str):
        def encode(self,*args,**kwargs):calls.append('encode');return str.encode(self,*args,**kwargs)
        def __str__(self):calls.append('str');return str.__str__(self)
        def __format__(self,spec):calls.append('format');return str.__format__(self,spec)
    kind=type('Internal',(),{})
    kind.__module__='ldr.audit'
    kind.__qualname__=Text('Internal')
    value=kind();value.field=1
    calls.clear();result=encode(value,native)
    assert calls==[]
    assert result['visited']==1 and not result['partial']


@pytest.mark.parametrize('native',[False,True])
def test_internal_module_string_subclass_retains_its_payload(native):
    class Text(str): pass
    kind=type('Internal',(),{})
    kind.__module__=Text('ldr.audit')
    value=kind();value.field=1
    before=encode(value,native)
    value.field=2
    after=encode(value,native)
    assert before['visited']==after['visited']==1
    assert before['digest']==after['digest']


@pytest.mark.parametrize('native',[False,True])
@pytest.mark.parametrize('container',[list,tuple])
@pytest.mark.parametrize('raises',[False,True])
def test_bulk_detection_never_hashes_program_types(native,container,raises):
    calls=[]
    class Meta(type):
        def __hash__(cls):
            calls.append('hash')
            if raises:raise RuntimeError('program metaclass hash')
            return type.__hash__(cls)
    class Value(metaclass=Meta):pass
    value=container(Value() for _ in range(40))
    result=encode(value,native)
    assert calls==[]
    assert result['visited']==41 and result['status']=='complete'


@pytest.mark.parametrize('native',[False,True])
@pytest.mark.parametrize('subclass_name',[False,True])
def test_internal_module_lookup_does_not_compare_program_namespace_keys(native,subclass_name):
    import types
    calls=[]
    class Key(str):
        def __hash__(self):return hash('__name__')
        def __eq__(self,other):calls.append('comparison');return str.__eq__(self,other)
    class Name(str):
        def encode(self,*a,**kw):raise AssertionError('name encode ran')
        def __str__(self):raise AssertionError('name str ran')
    value=types.ModuleType('ldr.audit')
    namespace=types.ModuleType.__dict__['__dict__'].__get__(value)
    name=namespace.pop('__name__')
    namespace[Key('other metadata')]=17
    namespace['__name__']=Name(name) if subclass_name else name
    calls.clear()
    result=encode(value,native)
    assert calls==[]
    assert result['visited']==1 and not result['partial']


@pytest.mark.parametrize('native',[False,True])
def test_class_identity_preserves_surrogates(native):
    kind=type('Value',(),{})
    kind.__module__='module\ud800'
    kind.__qualname__='Value\udfff'
    result=encode(kind,native)
    payload='module\ud800.Value\udfff'.encode('utf8','surrogatepass')
    expected=hashlib.blake2b(b'C'+len(payload).to_bytes(8,'little')+payload,digest_size=16).hexdigest()
    assert result['digest']==expected and result['visited']==1


@pytest.mark.parametrize('native',[False,True])
def test_partial_string_subclass_keyword_names_keep_their_payload(native):
    calls=[]
    class Name(str):
        def __hash__(self):calls.append('hash');return str.__hash__(self)
        def __lt__(self,other):calls.append('comparison');return str.__lt__(self,other)
        def encode(self,*a,**k):calls.append('encode');return str.encode(self,*a,**k)
    def value(name):
        part=functools.partial(pow,2)
        part.keywords[Name(name)]=3
        return part
    first=value('exp');second=value('other')
    calls.clear()
    before=encode(first,native);after=encode(second,native)
    assert calls==[]
    assert before['digest']!=after['digest']
    assert before['visited']==after['visited']==5
