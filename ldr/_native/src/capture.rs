//! Stateless preparation: no recorder/cache/counter mutation before success.
use blake2::{
    digest::{Update, VariableOutput},
    Blake2bVar,
};
use pyo3::{
    exceptions::PyTypeError,
    ffi,
    prelude::*,
    types::{PyBytes, PyDict, PyList, PyString, PyTuple},
};
use std::borrow::Cow;

fn text<'a, 'py>(py: Python<'py>, value: &'a Bound<'py, PyAny>) -> PyResult<Option<Cow<'a, [u8]>>> {
    if value.is_none() {
        return Ok(None);
    }
    Ok(Some(unsafe { crate::unicode::payload(py, value)? }))
}

fn comparable<'py>(
    py: Python<'py>,
    value: &Bound<'py, PyAny>,
    statuses: &[Cow<'_, [u8]>],
) -> PyResult<bool> {
    Ok(match text(py, value)? {
        None => false,
        Some(token) => {
            !token.is_empty()
                && !statuses
                    .iter()
                    .any(|status| status.as_ref() == token.as_ref())
                && !token.ends_with(b"+")
                && !token.ends_with(b"~")
        }
    })
}

fn part<'py>(
    py: Python<'py>,
    parts: &Bound<'py, PyList>,
    bytes: &mut Vec<u8>,
    role: &Bound<'py, PyString>,
    name: &Bound<'py, PyAny>,
    token: &Bound<'py, PyAny>,
) -> PyResult<()> {
    let name_text = text(py, name)?.unwrap_or(Cow::Borrowed(b"None"));
    let token_text = text(py, token)?.unwrap_or(Cow::Borrowed(b"None"));
    bytes.push(0x1f);
    bytes.extend_from_slice(role.to_str()?.as_bytes());
    bytes.push(0x1e);
    bytes.extend_from_slice(name_text.as_ref());
    bytes.push(0x1e);
    bytes.extend_from_slice(token_text.as_ref());
    parts.append(PyTuple::new(
        py,
        [role.clone().into_any(), name.clone(), token.clone()],
    )?)
}

#[pyfunction]
pub fn prepare_call<'py>(
    py: Python<'py>,
    inputs: &Bound<'py, PyDict>,
    exits: &Bound<'py, PyDict>,
    output: &Bound<'py, PyAny>,
    error: &Bound<'py, PyAny>,
    statuses: &Bound<'py, PyTuple>,
) -> PyResult<(bool, usize, Py<PyList>, Option<Py<PyString>>, Py<PyBytes>)> {
    unsafe {
        if ffi::Py_TYPE(inputs.as_ptr()) != std::ptr::addr_of_mut!(ffi::PyDict_Type)
            || ffi::Py_TYPE(exits.as_ptr()) != std::ptr::addr_of_mut!(ffi::PyDict_Type)
            || ffi::Py_TYPE(statuses.as_ptr()) != std::ptr::addr_of_mut!(ffi::PyTuple_Type)
        {
            return Err(PyTypeError::new_err(
                "call preparation requires exact dictionaries and status tuple",
            ));
        }
    }
    let status_objects: Vec<_> = statuses.iter().collect();
    let status_text: Vec<_> = status_objects
        .iter()
        .map(|v| {
            text(py, v).and_then(|v| v.ok_or_else(|| PyTypeError::new_err("non-string status")))
        })
        .collect::<PyResult<_>>()?;
    let error_text = text(py, error)?;
    let prefix = error_text.as_ref().filter(|v| !v.is_empty()).map(|v| {
        let end = v.iter().position(|byte| *byte == b':').unwrap_or(v.len());
        &v[..end]
    });
    let error_type = if let Some(prefix) = prefix {
        let characters = prefix.iter().filter(|byte| **byte & 0xc0 != 0x80).count();
        let value = unsafe {
            Bound::<PyAny>::from_owned_ptr_or_err(
                py,
                ffi::PyUnicode_Substring(error.as_ptr(), 0, characters as isize),
            )?
        };
        Some(value.downcast_into::<PyString>()?.unbind())
    } else {
        None
    };
    let mut bytes = Vec::new();
    if let Some(prefix) = prefix {
        bytes.extend_from_slice(prefix);
    }
    let parts = PyList::empty(py);
    let mut complete = true;
    let mut redacted = 0;
    for (name, token) in inputs.iter() {
        complete &= comparable(py, &token, &status_text)?;
        redacted += usize::from(text(py, &token)?.as_deref() == Some(b"redacted".as_slice()));
        part(
            py,
            &parts,
            &mut bytes,
            pyo3::intern!(py, "in"),
            &name,
            &token,
        )?;
    }
    for (name, token) in exits.iter() {
        complete &= comparable(py, &token, &status_text)?;
        let previous = inputs.get_item(&name)?;
        let same = match previous.as_ref() {
            Some(previous) => text(py, previous)? == text(py, &token)?,
            None => token.is_none(),
        };
        if !same {
            part(
                py,
                &parts,
                &mut bytes,
                pyo3::intern!(py, "out"),
                &name,
                &token,
            )?;
        }
    }
    redacted += usize::from(text(py, output)?.as_deref() == Some(b"redacted".as_slice()));
    if error.is_none() {
        complete &= comparable(py, output, &status_text)?;
        part(
            py,
            &parts,
            &mut bytes,
            pyo3::intern!(py, "ret"),
            pyo3::intern!(py, "").as_any(),
            output,
        )?;
    }
    let mut hash = Blake2bVar::new(8).unwrap();
    hash.update(&bytes);
    let mut digest = [0; 8];
    hash.finalize_variable(&mut digest).unwrap();
    Ok((
        complete,
        redacted,
        parts.unbind(),
        error_type,
        PyBytes::new(py, &digest).unbind(),
    ))
}
