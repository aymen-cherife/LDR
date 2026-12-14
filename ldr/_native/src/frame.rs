//! Read argument references without materializing f_locals. CPython 3.12/3.13 only.
use pyo3::{exceptions::{PyNameError, PyTypeError}, ffi, prelude::*, types::{PyDict, PyTuple}};

extern "C" {
    // Public since CPython 3.12; not declared by pyo3-ffi 0.23.
    fn PyFrame_GetVar(frame: *mut ffi::PyFrameObject, name: *mut ffi::PyObject) -> *mut ffi::PyObject;
}

#[pyfunction]
pub fn _frame_arguments<'py>(py: Python<'py>, frame: &Bound<'py, PyAny>, names: &Bound<'py, PyTuple>) -> PyResult<Bound<'py, PyDict>> {
    unsafe {
        if ffi::PyFrame_Check(frame.as_ptr()) == 0 {
            return Err(PyTypeError::new_err("argument source must be a frame"));
        }
        let values = PyDict::new(py);
        for name in names.iter() {
            if ffi::Py_TYPE(name.as_ptr()) != std::ptr::addr_of_mut!(ffi::PyUnicode_Type) {
                return Err(PyTypeError::new_err("argument names must be exact strings"));
            }
            let pointer = PyFrame_GetVar(frame.as_ptr().cast(), name.as_ptr());
            if pointer.is_null() {
                let error = PyErr::fetch(py);
                if error.is_instance_of::<PyNameError>(py) { continue; }
                return Err(error);
            }
            // GetVar unwraps cells and returns a new reference. The snapshot
            // keeps all argument values alive before any later walk/delegation.
            let value = Bound::<PyAny>::from_owned_ptr(py, pointer);
            values.set_item(name, value)?;
        }
        Ok(values)
    }
}
