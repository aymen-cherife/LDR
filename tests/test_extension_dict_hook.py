"""A C getset descriptor is not proof that reading it cannot call Python."""
import importlib.util
from pathlib import Path
import shutil
import sys
import sysconfig
import pytest
from ldr import processes
from ldr import fingerprint as fp
from test_walk_no_user_code import encode


@pytest.fixture(scope='module')
def extension(tmp_path_factory):
    if sys.platform!='linux':
        pytest.skip('C getset callback reproduction uses the Linux compiler/linker')
    compiler=shutil.which('cc')
    assert compiler,'cc is required to reproduce an extension getset callback'
    root=tmp_path_factory.mktemp('extension-dict-hook')
    source=root/'hook.c'
    source.write_text(r'''
#include <Python.h>
typedef struct { PyObject_HEAD PyObject *callback; } Box;
static PyObject *dictionary(PyObject *obj, void *unused) {
 return PyObject_CallNoArgs(((Box *)obj)->callback);
}
static void release(PyObject *obj) {
 PyTypeObject *kind=Py_TYPE(obj);
 Py_XDECREF(((Box *)obj)->callback);
 kind->tp_free(obj); Py_DECREF(kind);
}
static PyGetSetDef getters[]={{"__dict__",dictionary,NULL,NULL,NULL},{NULL}};
static PyType_Slot slots[]={{Py_tp_getset,getters},{Py_tp_dealloc,release},{0,NULL}};
static PyType_Spec spec={"c2_hook.Box",sizeof(Box),0,Py_TPFLAGS_DEFAULT,slots};
static PyObject *make(PyObject *module,PyObject *callback) {
 PyObject *kind=PyObject_GetAttrString(module,"Box");
 if (!kind) return NULL;
 Box *obj=(Box *)((PyTypeObject *)kind)->tp_alloc((PyTypeObject *)kind,0);
 Py_DECREF(kind);
 if (!obj) return NULL;
 obj->callback=Py_NewRef(callback); return (PyObject *)obj;
}
static PyMethodDef methods[]={{"make",make,METH_O,NULL},{NULL}};
static PyModuleDef module={PyModuleDef_HEAD_INIT,"c2_hook",NULL,-1,methods};
PyMODINIT_FUNC PyInit_c2_hook(void) {
 PyObject *m=PyModule_Create(&module); if(!m)return NULL;
 PyObject *kind=PyType_FromSpec(&spec); if(!kind){Py_DECREF(m);return NULL;}
 if(PyModule_AddObject(m,"Box",kind)<0){Py_DECREF(kind);Py_DECREF(m);return NULL;}return m;
}
''')
    output=root/('c2_hook'+sysconfig.get_config_var('EXT_SUFFIX'))
    processes.run([compiler,'-shared','-fPIC','-I'+sysconfig.get_path('include'),str(source),'-o',str(output)],check=True,capture_output=True)
    spec=importlib.util.spec_from_file_location('c2_hook',output)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('native',[False,True])
def test_c_dict_getter_never_calls_the_program(extension,native):
    calls=[]
    def callback(): calls.append('ran');return {'synthetic state':17}
    value=extension.make(callback)
    result=encode(value,native)
    assert calls==[]
    assert result['visited']==1
    # The virtual dictionary cannot be read without executing program code.
    assert result['partial']
    from signature_coverage import check
    assert check(value)['missing']==0
    assert calls==[]
