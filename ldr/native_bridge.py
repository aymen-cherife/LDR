"""Prototype boundary for nodes the native reader cannot yet encode exactly."""
import functools,decimal,datetime,types,abc,enum,weakref
SPECIAL_TYPES=(functools.partial,types.MethodType,types.FunctionType,types.BuiltinFunctionType,decimal.Decimal,datetime.date,datetime.time,datetime.datetime,datetime.timedelta,type,abc.ABCMeta,range,type(Ellipsis),type(NotImplemented))
from . import redact
from .structure import begin_inspection, end_inspection
ENUM_META=enum.EnumType


class Sink:
    def __init__(self): self.data=bytearray()
    def update(self,data): self.data.extend(data)
    def take(self):
        result=bytes(self.data);self.data.clear();return result


class Fallback:
    def __init__(self,module=None):
        global fp
        from . import fingerprint as fp
        self.walk=fp._Walk(fp.DEFAULT_BUDGET,True)
        self.sink=Sink()
        self.module=module
        self._type_names={}
        self._type_epoch=None
        self._inspecting=False
    def inspect(self):
        if not self._inspecting:
            self._previous_inspection=begin_inspection()
            self._inspecting=True
    def finish_inspection(self):
        if self._inspecting:
            end_inspection(self._previous_inspection)
            self._previous_inspection=None
            self._inspecting=False
    def type_identity(self,kind):
        if self.module is None:
            return fp.type_identity(kind)
        epoch=self.module._type_epoch()
        if epoch!=self._type_epoch:
            self._type_names.clear()
            self._type_epoch=epoch
        key=fp._object_id(kind)
        found=self._type_names.get(key)
        if found is not None and found[0]() is kind:
            return found[1]
        self.module._watch_type(kind)
        # Cross-walk facts must come from a fresh inspection, even when the
        # current walk holds a snapshot taken before a concurrent class edit.
        previous=begin_inspection()
        try:
            identity=fp.type_identity(kind)
        finally:
            end_inspection(previous)
        if self.module._type_epoch()==epoch:
            owner=weakref.ref(self)
            def gone(reference):
                target=owner()
                if target is not None:
                    current=target._type_names.get(key)
                    if current is not None and current[0] is reference:
                        target._type_names.pop(key,None)
            self._type_names[key]=(weakref.ref(kind,gone),identity)
        return identity
    def secret_key(self,value):
        return fp.is_secret_name(value)
    def secret_text(self,value):
        return fp._looks_secret(value)
    def bulk_leaf(self,value,kind):
        before=fp.thread_normalized()
        status='complete';data=b''
        try:
            if kind is int: data=fp._integer(value)
            elif kind is float: data=b'f'+fp._float(value)
            elif kind is bool: data=b'T' if value else b'F'
            else:
                if fp._looks_secret(value): raise fp._Stop(fp.REDACTED)
                encoded=fp.normalize_temp_paths(value).encode('utf8','surrogatepass')
                data=b's'+fp._u64(len(encoded))+encoded
        except fp._Stop as error: status=error.status
        except RecursionError: status=fp.UNKNOWN
        except Exception: status=fp.FAILED
        return data,status,fp.thread_normalized()-before
    def start(self,value,active,visited,partial_ok,max_nodes=None):
        self.inspect()
        self.walk.budget=fp.Budget(max_nodes)
        self.normalized_before=fp.thread_normalized()
        self.walk.active=active;self.walk.visited=visited-1;self.walk.partial_ok=partial_ok
        self.walk.partial=False;self.walk.immutable=True
        try:
            iterator=self.walk._encode(value,self.sink)
            return self.advance(iterator,active,self.walk.visited) if iterator is not None else self.result(None,None,'complete')
        except fp._Stop as exc: return self.result(None,None,exc.status)
        except RecursionError: return self.result(None,None,fp.UNKNOWN)
        except Exception: return self.result(None,None,fp.FAILED)
    def advance(self,iterator,active,visited):
        self.normalized_before=fp.thread_normalized()
        self.walk.active=active;self.walk.visited=visited
        try:
            child=next(iterator)
            value,target=child
            assert target is self.sink, 'fallback yielded an unsupported hash target'
            return self.result(iterator,value,'child')
        except StopIteration: return self.result(None,None,'complete')
        except fp._Stop as exc: return self.result(None,None,exc.status)
        except RecursionError: return self.result(None,None,fp.UNKNOWN)
        except Exception: return self.result(None,None,fp.FAILED)
    def result(self,iterator,child,status):
        return (self.sink.take(),iterator,child,status,self.walk.visited,self.walk.active,self.walk.partial,self.walk.immutable,fp.thread_normalized()-self.normalized_before)


DICT_GETTER=Fallback.__dict__['__dict__']


def _opaque_types():
    """Prove the oracle has no fields for these exact, immutable builtin layouts."""
    import _thread
    from . import structure

    kinds = (
        _thread.RLock, _thread.LockType, types.GeneratorType,
        type(iter([])), type(iter(())), type(iter("")), type(iter("é")),
        type(iter({})), type(iter({}.items())), type(iter({}.values())),
        enumerate, zip, filter, map,
    )
    result = []
    for kind in kinds:
        if not all(owner.__flags__ & (1 << 8) for owner in kind.__mro__):
            continue
        layout, _ = structure._layout(kind)
        if layout.base is None and not layout.has_state and not layout.exception:
            result.append((kind, layout.identity.encode("utf8", "surrogatepass")))
    return result


class Reader:
    def __init__(self,module):
        global fp
        from . import fingerprint as fp
        self.module=module;self.token=None;self.core=None;self.fast_min=None
    def refresh(self):
        token=redact.text_policy()
        if self.core is None or not redact.same_text_policy(self.token) or self.fast_min!=fp.FAST_PATH_MIN:
            self.fallback=Fallback(self.module)
            self.core=self.module.ReaderCore(fp._TMP_PREFIXES,
                [s.encode('utf8','surrogatepass') for s,_ in redact._environment[0]],
                [(s.encode('utf8','surrogatepass'),len(s)>=8) for s in redact._argv_secrets[1]],redact._ALL_MARKERS,self.fallback,SPECIAL_TYPES,ENUM_META,DICT_GETTER,fp.FAST_PATH_MIN,fp._TMP_FOLD,_opaque_types())
            self.token=token
            self.fast_min=fp.FAST_PATH_MIN
    def walk(self,value,budget=None,partial_ok=True):
        self.refresh()
        normalized=fp.thread_normalized()
        try:
            return self.core.walk(value,partial_ok,(budget or fp.DEFAULT_BUDGET).max_nodes)
        finally:
            self.fallback.finish_inspection()
            fp._add_stats(tmp_normalized=normalized-fp.thread_normalized())
    def capture(self,value,budget=None,partial_ok=True):
        self.refresh()
        normalized=fp.thread_normalized()
        try:
            return self.core.capture(value,partial_ok,(budget or fp.DEFAULT_BUDGET).max_nodes)
        finally:
            self.fallback.finish_inspection()
            adjustment=normalized-fp.thread_normalized()
            if adjustment:
                fp._add_stats(tmp_normalized=adjustment)
    def stats(self):
        return self.core.stats()


def python_build():
    import sysconfig
    return 'free-threaded' if sysconfig.get_config_var('Py_GIL_DISABLED') else 'normal'


class Readers:
    """The GIL protects layouts; each recording thread owns its reused walk stack."""
    def __init__(self,module,initial):
        import threading
        self.module=module
        self.local=threading.local()
        self.local.reader=initial
    def capture(self,value,budget=None,partial_ok=True):
        reader=getattr(self.local,'reader',None)
        if reader is None:
            reader=self.local.reader=Reader(self.module)
        if getattr(self.local,'active',False):
            # A fallback may re-enter fingerprinting through a user callback.
            # Its independent value needs an independent borrowed Rust stack.
            return Reader(self.module).capture(value,budget,partial_ok)
        self.local.active=True
        try:
            return reader.capture(value,budget,partial_ok)
        finally:
            self.local.active=False


def select_reader(module=None):
    """A failed import, unsupported build, or failed self-check keeps the oracle."""
    import sys
    if sys.implementation.name!='cpython' or sys.version_info[:2] not in ((3,12),(3,13)):
        return None,'native requires CPython 3.12 or 3.13'
    if python_build()!='normal':
        return None,'native does not support a free-threaded Python build'
    try:
        if module is None:
            import importlib
            module=importlib.import_module('ldr._native')
        if not hasattr(module,'ReaderCore'):
            return None,'native module not built'
        if module.watcher_count()!=1:
            return None,'native type watcher unavailable'
        engine=Reader(module)
        _self_check(engine)
        return Readers(module,engine),None
    except BaseException as error:
        if isinstance(error,(KeyboardInterrupt,SystemExit,GeneratorExit)):
            raise
        from .node import capture_error
        return None, 'native load/self-check failed: ' + capture_error(error)


def _self_check(engine):
    import sys
    if engine.module._identity(engine)!=id(engine):
        raise ValueError('self-check native pointer identity differs')
    frame_values=engine.module._frame_arguments(sys._getframe(),('engine','_missing_frame_argument'))
    if tuple(frame_values)!=('engine',) or frame_values['engine'] is not engine:
        raise ValueError('self-check native frame arguments differ')
    observed=[]
    observer=engine.module._child_audit_filter(lambda event,args: observed.append((event,args)))
    observer('ldr.child_launch_probe',())
    observer('builtins.id',(0,))
    if observed!=[('ldr.child_launch_probe',())]:
        raise ValueError('self-check native child audit filter differs')
    import collections
    import hashlib
    class DictValue: pass
    class SlotValue: __slots__=('present','absent')
    class Both: __slots__=('slot','__dict__')
    class Kind(enum.Enum): ITEM=1
    managed=DictValue();managed.field='value'
    slotted=SlotValue();slotted.present=17
    both=Both();both.slot=8;both.extra=9
    cycle=[];cycle.append(cycle)
    values=[managed,slotted,both,collections.namedtuple('Point','x y')(1,2),
            ValueError('bad',17),Kind.ITEM,'é日本','\ud800',cycle]
    for prefix in fp._TMP_PREFIXES:
        values.extend((prefix+'/native-check', prefix.swapcase()+'/native-check'))
    stats={name:getattr(fp.STATS,name) for name in fp.STATS.__slots__}
    try:
        for value in values:
            # Exercise inline storage first; Python's oracle materializes __dict__.
            actual=engine.capture(value)
            out=hashlib.blake2b(digest_size=fp.DIGEST_BYTES)
            walk=fp._Walk(fp.DEFAULT_BUDGET,True)
            normalized=fp.thread_normalized()
            status='complete'
            try: walk.encode(value,out)
            except fp._Stop as error: status=error.status
            expected={'digest':out.hexdigest(),'visited':walk.visited,'status':status,
                      'partial':walk.partial,'immutable':walk.immutable,
                      'normalized':fp.thread_normalized()-normalized,'over_ceiling':False}
            for field,wanted in expected.items():
                if actual[field]!=wanted:
                    raise ValueError(f'self-check {type(value).__name__}: {field} differs')
    finally:
        for name,value in stats.items(): setattr(fp.STATS,name,value)


def reader_metadata():
    from . import __version__, fingerprint as fp
    reader=fp._native_reader
    name='native' if reader is not None else 'python'
    return {'signature_reader':{'name':name,**({'reason':fp._native_reason} if reader is None else {})},
            'reader_versions':{'ldr':__version__,'native':getattr(reader.module,'__version__',None) if reader is not None else None},
            'python_build':python_build()}
