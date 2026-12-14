"""Read an object's state without running any of its code.

Everything here goes through C-level descriptors (``type.__dict__[...]``,
slot ``member_descriptor`` objects, the built-in ``__dict__`` getter) rather
than ``getattr``/``vars``/``repr``/``str``. A user class that defines
``__repr__``, ``__getattr__``, ``__getstate__``, properties, ``__iter__``,
``__len__``, ``__eq__`` or ``__hash__`` therefore cannot run, block or mutate
anything while LDR records it.
"""

from __future__ import annotations
from builtins import id as _object_id

import types
from typing import Any, NamedTuple
from weakref import ref

_TYPE_DICT = type.__dict__["__dict__"].__get__
_TYPE_MRO = type.__dict__["__mro__"].__get__
_TYPE_NAME = type.__dict__["__name__"].__get__
_TYPE_QUALNAME = type.__dict__["__qualname__"].__get__
_TYPE_FLAGS = type.__dict__["__flags__"].__get__
_TYPE_MODULE = type.__dict__["__module__"].__get__
_BASE_EXC_ARGS = BaseException.__dict__["args"].__get__

_BUILTIN_BASES = (dict, list, tuple, set, frozenset)
_ABSENT = object()
UNSET = object()


class Reading(NamedTuple):
    label: str  # class name, for previews
    identity: str  # module + qualified name, for fingerprints
    # (name, value) pairs. ``name`` is None for positional content, such as the
    # items of a list subclass.
    fields: list[tuple[str | None, Any]]
    incomplete: bool = False


def _safe(call, *args, default=""):
    try:
        result = call(*args)
    except Exception:
        return default
    if type(result) is str:
        return result
    return str.__str__(result) if any(owner is str for owner in _TYPE_MRO(type(result))) else default


class _UnsafeNamespace(dict):
    """Exact-string metadata only; other keys make resolution untrusted."""



from contextlib import contextmanager
from threading import local
_inspections = local()


def begin_inspection():
    previous = getattr(_inspections, "current", None)
    _inspections.current = False  # allocate only when a type is inspected
    return previous


def end_inspection(previous):
    _inspections.current = previous


@contextmanager
def inspection():
    """Own type facts for one walk, including nested independent walks."""
    previous = begin_inspection()
    try:
        yield
    finally:
        end_inspection(previous)


def _namespace(cls):
    current = getattr(_inspections, "current", None)
    if current is False:
        current = _inspections.current = ({}, {})
    if current is None:
        return _checked_namespace(cls)
    key = _object_id(cls)
    entry = current[0].get(key)
    if entry is not None:
        return entry[1]
    namespace = _checked_namespace(cls)
    current[0][key] = (cls, namespace)
    return namespace


def _checked_namespace(cls):
    # Own exact keys. A proof about a live mappingproxy becomes stale if
    # another thread inserts a colliding program key after validation.
    namespace = _TYPE_DICT(cls)
    fields = {}
    unsafe = False
    for name, value in namespace.items():
        if type(name) is str:
            fields[name] = value
        else:
            unsafe = True
    return _UnsafeNamespace(fields) if unsafe else fields


def module_name(cls, namespace=None):
    if namespace is None:
        namespace = _namespace(cls)
    value = namespace.get("__module__")
    if type(value) is str:
        return value
    if any(owner is str for owner in _TYPE_MRO(type(value))):
        return str.__str__(value)
    if ("__module__" not in namespace and type(namespace) is not _UnsafeNamespace
            and not (_TYPE_FLAGS(cls) & (1 << 9))):
        return _safe(_TYPE_MODULE, cls)
    return ""


def type_label(cls: type) -> str:
    return _safe(_TYPE_NAME, cls, default="object")


def identity_details(cls: type):
    namespace = _namespace(cls)
    identity = f"{module_name(cls, namespace)}.{_safe(_TYPE_QUALNAME, cls, default=type_label(cls))}"
    return identity, type(namespace) is _UnsafeNamespace


def type_identity(cls: type) -> str:
    return identity_details(cls)[0]


class _Owner(NamedTuple):
    owner: ref
    slots: object
    private_name: str | None
    members: tuple
    dictionary: int
    named_fields: tuple | None


class _Reader(NamedTuple):
    owners: tuple[_Owner, ...]
    names: tuple[str, str, str]
    identity: str
    base: type | None
    named_fields: tuple | None
    exception: bool
    dictionary: int | None
    has_state: bool


# Neither the keys nor the stored descriptors hold classes alive. Use identity
# rather than hashing the class, which could invoke its metaclass.
_readers: dict[int, _Reader] = {}


def _slots(value):
    if value is _ABSENT or type(value) is str:
        return value
    if type(value) is tuple and all(type(name) is str for name in value):
        return value
    if type(value) is tuple or type(value) is list:
        return tuple(name for name in value if type(name) is str)
    return None


def _slot_names(slots):
    if type(slots) is str:
        names = [slots]
    elif type(slots) is tuple:
        names = slots
    else:
        return ()
    return tuple(name for name in names if name not in ("__dict__", "__weakref__"))


def _names(cls):
    label = type_label(cls)
    return label, module_name(cls), _safe(_TYPE_QUALNAME, cls, default=label)


def _named_fields(value):
    return value if type(value) is tuple and all(type(name) is str for name in value) else None


def _discover(cls, mro, names):
    key = _object_id(cls)

    def forget(owner):
        current = _readers.get(key)
        if current is not None and current.owners[0].owner is owner:
            _readers.pop(key, None)

    base = next((base for base in _BUILTIN_BASES if any(base is owner for owner in mro)), None)
    owners = []
    dictionary = None
    named_fields = None
    for index, klass in enumerate(mro):
        namespace = _namespace(klass)
        slots = _slots(namespace.get("__slots__", _ABSENT))
        private_name = None
        members = []
        for name in _slot_names(slots):
            stored = name
            if name.startswith("__") and not name.endswith("__"):
                if private_name is None:
                    private_name = type_label(klass)
                stored = "_" + private_name.lstrip("_") + name
            descriptor = namespace.get(stored)
            members.append((name, stored, _object_id(descriptor), type(descriptor) is types.MemberDescriptorType))
        descriptor = namespace.get("__dict__")
        if dictionary is None and type(descriptor) is types.GetSetDescriptorType:
            dictionary = index
        fields = _named_fields(namespace.get("_fields")) if base is tuple else None
        if named_fields is None:
            named_fields = fields
        owners.append(_Owner(ref(klass, forget) if index == 0 else ref(klass), slots, private_name,
                             tuple(members), _object_id(descriptor), fields))

    _, module, qualified = names
    reader = _Reader(tuple(owners), names, f"{module}.{qualified}", base, named_fields,
                     any(klass is BaseException for klass in mro), dictionary,
                     dictionary is not None or any(owner.slots is not _ABSENT for owner in owners)
                     or len(mro) == 1)
    _readers[key] = reader
    return reader


def _layout(cls):
    current = getattr(_inspections, "current", None)
    if current is False:
        current = _inspections.current = ({}, {})
    if current is None:
        return _validated_layout(cls)
    key = _object_id(cls)
    entry = current[1].get(key)
    if entry is not None:
        return entry[1]
    result = _validated_layout(cls)
    current[1][key] = (cls, result)
    return result


def _validated_layout(cls):
    mro = _TYPE_MRO(cls)
    reader = _readers.get(_object_id(cls))
    names = _names(cls)
    if reader is not None and reader.names == names and len(reader.owners) == len(mro):
        namespaces = []
        for klass, owner in zip(mro, reader.owners):
            namespace = _namespace(klass)
            slots = namespace.get("__slots__", _ABSENT)
            if (owner.owner() is not klass or
                    (slots is not owner.slots and _slots(slots) != owner.slots) or
                    _object_id(namespace.get("__dict__")) != owner.dictionary or
                    (owner.private_name is not None and type_label(klass) != owner.private_name) or
                    (reader.base is tuple and namespace.get("_fields") is not owner.named_fields
                     and _named_fields(namespace.get("_fields")) != owner.named_fields)):
                break
            namespaces.append(namespace)
        else:
            return reader, namespaces
    return _discover(cls, mro, names), tuple(map(_namespace, mro))


# A public C API reads physical storage without dispatching a getset supplied
# by an extension. Own the ctypes callable; do not mutate ctypes.pythonapi's
# shared function object or rely on a CPython object-header layout.
import ctypes as _ctypes
_GENERIC_DICT = _ctypes.PYFUNCTYPE(_ctypes.py_object, _ctypes.py_object, _ctypes.c_void_p)(
    ("PyObject_GenericGetDict", _ctypes.pythonapi))


def _read_dict(value, reader, namespaces, safe=False):
    if reader.dictionary is None:
        return None
    try:
        if safe:
            return _GENERIC_DICT(_ctypes.py_object(value), None)
        descriptor = namespaces[reader.dictionary]["__dict__"]
        if type(descriptor) is types.GetSetDescriptorType:
            state = descriptor.__get__(value)
            return state if type(state) is dict else None
    except Exception:
        return None
    return None


def instance_dict(value: Any) -> dict | None:
    """The instance ``__dict__`` through the built-in getter only, else None."""
    try:
        reader, namespaces = _layout(type(value))
        return _read_dict(value, reader, namespaces)
    except Exception:
        return None


def _builtin_content(value: Any, base: type) -> list[tuple[str | None, Any]]:
    """Items of a builtin-container subclass, read with the base type's methods."""
    if base is dict:
        return [(None, pair) for pair in tuple(dict.items(value))]
    if base is list:
        return [(None, item) for item in tuple(list.__iter__(value))]
    if base is tuple:
        return [(None, item) for item in tuple.__iter__(value)]
    iterator = set.__iter__ if base is set else frozenset.__iter__
    return [(None, item) for item in tuple(iterator(value))]


def read(value: Any, *, include_unset: bool = False, unset_marker: Any = UNSET, extra_slots: set[int] | None = None, safe_dict: bool = False) -> Reading | None:
    """Structural reading of a non-builtin instance, or None if unreadable."""
    cls = type(value)
    try:
        reader, namespaces = _layout(cls)
        fields: list[tuple[str | None, Any]] = []
        added_slots: set[int] = set() if extra_slots is None else extra_slots

        if reader.base is not None:
            content = _builtin_content(value, reader.base)
            names = reader.named_fields
            if names is not None and len(names) == len(content):
                fields = [(name, item) for name, (_, item) in zip(names, content, strict=True)]
            else:
                fields = content

        if reader.exception:
            fields.append(("args", _BASE_EXC_ARGS(value)))

        # Class objects retain the declared-slot reader, including metaclasses.
        real_layout = include_unset and not any(base is type for base in _TYPE_MRO(cls))
        replaced = False
        for owner, namespace in zip(reversed(reader.owners), reversed(namespaces)):
            klass = owner.owner()
            if klass is None:
                return None
            if real_layout and _TYPE_FLAGS(klass) & (1 << 9) and owner.slots is not _ABSENT:
                # Only slots created on this Python heap class. A descriptor
                # copied from a builtin/extension owner is not a Python slot.
                declared = {stored: name for name, stored, _, _ in owner.members}
                prefix = "_" + type_label(klass).lstrip("_") + "__"
                for stored, descriptor in namespace.items():
                    if (stored in ("__dict__", "__weakref__")
                            or type(descriptor) is not types.MemberDescriptorType
                            or descriptor.__objclass__ is not klass):
                        continue
                    name = declared.get(stored)
                    if name is None:
                        name = "__" + stored[len(prefix):] if stored.startswith(prefix) and not stored.endswith("__") else stored
                        added_slots.add(len(fields))
                    try:
                        fields.append((name, descriptor.__get__(value)))
                    except AttributeError:
                        fields.append((name, unset_marker))
            else:
                # Preserve v1 handling for C owners and class objects.
                for name, stored, original, member in owner.members:
                    descriptor = namespace.get(stored)
                    if _object_id(descriptor) != original:
                        replaced = True
                        member = type(descriptor) is types.MemberDescriptorType
                    if member:
                        try:
                            fields.append((name, descriptor.__get__(value)))
                        except AttributeError:
                            continue
        if replaced:
            _discover(cls, _TYPE_MRO(cls), _names(cls))
        state = _read_dict(value, reader, namespaces, safe=safe_dict)
        incomplete = safe_dict and reader.dictionary is not None and state is None
        if safe_dict and not incomplete:
            for namespace in namespaces:
                if type(namespace) is _UnsafeNamespace:
                    incomplete = True
                    break
        if state is not None:
            fields.extend((key, item) for key, item in tuple(state.items()) if type(key) is str)

        if state is None and not reader.has_state and all(index in added_slots for index in range(len(fields))):
            return None
        return Reading(reader.names[0], reader.identity, fields, incomplete)
    except Exception:
        return None
