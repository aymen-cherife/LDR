//! Native v2 signature reader and stateless per-call signature preparation.
mod capture;
mod frame;
mod layout;
mod policy;
mod reader;
mod unicode;

use blake2::{
    digest::{Update, VariableOutput},
    Blake2bVar,
};
use pyo3::{exceptions::PyTypeError, ffi, prelude::*, types::PyBytes};
use std::collections::HashMap;

/// The alphabet is ASCII, so the initialized output is always valid UTF-8.
fn hex_digest(digest: &[u8; 16]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut output = [0u8; 32];
    for (i, byte) in digest.iter().copied().enumerate() {
        output[2 * i] = HEX[(byte >> 4) as usize];
        output[2 * i + 1] = HEX[(byte & 15) as usize];
    }
    // Only the final returned string allocates; no per-byte formatting strings.
    unsafe { String::from_utf8_unchecked(output.to_vec()) }
}

enum Task {
    Value(*mut ffi::PyObject),
    Leave(usize),
    Sequence(*mut ffi::PyObject, isize, isize, bool),
    Dict(*mut ffi::PyObject, isize),
}

fn length(out: &mut Vec<u8>, n: usize) {
    out.extend_from_slice(&(n as u64).to_le_bytes());
}

#[pyfunction]
fn numeric_walk(
    py: Python<'_>,
    value: &Bound<'_, PyAny>,
) -> PyResult<(Py<PyBytes>, String, usize)> {
    // The root owns the graph and the GIL is held. No callbacks or Python code
    // are invoked, so borrowed child pointers remain valid for the entire pass.
    let mut tasks = vec![Task::Value(value.as_ptr())];
    let mut active = HashMap::new();
    let mut out = Vec::new();
    let mut visited = 0usize;
    unsafe {
        while let Some(task) = tasks.pop() {
            match task {
                Task::Leave(address) => {
                    active.remove(&address);
                }
                Task::Sequence(obj, index, count, tuple) => {
                    if index < count {
                        tasks.push(Task::Sequence(obj, index + 1, count, tuple));
                        let item = if tuple {
                            ffi::PyTuple_GetItem(obj, index)
                        } else {
                            ffi::PyList_GetItem(obj, index)
                        };
                        tasks.push(Task::Value(item));
                    }
                }
                Task::Dict(obj, mut position) => {
                    let mut key = std::ptr::null_mut();
                    let mut item = std::ptr::null_mut();
                    if ffi::PyDict_Next(obj, &mut position, &mut key, &mut item) != 0 {
                        tasks.push(Task::Dict(obj, position));
                        tasks.push(Task::Value(item));
                        tasks.push(Task::Value(key));
                    }
                }
                Task::Value(obj) => {
                    visited += 1;
                    let kind = ffi::Py_TYPE(obj);
                    if obj == ffi::Py_None() {
                        out.push(b'N');
                    } else if kind == std::ptr::addr_of_mut!(ffi::PyBool_Type) {
                        out.push(if obj == ffi::Py_True() { b'T' } else { b'F' });
                    } else if kind == std::ptr::addr_of_mut!(ffi::PyLong_Type) {
                        let number = ffi::PyLong_AsLongLong(obj);
                        if !ffi::PyErr_Occurred().is_null() {
                            return Err(PyErr::fetch(py));
                        }
                        out.push(b'i');
                        out.extend_from_slice(&number.to_le_bytes());
                    } else if kind == std::ptr::addr_of_mut!(ffi::PyFloat_Type) {
                        let number = ffi::PyFloat_AsDouble(obj);
                        let bits = if number.is_nan() {
                            0x7ff8000000000000u64
                        } else {
                            number.to_bits()
                        };
                        out.push(b'f');
                        out.extend_from_slice(&bits.to_le_bytes());
                    } else {
                        let list = kind == std::ptr::addr_of_mut!(ffi::PyList_Type);
                        let tuple = kind == std::ptr::addr_of_mut!(ffi::PyTuple_Type);
                        let dict = kind == std::ptr::addr_of_mut!(ffi::PyDict_Type);
                        if !list && !tuple && !dict {
                            return Err(PyTypeError::new_err(
                                "type outside the standalone numeric/container core",
                            ));
                        }
                        let address = obj as usize;
                        if let Some(depth) = active.get(&address) {
                            out.push(b'@');
                            length(&mut out, active.len() - depth);
                            continue;
                        }
                        active.insert(address, active.len());
                        tasks.push(Task::Leave(address));
                        if dict {
                            out.push(b'd');
                            length(&mut out, ffi::PyDict_Size(obj) as usize);
                            tasks.push(Task::Dict(obj, 0));
                        } else {
                            let count = if tuple {
                                ffi::PyTuple_Size(obj)
                            } else {
                                ffi::PyList_Size(obj)
                            };
                            out.push(if tuple { b't' } else { b'l' });
                            length(&mut out, count as usize);
                            tasks.push(Task::Sequence(obj, 0, count, tuple));
                        }
                    }
                }
            }
        }
    }
    let mut hash = Blake2bVar::new(16).unwrap();
    hash.update(&out);
    let mut digest = [0u8; 16];
    hash.finalize_variable(&mut digest).unwrap();
    let hex = hex_digest(&digest);
    Ok((PyBytes::new(py, &out).unbind(), hex, visited))
}

#[pymodule]
fn _native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    layout::initialize(module.py())?;
    let identity = unsafe { Bound::<PyAny>::from_owned_ptr_or_err(module.py(),
        ffi::PyCFunction_NewEx(std::ptr::addr_of_mut!(IDENTITY_METHOD), module.as_ptr(), module.name()?.as_ptr()))? };
    module.add("_identity", identity)?;
    module.add("__version__", env!("CARGO_PKG_VERSION"))?;
    module.add_function(wrap_pyfunction!(watcher_count, module)?)?;
    module.add_function(wrap_pyfunction!(_child_audit_filter, module)?)?;
    module.add_function(wrap_pyfunction!(_type_epoch, module)?)?;
    module.add_function(wrap_pyfunction!(_watch_type, module)?)?;
    module.add_function(wrap_pyfunction!(_test_panic, module)?)?;
    module.add_class::<reader::ReaderCore>()?;
    module.add_function(wrap_pyfunction!(capture::prepare_call, module)?)?;
    module.add_function(wrap_pyfunction!(frame::_frame_arguments, module)?)?;
    module.add_function(wrap_pyfunction!(numeric_walk, module)?)?;
    module.add_function(wrap_pyfunction!(unicode::unicode_payload, module)?)?;
    Ok(())
}

#[pyfunction]
fn watcher_count() -> i32 {
    layout::watcher_count()
}

#[pyfunction]
fn _test_panic() {
    panic!("injected native panic");
}

#[pyfunction]
fn _type_epoch() -> u64 {
    layout::type_epoch()
}

#[pyfunction]
fn _watch_type(py: Python<'_>, kind: &Bound<'_, PyAny>) -> PyResult<()> {
    unsafe { layout::watch_type(py, kind.as_ptr()) }
}

// A native audit callable keeps irrelevant events out of Python entirely.
// CPython owns strong references to its bound observer and module name.
unsafe extern "C" fn child_audit_dispatch(
    observer: *mut ffi::PyObject,
    args: *mut ffi::PyObject,
) -> *mut ffi::PyObject {
    if ffi::PyTuple_Size(args) != 2 {
        ffi::PyErr_SetString(ffi::PyExc_TypeError, c"audit observer needs event and arguments".as_ptr());
        return std::ptr::null_mut();
    }
    let event = ffi::PyTuple_GetItem(args, 0);
    let payload = ffi::PyTuple_GetItem(args, 1);
    if ffi::PyUnicode_Check(event) == 0 || ffi::PyTuple_Check(payload) == 0 {
        ffi::PyErr_SetString(ffi::PyExc_TypeError, c"audit event must be str and arguments must be tuple".as_ptr());
        return std::ptr::null_mut();
    }
    let n = ffi::PyUnicode_GetLength(event);
    // Compare Unicode directly: surrogate event names remain harmless, and no
    // UTF-8 buffer or Python encoding operation is needed.
    let relevant = [c"ldr.child_launch_probe", c"subprocess.Popen", c"os.posix_spawn",
                    c"_winapi.CreateProcess", c"_posixsubprocess.fork_exec"]
        .iter().any(|name| n as usize == name.to_bytes().len()
            && ffi::PyUnicode_CompareWithASCIIString(event, name.as_ptr()) == 0);
    if relevant {
        let result = ffi::PyObject_CallObject(observer, args);
        if result.is_null() { return result; }
        ffi::Py_DECREF(result);
    }
    ffi::Py_INCREF(ffi::Py_None());
    ffi::Py_None()
}

// This immutable definition outlives every callable created from it. CPython
// requires a mutable pointer here but never modifies the definition.
static mut CHILD_AUDIT_METHOD: ffi::PyMethodDef = ffi::PyMethodDef {
    ml_name: c"_child_audit_dispatch".as_ptr(),
    ml_meth: ffi::PyMethodDefPointer { PyCFunction: child_audit_dispatch },
    ml_flags: ffi::METH_VARARGS,
    ml_doc: c"Filter child launch audit events before entering Python.".as_ptr(),
};

#[pyfunction]
fn _child_audit_filter<'py>(py: Python<'py>, observer: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    if !observer.is_callable() { return Err(PyTypeError::new_err("observer must be callable")); }
    let module = pyo3::types::PyString::new(py, "ldr._native");
    unsafe {
        Bound::from_owned_ptr_or_err(py, ffi::PyCFunction_NewEx(
            std::ptr::addr_of_mut!(CHILD_AUDIT_METHOD), observer.as_ptr(), module.as_ptr()))
    }
}

// LDR already uses borrowed pointers for native graph identity. This exposes
// the same operation to its Python bookkeeping, not a replacement for id().
unsafe extern "C" fn object_identity(_: *mut ffi::PyObject, value: *mut ffi::PyObject) -> *mut ffi::PyObject {
    ffi::PyLong_FromVoidPtr(value.cast())
}
static mut IDENTITY_METHOD: ffi::PyMethodDef = ffi::PyMethodDef {
    ml_name: c"_identity".as_ptr(),
    ml_meth: ffi::PyMethodDefPointer { PyCFunction: object_identity },
    ml_flags: ffi::METH_O,
    ml_doc: c"Internal graph pointer identity without a Python id operation.".as_ptr(),
};
