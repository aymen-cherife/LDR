"""Value fingerprints: a stable digest of the *full* value, never of its preview.

A fingerprint is computed from the value itself, in every mode, by walking
built-in containers structurally. It never calls user code, so it cannot
mutate, block or do work the way ``repr`` can.

A result is either a hex digest or one of the status words below. Only digests
can be compared for equality; any other status means "not compared" or
"unknown", never "equal".
"""

from __future__ import annotations
from builtins import id as _object_id

import abc
import datetime
import zoneinfo
import decimal
import functools
import hashlib
import math
import types
from dataclasses import dataclass
import os
import re
import sys
import struct
import tempfile
import threading
from contextvars import ContextVar
from typing import Any

from .redact import contains_secret, is_secret_name as _policy_secret_name, same_text_policy, text_policy
from .structure import read, type_identity, type_label, _TYPE_MRO, module_name, _TYPE_QUALNAME, identity_details

UNSUPPORTED = "unsupported"  # a type we do not read structurally (yet)
UNKNOWN = "unknown"  # budget exhausted: we cannot say equal or different
REDACTED = "redacted"  # a secret: no value and no hash is ever kept
FAILED = "failed"  # reading the value raised

STATUSES = (UNSUPPORTED, UNKNOWN, REDACTED, FAILED)

DIGEST_BYTES = 16
SIGNATURE_VERSION = 3


def is_secret_name(value):
    # isinstance can read a program object's __class__. Regexes need only the
    # builtin string payload, not a subclass's methods.
    kind = type(value)
    if kind is str:
        return _policy_secret_name(value)
    if any(owner is str for owner in _TYPE_MRO(kind)):
        return _policy_secret_name(str.__str__(value))
    return False


def _internal_leaf(value):
    kind = type(value)
    if kind is types.ModuleType:
        namespace = types.ModuleType.__dict__["__dict__"].__get__(value)
        name = next((item for key,item in dict.items(namespace)
                     if type(key) is str and key == "__name__"), None)
        if any(owner is str for owner in _TYPE_MRO(type(name))):
            name = str.__str__(name)
            if name == "ldr" or name.startswith("ldr."):
                return b"V", name
        return None
    module = module_name(kind)
    if type(module) is str and (module == "ldr" or module.startswith("ldr.")):
        name = _TYPE_QUALNAME(kind)
        return b"L", str.__str__(name)
    return None


def _custom_zone(value):
    zone = value.tzinfo
    return zone is not None and type(zone) is not datetime.timezone and type(zone) is not zoneinfo.ZoneInfo


def _u64(number: int) -> bytes:
    return struct.pack("<Q", number)


def _integer(value: int) -> bytes:
    if -(1 << 63) <= value < (1 << 63):
        return b"i" + struct.pack("<q", value)
    length = ((value if value >= 0 else ~value).bit_length() + 8) // 8
    return b"I" + _u64(length) + value.to_bytes(length, "little", signed=True)


def _float(value: float) -> bytes:
    return struct.pack("<Q", 0x7ff8000000000000) if math.isnan(value) else struct.pack("<d", value)


def _offset(value) -> bytes:
    offset = value.utcoffset()
    if offset is None:
        return b"n"
    fields = datetime.timedelta.__dict__
    days = fields['days'].__get__(offset)
    seconds = fields['seconds'].__get__(offset)
    micros = fields['microseconds'].__get__(offset)
    microseconds = (days * 86400 + seconds) * 1_000_000 + micros
    return b"z" + struct.pack("<q", microseconds)


def _date(value) -> bytes:
    return struct.pack("<HBB", value.year, value.month, value.day)


def _time(value) -> bytes:
    return struct.pack("<BBBI", value.hour, value.minute, value.second, value.microsecond) + _offset(value)


@dataclass(frozen=True)
class Budget:
    """Per-value limits. Past one of them the result is ``unknown``.

    Deliberately no time budget: a wall-clock limit would make the same value
    ``complete`` in one run and ``unknown`` in the next, depending on machine
    load, and fake a difference. Only the comparison walk can use a node ceiling.
    """

    max_nodes: int | None = None


DEFAULT_BUDGET = Budget()

# The node ceiling of default mode (close-list item 4). A value that needs more nodes than
# this is not walked in full: it gets a cheap sketch instead (type, size, top-level parts),
# marked with SKETCH_MARK. None means no ceiling (--full= and --deep=), and a function
# named by --uncap runs with the ceiling lifted. TO MEASURE: the default is a placeholder.
DEFAULT_WALK_CEILING = 20_000
_ceiling: Budget | None = None
_lifted = ContextVar("ldr_walk_lifted", default=0)


def configure(ceiling: int | None) -> None:
    """Set the node ceiling for this process; None or 0 removes it."""
    global _ceiling
    _ceiling = Budget(max_nodes=ceiling) if ceiling else None


class lifted:
    """``with lifted():`` computes fingerprints without the node ceiling."""

    def __enter__(self):
        _lifted.set(_lifted.get() + 1)

    def __exit__(self, *exc):
        _lifted.set(_lifted.get() - 1)


def _effective() -> Budget:
    return _ceiling if _ceiling is not None and not _lifted.get() else DEFAULT_BUDGET


class _Stop(Exception):
    def __init__(self, status: str):
        self.status = status


# Native callbacks may touch the shared accounting and caches before a native
# walk fails. Record only actual changes; do no cache or stats snapshot on the
# successful path. Transactions are thread-local and may be nested.
_undo_local = threading.local()
_MISSING = object()


def _undo_stack():
    return getattr(_undo_local, "stack", ())


class _JournalDict(dict):
    def _record(self, key):
        stack = _undo_stack()
        if not stack:
            return
        if key in self:
            found = False
            successor = _MISSING
            for item in self:
                if found:
                    successor = item
                    break
                if item == key:
                    found = True
            stack[-1].append(("dict", self, key, dict.__getitem__(self, key), successor))
        else:
            stack[-1].append(("dict", self, key, _MISSING, _MISSING))

    def __setitem__(self, key, value):
        self._record(key)
        dict.__setitem__(self, key, value)

    def __delitem__(self, key):
        self._record(key)
        dict.__delitem__(self, key)

    def pop(self, key, *default):
        if key in self:
            value = dict.__getitem__(self, key)
            self.__delitem__(key)
            return value
        if default:
            return default[0]
        raise KeyError(key)

    def popitem(self):
        if not self:
            raise KeyError("popitem(): dictionary is empty")
        key = next(reversed(self))
        return key, self.pop(key)

    def clear(self):
        if _undo_stack():
            for key in list(self):
                self.__delitem__(key)
        else:
            dict.clear(self)

    def update(self, *args, **kwargs):
        for key, value in dict(*args, **kwargs).items():
            self[key] = value

    def setdefault(self, key, default=None):
        if key not in self:
            self[key] = default
        return self[key]


def _undo_changes(changes):
    # Rebuild order only after a failure, never on a successful walk.
    for change in reversed(changes):
        if change[0] == "stat_delta":
            _add_stats(**{change[1]: -change[2]})
            continue
        if change[0] == "stat":
            object.__setattr__(STATS, change[1], change[2])
            continue
        _, cache, key, old, successor = change
        if old is _MISSING:
            dict.pop(cache, key, None)
        elif key in cache:
            dict.__setitem__(cache, key, old)
        elif successor is _MISSING or successor not in cache:
            dict.__setitem__(cache, key, old)
        else:
            current = list(dict.items(cache))
            dict.clear(cache)
            for existing, value in current:
                if existing == successor:
                    dict.__setitem__(cache, key, old)
                dict.__setitem__(cache, existing, value)


# Remembered answers for small immutable values, in memory only. Each cache is
# bounded and is emptied whenever the redaction inputs (environment or argv
# secrets) change, so a remembered answer is always the answer the uncached path
# would give now.
CACHE = True
CACHE_LIMIT = 65_536
SHORT_TEXT = 256
_value_cache: dict = _JournalDict()
_cache_policy = None


def _current_caches():
    global _cache_policy
    if _cache_policy is None or not same_text_policy(_cache_policy):
        _value_cache.clear()
        _identity_cache.clear()
        _cache_policy = text_policy()


def _looks_secret(text: str) -> bool:
    return contains_secret(text)


def _scalar_key(value):
    """A key that separates every value the walk separates: type plus value.

    Floats are keyed by their bytes, so 0.0 and -0.0 differ and NaN equals
    itself. ``True`` and ``1`` differ because the type is part of the key.
    """
    kind = type(value)
    if kind is int:
        return (int, value) if -(1 << 63) <= value < (1 << 63) else None
    if kind is bool or value is None:
        return (kind, value)
    if kind is float:
        return (float, struct.pack("<d", value))
    if kind is str:
        return (str, value) if len(value) <= SHORT_TEXT else None
    return None


def _cache_key(value):
    if type(value) is tuple:
        if len(value) > 8:
            return None
        keys = []
        for item in value:
            key = _scalar_key(item)
            if key is None:
                return None
            keys.append(key)
        return (tuple, tuple(keys))
    return _scalar_key(value)


def is_digest(token: str | None) -> bool:
    return bool(token) and token not in STATUSES


_stats_local = threading.local()
_stats_lock = threading.RLock()


_ADDITIVE_STATS = ("nodes", "walks", "tmp_normalized")
_STAT_FIELDS = ("nodes", "tmp_normalized", "last_visited", "walks", "walked", "walked_type")


class _Accounting:
    _rollback_native = False
    __slots__ = ("deltas", "fields", "normalized")

    def __enter__(self):
        self.deltas = None
        self.fields = None
        self.normalized = getattr(_stats_local, "normalized", 0)
        stack = getattr(_stats_local, "accounts", None)
        if stack is None:
            stack = _stats_local.accounts = []
        stack.append(self)
        return self

    def __exit__(self, kind, error, traceback):
        stack = _stats_local.accounts
        assert stack.pop() is self
        if kind is not None and self._rollback_native and _native_failure_kind(kind):
            _stats_local.normalized = self.normalized
            return False
        if not self.deltas and not self.fields:
            return False
        if stack:
            parent = stack[-1]
            if self.deltas:
                if parent.deltas is None:
                    parent.deltas = self.deltas.copy()
                else:
                    for name, delta in self.deltas.items():
                        parent.deltas[name] = parent.deltas.get(name, 0) + delta
            if self.fields:
                if parent.fields is None:
                    parent.fields = self.fields.copy()
                else:
                    parent.fields.update(self.fields)
        else:
            with _stats_lock:
                if self.deltas:
                    for name, delta in self.deltas.items():
                        object.__setattr__(STATS, name, object.__getattribute__(STATS, name) + delta)
                if self.fields:
                    for name, value in self.fields.items():
                        object.__setattr__(STATS, name, value)
        return False


class _NativeAccounting(_Accounting):
    __slots__ = ()
    _rollback_native = True


class _Stats:
    """Additive facts committed once by their owning walk."""
    __slots__ = _STAT_FIELDS

    def __getattribute__(self, name):
        value = object.__getattribute__(self, name)
        if name in _STAT_FIELDS:
            stack = getattr(_stats_local, "accounts", ())
            if name in _ADDITIVE_STATS:
                for account in stack:
                    if account.deltas:
                        value += account.deltas.get(name, 0)
            else:
                for account in reversed(stack):
                    if account.fields is not None and name in account.fields:
                        return account.fields[name]
        return value

    def __setattr__(self, name, value):
        stack = getattr(_stats_local, "accounts", ())
        if stack and name in _STAT_FIELDS:
            if name in _ADDITIVE_STATS:
                self.add(**{name: value - getattr(self, name)})
            else:
                account = stack[-1]
                if account.fields is None:
                    account.fields = {}
                account.fields[name] = value
            return
        with _stats_lock:
            self._set_unlocked(name, value)

    def _set_unlocked(self, name, value):
        old = object.__getattribute__(self, name) if hasattr(self, name) else None
        stack = _undo_stack()
        if name in _ADDITIVE_STATS and old is not None:
            delta = value - old
            if name == "tmp_normalized":
                _stats_local.normalized = getattr(_stats_local, "normalized", 0) + delta
            if stack:
                stack[-1].append(("stat_delta", name, delta))
        elif stack and old is not None:
            stack[-1].append(("stat", name, old))
        object.__setattr__(self, name, value)

    def add(self, **deltas):
        stack = getattr(_stats_local, "accounts", ())
        if stack:
            account = stack[-1]
            for name, delta in deltas.items():
                if not delta:
                    continue
                if name in _ADDITIVE_STATS:
                    if account.deltas is None:
                        account.deltas = {}
                    account.deltas[name] = account.deltas.get(name, 0) + delta
                    if name == "tmp_normalized":
                        _stats_local.normalized = getattr(_stats_local, "normalized", 0) + delta
                else:
                    setattr(self, name, getattr(self, name) + delta)
            return
        with _stats_lock:
            for name, delta in deltas.items():
                self._set_unlocked(name, object.__getattribute__(self, name) + delta)

    def finish(self, visited, value_type):
        """Publish one walk's additive work and diagnostic metadata together."""
        stack = getattr(_stats_local, "accounts", ())
        if not stack:
            self.add(nodes=visited, walks=1)
            self.walked = visited
            self.walked_type = value_type
            return
        account = stack[-1]
        deltas = account.deltas
        if deltas is None:
            account.deltas = {"nodes": visited, "walks": 1}
        else:
            deltas["nodes"] = deltas.get("nodes", 0) + visited
            deltas["walks"] = deltas.get("walks", 0) + 1
        fields = account.fields
        if fields is None:
            account.fields = {"walked": visited, "walked_type": value_type}
        else:
            fields["walked"] = visited
            fields["walked_type"] = value_type

    def __init__(self):
        self.nodes = 0
        self.tmp_normalized = 0
        self.last_visited = 0
        self.walks = 0
        self.walked = 0
        self.walked_type = None


STATS = _Stats()
# This is LDR's stable counter sink, not a remembered fact about user values.
_add_stats = STATS.add
_finish_stats = STATS.finish

# A homogeneous list or tuple at least this long is encoded without a Python call per item.
FAST_PATH_MIN = 32

_TMP_PLACEHOLDER = "<tmp>/…"


def _temp_prefixes() -> list[str]:
    root = tempfile.gettempdir()
    found = {root.rstrip("\\/"), os.path.realpath(root).rstrip("\\/")}
    return sorted((p for p in found if p), key=len, reverse=True)


_TMP_PREFIXES = _temp_prefixes()
_TMP_FOLD = os.name == "nt"
_TMP_MIN = min((len(p) for p in _TMP_PREFIXES), default=1 << 30)
_TMP_RE = (
    re.compile(
        "(?:" + "|".join(re.escape(p) for p in _TMP_PREFIXES) + ")"
        + r"""(?:[\\/][^\s'"]*)?(?=[\s'"]|$)""",
        re.IGNORECASE if _TMP_FOLD else 0,
    )
    if _TMP_PREFIXES
    else None
)
_TMP_HINTS = [p.casefold() if _TMP_FOLD else p for p in _TMP_PREFIXES]


def normalize_temp_paths(text: str) -> str:
    """Replace every path under the temp directory with ``<tmp>/…``.

    A temp path carries a name that differs on every run, so it could never
    compare equal. Differences inside such a path are therefore not compared, and
    the count is reported in the gaps line.
    """
    if _TMP_RE is None or len(text) < _TMP_MIN:
        return text
    probe = text.casefold() if _TMP_FOLD else text
    if not any(hint in probe for hint in _TMP_HINTS):
        return text
    result, count = _TMP_RE.subn(_TMP_PLACEHOLDER, text)
    _add_stats(tmp_normalized=count)
    return result


class _Walk:
    def __init__(self, budget: Budget, partial_ok: bool = False) -> None:
        self.budget = budget
        self.partial_ok = partial_ok
        self.partial = False  # some leaf could not be read; only its type is hashed
        self.immutable = True
        self.active: dict[int, int] = {}
        self.visited = 0

    def encode(self, value: Any, out: hashlib.blake2b) -> None:
        from .structure import inspection
        with inspection():
            self._encode_stack(value, out)

    def _encode_stack(self, value, out):
        stack = [iter(((value, out),))]
        while stack:
            child = next(stack[-1], None)
            if child is None:
                stack.pop()
                continue
            item, target = child
            children = self._encode(item, target)
            if children is not None:
                stack.append(children)

    def _encode(self, value: Any, out: hashlib.blake2b):
        self.visited += 1
        budget = self.budget
        if budget.max_nodes is not None and self.visited > budget.max_nodes:
            raise _Stop(UNKNOWN)
        kind = type(value)
        if value is None:
            out.update(b"N")
        elif kind is bool:
            out.update(b"T" if value else b"F")
        elif kind is int:
            out.update(_integer(value))
        elif kind is float:
            out.update(b"f" + _float(value))
        elif kind is complex:
            out.update(b"c" + _float(value.real) + _float(value.imag))
        elif kind is str:
            if _looks_secret(value):
                raise _Stop(REDACTED)
            self._text(b"s", normalize_temp_paths(value).encode("utf-8", "surrogatepass"), out)
        elif kind is bytes or kind is bytearray:
            if kind is bytearray:
                self.immutable = False
            if _looks_secret(bytes(value).decode("latin-1")):
                raise _Stop(REDACTED)
            self._text(b"b" if kind is bytes else b"B", bytes(value), out)
        elif kind is decimal.Decimal:
            self.immutable = False
            self._text(b"D", str(value).encode(), out)
        elif (kind is list or kind is tuple or kind is dict or kind is set or kind is frozenset):
            if kind is not tuple and kind is not frozenset:
                self.immutable = False
            return self._container(kind, value, out)
        else:
            self.immutable = False
            internal = _internal_leaf(value)
            if internal is not None:
                self._text(internal[0], internal[1].encode("utf-8", "surrogatepass"), out)
                return None
            if (kind is types.MethodType or kind is functools.partial
                    or kind is types.FunctionType or kind is types.BuiltinFunctionType
                    or ((kind is datetime.datetime or kind is datetime.time) and _custom_zone(value))):
                return self._callable(kind, value, out)
            if not self._known_leaf(kind, value, out):
                return self._object(value, out)
        return None

    def _known_leaf(self, kind: type, value: Any, out: hashlib.blake2b) -> bool:
        """Exact standard types whose state we can read without user code."""
        if any(owner is type for owner in _TYPE_MRO(kind)):
            identity, uncertain = identity_details(value)
            if uncertain:
                if not self.partial_ok:
                    raise _Stop(UNSUPPORTED)
                self.partial = True
            self._text(b"C", identity.encode("utf-8", "surrogatepass"), out)
            if uncertain:
                out.update(b"q")
        elif kind is types.FunctionType or kind is types.BuiltinFunctionType:
            module = value.__module__
            if module is not None and not any(owner is str for owner in _TYPE_MRO(type(module))):
                return False  # the callable path encodes this value structurally
            name = ("None" if module is None else str.__str__(module)) + "." + str.__str__(value.__qualname__)
            # A name, never a read: for a built-in bound method (``[].append``) that is the
            # name only, not the object it is bound to.
            self._text(b"Y", name.encode("utf-8", "surrogatepass"), out)
        elif kind is datetime.datetime:
            out.update(b"MD" + _date(value) + _time(value))
        elif kind is datetime.date:
            out.update(b"Md" + _date(value))
        elif kind is datetime.time:
            out.update(b"MT" + _time(value))
        elif kind is datetime.timedelta:
            out.update(b"Mt" + struct.pack("<qII", value.days, value.seconds, value.microseconds))
        elif kind is range:
            out.update(b"R" + _integer(value.start) + _integer(value.stop) + _integer(value.step))
        elif value is Ellipsis:
            out.update(b"E")
        elif value is NotImplemented:
            out.update(b"X")
        else:
            return False
        return True

    def _callable(self, kind, value, out):
        if kind is datetime.datetime or kind is datetime.time:
            out.update(b"MD" + _date(value) if kind is datetime.datetime else b"MT")
            out.update(struct.pack("<BBBI", value.hour, value.minute, value.second, value.microsecond))
            out.update(b"o")
            yield value.tzinfo, out
        elif kind is types.FunctionType or kind is types.BuiltinFunctionType:
            if self._known_leaf(kind, value, out):
                return
            out.update(b"y")
            yield value.__module__, out
            self._text(b"n", str.__str__(value.__qualname__).encode("utf-8", "surrogatepass"), out)
        elif kind is types.MethodType:
            # The function's name and the receiver's type. The receiver itself is not read:
            # a method is a way to call something, not a value to compare.
            out.update(b"m")
            yield value.__func__, out
            self._text(b"T", type_identity(type(value.__self__)).encode("utf-8", "surrogatepass"), out)
        else:
            # The wrapped callable and every bound argument, read like any other value:
            # secrets in them are redacted the same way. Keywords are an unordered set
            # of names, so they are sorted.
            out.update(b"P")
            yield value.func, out
            yield value.args, out
            keywords = value.keywords
            items = list(dict.items(keywords))
            names = []
            for key,item in items:
                if not any(owner is str for owner in _TYPE_MRO(type(key))):
                    out.update(b"k")
                    yield keywords, out
                    return
                names.append((str.__str__(key), item))
            out.update(_u64(len(names)))
            for key,item in sorted(names, key=lambda row: row[0]):
                if is_secret_name(key):
                    raise _Stop(REDACTED)
                self._text(b"n", key.encode("utf-8", "surrogatepass"), out)
                yield item, out

    def _object(self, value: Any, out: hashlib.blake2b):
        unset = object()
        reading = read(value, include_unset=True, unset_marker=unset, safe_dict=True)
        if reading is None:
            if not self.partial_ok:
                raise _Stop(UNSUPPORTED)
            # A lock, socket or C object: hash its type, say the rest is unread.
            self.partial = True
            self._text(b"?", type_identity(type(value)).encode("utf-8", "surrogatepass"), out)
            return
        if reading.incomplete:
            if not self.partial_ok:
                raise _Stop(UNSUPPORTED)
            self.partial = True
        marker = _object_id(value)
        if marker in self.active:
            out.update(b"@" + _u64(len(self.active) - self.active[marker]))
            return
        self.active[marker] = len(self.active)
        try:
            self._text(b"O", reading.identity.encode("utf-8", "surrogatepass"), out)
            out.update(_u64(len(reading.fields)))
            for name, item in reading.fields:
                if name is None:
                    out.update(b"p")
                else:
                    if item is not unset and is_secret_name(name):
                        raise _Stop(REDACTED)
                    self._text(b"n", name.encode("utf-8", "surrogatepass"), out)
                if item is unset:
                    self.visited += 1
                    if self.budget.max_nodes is not None and self.visited > self.budget.max_nodes:
                        raise _Stop(UNKNOWN)
                    out.update(b"u")
                else:
                    out.update(b"v")
                    yield item, out
            if reading.incomplete:
                out.update(b"q")  # physical state read; virtual __dict__ is unreadable
        finally:
            del self.active[marker]

    def _fast_items(self, value: Any, out: hashlib.blake2b) -> bool:
        """Encode a homogeneous run of ints, floats, bools or strings in bulk.

        The bytes are the same as the per-item walk would write. Returns False,
        having written nothing, when the items are not all one of those types.
        """
        if not value:
            return False
        item_kind = type(value[0])
        if not any(item_kind is known for known in (int, float, bool, str)):
            return False
        if any(type(item) is not item_kind for item in value):
            return False
        if item_kind is int:
            body = b"".join(_integer(item) for item in value)
        elif item_kind is float:
            body = b"".join(b"f" + _float(item) for item in value)
        elif item_kind is bool:
            body = "".join(["T" if item else "F" for item in value]).encode()
        elif item_kind is str:
            pieces = []
            for item in value:
                if _looks_secret(item):
                    raise _Stop(REDACTED)
                data = normalize_temp_paths(item).encode("utf-8", "surrogatepass")
                pieces.append(b"s" + _u64(len(data)) + data)
            body = b"".join(pieces)
        else:
            return False
        self.visited += len(value)
        if self.budget.max_nodes is not None and self.visited > self.budget.max_nodes:
            raise _Stop(UNKNOWN)
        out.update(body)
        return True

    @staticmethod
    def _text(tag: bytes, data: bytes, out: hashlib.blake2b) -> None:
        out.update(tag + _u64(len(data)) + data)

    def _container(self, kind: type, value: Any, out: hashlib.blake2b):
        marker = _object_id(value)
        if marker in self.active:
            # A cycle: refer to the ancestor by distance, not by address.
            out.update(b"@" + _u64(len(self.active) - self.active[marker]))
            return
        self.active[marker] = len(self.active)
        try:
            if kind is list or kind is tuple:
                out.update((b"l" if kind is list else b"t") + _u64(len(value)))
                if len(value) < FAST_PATH_MIN or not self._fast_items(value, out):
                    for item in value:
                        yield item, out
            elif kind is dict:
                # Insertion order is part of the value.
                out.update(b"d" + _u64(len(value)))
                for key, item in value.items():
                    if is_secret_name(key):
                        raise _Stop(REDACTED)
                    yield key, out
                    yield item, out
            else:
                # Sets have no order: sort the element digests.
                parts = []
                for item in value:
                    part = hashlib.blake2b(digest_size=DIGEST_BYTES)
                    yield item, part
                    parts.append(part.digest())
                parts.sort()
                out.update((b"e" if kind is set else b"z") + _u64(len(parts)))
                for part in parts:
                    out.update(part)
        finally:
            del self.active[marker]


PARTIAL_MARK = "+"
SKETCH_MARK = "~"  # the digest is of a sketch: equal does not prove the value unchanged
SKETCH_TYPES: dict[str, str] = _JournalDict()  # sketch token -> type label, for the gaps line (bounded)
SKETCH_TYPES_LIMIT = 2000


def is_sketch(token: str | None) -> bool:
    return bool(token) and token.endswith(SKETCH_MARK)


def _shallow(item: Any) -> str:
    """One part of a sketch: its type and size, and the value itself when it is a small scalar."""
    kind = type(item)
    label = type_identity(kind)
    if any(kind is base for base in (int, float, bool)) or item is None:
        return f"{label}={item!r}"
    if any(kind is base for base in (str, bytes, bytearray, list, tuple, dict, set, frozenset)):
        return f"{label}[{len(item)}]"
    return label


def _sketch(value: Any) -> str:
    """A digest of a value's type, size and top-level parts. Never calls user code."""
    kind = type(value)
    parts: list[str] = [type_identity(kind)]
    if kind is list or kind is tuple:
        parts.append(f"len={len(value)}")
        parts += [_shallow(item) for item in value[:32]]
        parts.append("...")
        parts += [_shallow(item) for item in value[-32:]]
    elif kind is dict:
        parts.append(f"len={len(value)}")
        for key, item in list(value.items())[:64]:
            if type(key) is str and len(key) <= 32 and not _looks_secret(key) and not is_secret_name(key):
                parts.append(f"{key}:{_shallow(item)}")
            else:
                parts.append(f"{_shallow(key)}:{_shallow(item)}")
    elif kind is set or kind is frozenset:
        parts.append(f"len={len(value)}")
        parts += sorted(_shallow(item) for item in value)[:64]
    else:
        reading = read(value, safe_dict=True)
        if reading is not None:
            parts.append(f"fields={len(reading.fields)}")
            if reading.incomplete:
                parts.append("layout or virtual __dict__ unreadable")
            for name, item in reading.fields[:64]:
                if name is not None and is_secret_name(name):
                    raise _Stop(REDACTED)
                parts.append(f"{name}:{_shallow(item)}")
        elif any(any(type(key) is str and key == "__len__" for key in type.__dict__["__dict__"].__get__(owner)) for owner in _TYPE_MRO(kind)):
            parts.append("sized")
    digest = hashlib.blake2b("\x1f".join(parts).encode("utf-8", "surrogatepass"), digest_size=DIGEST_BYTES)
    token = digest.hexdigest() + SKETCH_MARK
    if len(SKETCH_TYPES) >= SKETCH_TYPES_LIMIT:
        SKETCH_TYPES.clear()
    SKETCH_TYPES[token] = type_label(kind)
    return token


# Deeply immutable values (nothing mutable at any depth) keep their fingerprint between
# calls. Each entry holds a reference to the value, so the value's id cannot be reused by
# another object while it is cached; the cache is small and first-in first-out.
IDENTITY_LIMIT = 512
IDENTITY_MIN_NODES = 16
_identity_cache: dict[tuple[int, bool], tuple[Any, tuple[str, bool]]] = _JournalDict()


def fingerprint(value: Any, budget: Budget | None = None, *, partial_ok: bool = False) -> str:
    """Return a hex digest of the full value, or a status word. Never raises.

    With ``partial_ok`` a value holding unreadable parts still gets a digest of
    the readable part, followed by ``+`` (used for a call's receiver, which has
    no preview to fall back on). Equal ``+`` digests mean the readable parts
    match; the unread parts are a stated gap.
    """
    return fingerprint_details(value, budget, partial_ok=partial_ok)[0]


def fingerprint_details(
    value: Any, budget: Budget | None = None, *, partial_ok: bool = False
) -> tuple[str, bool]:
    """Return the existing fingerprint and whether it can be reused for this object.

    Without an explicit budget the process's node ceiling applies (see ``configure``): a
    value over it is sketched, and the token ends with ``SKETCH_MARK``.
    """
    implicit = budget is None
    if implicit:
        budget = _effective()
    sketch = implicit and budget is not DEFAULT_BUDGET
    if CACHE and implicit:
        key = _cache_key(value)
        if key is not None:
            _current_caches()
            key = (key, partial_ok, budget.max_nodes)
            found = _value_cache.get(key)
            if found is not None:
                return WalkResult(*found)
            normalized = thread_normalized()
            found = _fingerprint_details(value, budget, partial_ok, sketch=sketch)
            # A normalized temp path is counted for the gaps line on every
            # occurrence, so it is never answered from the cache.
            if thread_normalized() == normalized and found[0] != REDACTED:
                if len(_value_cache) >= CACHE_LIMIT:
                    _value_cache.clear()
                _value_cache[key] = found
            return found
        if type(value) is tuple or type(value) is frozenset:
            # A deeply immutable value keeps its fingerprint between calls (see IDENTITY_LIMIT).
            _current_caches()
            identity_key = ((_object_id(value), partial_ok) if budget.max_nodes is None
                            else (_object_id(value), partial_ok, budget.max_nodes))
            entry = _identity_cache.get(identity_key)
            if entry is not None and entry[0] is value:  # the same object, not a reused id
                return WalkResult(*entry[1])
            normalized = thread_normalized()
            found = _fingerprint_details(value, budget, partial_ok, sketch=sketch)
            if (
                found[1] and found[0] not in STATUSES and found.visited >= IDENTITY_MIN_NODES
                and thread_normalized() == normalized
            ):
                if len(_identity_cache) >= IDENTITY_LIMIT:
                    _identity_cache.pop(next(iter(_identity_cache)))  # oldest first
                _identity_cache[identity_key] = (value, found)
            return found
    return _fingerprint_details(value, budget, partial_ok, sketch=sketch)


# Failure details are copied into the existing worker summary at stream finish.
_native_failure_counts = {}


def native_failures():
    entries = []
    for (exception, message, function, role, value_type), count in _native_failure_counts.items():
        entries.append({"exception": exception, "message": message, "function": function,
                        "role": role, "value_type": value_type, "count": count})
    return {"total": sum(entry["count"] for entry in entries), "entries": entries}


def _record_native_failure(error, value):
    function, role = "unknown", "unknown"
    frame = sys._getframe(1)
    while frame is not None:
        local = frame.f_locals
        target = local.get("frame")
        if frame.f_code.co_filename.replace("\\", "/").endswith("/ldr/tracer.py") and hasattr(target, "f_code"):
            function = target.f_code.co_qualname
            name = local.get("name")
            role = "return" if "return_value" in local else "receiver" if name in ("self", "cls") else "argument"
            break
        frame = frame.f_back
    kind = type(error)
    value_kind = type(value)
    from .node import capture_error
    text = capture_error(error)
    prefix = type_label(kind) + ": "
    message = text[len(prefix):] if text.startswith(prefix) else text
    key = (type_identity(kind), message, function, role,
           type_identity(value_kind))
    _native_failure_counts[key] = _native_failure_counts.get(key, 0) + 1


def _native_failure_kind(kind):
    return issubclass(kind, Exception) or (
        type_label(kind) == "PanicException" and module_name(kind) == "pyo3_runtime")


class _NativeReportedFailure(Exception):
    pass


# Python keeps the top-level caches, sketch, status mapping and size rows.
_native_reader = None


class _NativeWalkResult:
    __slots__ = ("visited", "partial", "immutable")
    def __init__(self, result):
        self.visited = result["visited"]
        self.partial = result["partial"]
        self.immutable = result["immutable"]


class WalkResult(tuple):
    """The legacy token pair with metadata owned by this invocation."""
    def __new__(cls, token, immutable, visited=0, value_type=None, normalized=0):
        result = super().__new__(cls, (token, immutable))
        result.__dict__ = {
            "visited": visited, "value_type": value_type, "normalized": normalized,
            "status": token if token in STATUSES else "complete",
            "over_ceiling": is_sketch(token),
        }
        return result


def thread_normalized():
    return getattr(_stats_local, "normalized", 0)


def _fingerprint_details(value, budget, partial_ok, sketch=False):
    if _native_reader is None:
        return _owned_fingerprint_details(value, budget, partial_ok, sketch)
    with _Accounting():
        return _owned_fingerprint_details(value, budget, partial_ok, sketch)


def _owned_fingerprint_details(value, budget, partial_ok, sketch=False):
    before = thread_normalized()
    _stats_local.last_walk = (0, type(value))
    token, immutable = _compute_details(value, budget, partial_ok, sketch)
    visited, value_type = _stats_local.last_walk
    result = WalkResult(token, immutable, visited, value_type, thread_normalized() - before)
    result.over_ceiling = budget.max_nodes is not None and visited > budget.max_nodes
    return result


def _compute_details(
    value: Any, budget: Budget, partial_ok: bool, sketch: bool = False
) -> tuple[str, bool]:
    global _cache_policy, _value_cache, _identity_cache, SKETCH_TYPES
    walk = None
    try:
        if _native_reader is None:
            out = hashlib.blake2b(digest_size=DIGEST_BYTES)
            walk = _Walk(budget, partial_ok)
            walk.encode(value, out)
            token = out.hexdigest()
        else:
            # Accommodate callers replacing cache objects (e.g. tests). The
            # normal caches are journalled from creation and are not copied.
            if not isinstance(_value_cache, _JournalDict):
                _value_cache = _JournalDict(_value_cache)
            if not isinstance(_identity_cache, _JournalDict):
                _identity_cache = _JournalDict(_identity_cache)
            if not isinstance(SKETCH_TYPES, _JournalDict):
                SKETCH_TYPES = _JournalDict(SKETCH_TYPES)
            stack = getattr(_undo_local, "stack", None)
            if stack is None:
                stack = _undo_local.stack = []
            changes = []
            stack.append(changes)
            policy_before = _cache_policy
            try:
                with _NativeAccounting():
                    result = _native_reader.capture(value, budget, partial_ok)
                    if result["status"] == FAILED:
                        raise _NativeReportedFailure("native reader returned failed")
            except BaseException as error:
                stack.pop()
                kind = type(error)
                if not _native_failure_kind(kind):
                    raise
                _undo_changes(changes)
                _cache_policy = policy_before
                _record_native_failure(error, value)
                out = hashlib.blake2b(digest_size=DIGEST_BYTES)
                walk = _Walk(budget, partial_ok)
                walk.encode(value, out)
                STATS.last_visited = walk.visited
                return out.hexdigest() + (PARTIAL_MARK if walk.partial else ""), (walk.immutable and not walk.partial)
            else:
                stack.pop()
                if stack:
                    stack[-1].extend(changes)
            walk = _NativeWalkResult(result)
            normalization_delta = result["normalized"]
            if normalization_delta:
                _add_stats(tmp_normalized=normalization_delta)
            if result["status"] != "complete":
                raise _Stop(STATUSES[STATUSES.index(result["status"])])
            token = result["digest"]
        STATS.last_visited = walk.visited
        return token + (PARTIAL_MARK if walk.partial else ""), (
            walk.immutable and not walk.partial
        )
    except _Stop as stop:
        if (
            stop.status == UNKNOWN and sketch and walk is not None
            and budget.max_nodes is not None and walk.visited > budget.max_nodes
        ):
            try:
                return _sketch(value), False  # over the node ceiling: a sketch, never a guess
            except _Stop as inner:
                return inner.status, False
            except Exception:
                return FAILED, False
        return stop.status, False
    except RecursionError:
        return UNKNOWN, False
    except Exception:
        return FAILED, False
    finally:
        if walk is not None:
            _stats_local.last_walk = (walk.visited, type(value))
            _finish_stats(walk.visited, type(value))


# The Python oracle is fully defined before the bridge's load-time self-check.
from .native_bridge import select_reader as _select_reader
_native_reader, _native_reason = _select_reader()

# Internal graph identities use the same native pointer operation as the walk.
# User calls to builtins.id and their audit events are never replaced.
if _native_reader is not None:
    _object_id = _native_reader.module._identity
from . import structure as _structure_module
_structure_module._object_id = _object_id
