"""A C getset descriptor is not proof that reading it cannot call Python."""
import pytest
from test_walk_no_user_code import encode


@pytest.fixture(scope='module')
def extension():
    import ctypes
    import types
    class Slot(ctypes.Structure):
        _fields_=[('slot',ctypes.c_int),('value',ctypes.c_void_p)]
    class Spec(ctypes.Structure):
        _fields_=[('name',ctypes.c_char_p),('size',ctypes.c_int),('itemsize',ctypes.c_int),('flags',ctypes.c_uint),('slots',ctypes.POINTER(Slot))]
    class GetSet(ctypes.Structure):
        _fields_=[('name',ctypes.c_char_p),('get',ctypes.c_void_p),('set',ctypes.c_void_p),('doc',ctypes.c_char_p),('closure',ctypes.c_void_p)]
    from_spec=ctypes.PYFUNCTYPE(ctypes.py_object,ctypes.POINTER(Spec))(('PyType_FromSpec',ctypes.pythonapi))
    incref=ctypes.PYFUNCTYPE(None,ctypes.py_object)(('Py_IncRef',ctypes.pythonapi))
    retained=[]
    def make(callback):
        @ctypes.PYFUNCTYPE(ctypes.c_void_p,ctypes.py_object,ctypes.c_void_p)
        def getter(value,closure):
            result=callback();incref(ctypes.py_object(result));return id(result)
        entries=(GetSet*2)(GetSet(b'__dict__',ctypes.cast(getter,ctypes.c_void_p),None,None,None),GetSet())
        # Py_tp_getset=73 and Py_tp_new=65 are the stable CPython slot IDs.
        slots=(Slot*3)(Slot(73,ctypes.cast(entries,ctypes.c_void_p)),Slot(65,ctypes.cast(ctypes.pythonapi.PyType_GenericNew,ctypes.c_void_p)),Slot())
        spec=Spec(b'c2_hook.Box',0,0,0,slots)
        kind=from_spec(ctypes.byref(spec))
        retained.append((getter,entries,slots,spec,kind))
        return kind()
    return types.SimpleNamespace(make=make,retained=retained)

@pytest.mark.parametrize('native',[False,True])
def test_c_dict_getter_never_calls_the_program(extension,native):
    calls=[]
    def callback(): calls.append('ran');return {'synthetic state':17}
    value=extension.make(callback)
    import types
    descriptor=type(value).__dict__['__dict__']
    assert type(descriptor) is types.GetSetDescriptorType
    assert descriptor.__get__(value)=={'synthetic state':17}
    assert calls==['ran']
    calls.clear()
    result=encode(value,native)
    assert calls==[]
    assert result['visited']==1
    # The virtual dictionary cannot be read without executing program code.
    assert result['partial']
    from signature_coverage import check
    assert check(value)['missing']==0
    assert calls==[]
