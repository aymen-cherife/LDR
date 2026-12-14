"""Low-overhead function-boundary recording built on ``sys.monitoring``.

The streaming recorder keeps lightweight live frames and writes completed calls
in batches. Focused inspection can also build a tree.
"""

from __future__ import annotations

import contextvars
import inspect
import linecache
import os
import sys
from _thread import get_ident
from threading import Lock, RLock, local
from dataclasses import dataclass, field
from itertools import count
from types import FrameType
from weakref import ref, WeakSet
from time import perf_counter_ns

from contextlib import nullcontext

from . import fingerprint as _fingerprint_module
from .fingerprint import _object_id, REDACTED, STATS, fingerprint, fingerprint_details, lifted as fingerprint_lifted
from .node import Node, capture, capture_error, capture_state, is_secret_name, redact_source_line
from .redact import redact, same_text_policy, text_policy
from .structure import type_label
from .timing import CallTiming
from .previous import root_of


_RECEIVERS = ("self", "cls")
_SIZED = (str, bytes, bytearray, list, tuple, dict, set, frozenset)


def shape_of(value) -> tuple[str, int | None]:
    """A return value's shape: its type and, for built-in containers, a size bucket.

    The bucket is the bit length of the size (placeholder boundaries, TO MEASURE).
    Only exact built-in types are measured, so no user code runs.
    """
    kind = type(value)
    return (kind.__name__, len(value).bit_length() if kind in _SIZED else None)


_argument_code_facts = {}


def _code_arguments(code):
    """Immutable code facts only; never cache values read from a frame."""
    key = _object_id(code)
    saved = _argument_code_facts.get(key)
    if saved is not None and saved[0]() is code:
        return saved[1]
    index = code.co_argcount + code.co_kwonlyargcount
    names = list(code.co_varnames[:index])
    if code.co_flags & inspect.CO_VARARGS:
        names.append(code.co_varnames[index])
        index += 1
    if code.co_flags & inspect.CO_VARKEYWORDS:
        names.append(code.co_varnames[index])
    receiver = names[0] if code.co_argcount and names[0] in _RECEIVERS else None
    facts = tuple(names), receiver
    def forgotten(reference):
        saved = _argument_code_facts.get(key)
        if saved is not None and saved[0] is reference:
            _argument_code_facts.pop(key, None)
    _argument_code_facts[key] = ref(code, forgotten), facts
    return facts


_NO_CONTEXT = nullcontext()


def fp_value(value, name: str | None = None) -> str:
    """Fingerprint a captured value; secret-named variables are never hashed."""
    if name is not None and is_secret_name(name):
        return REDACTED
    return fingerprint(value, partial_ok=name in _RECEIVERS)


@dataclass(slots=True)
class _Shadow:
    code: object
    fid: int
    address: int
    seen: dict[int, int] | None = None
    children: list[Node] = field(default_factory=list)
    preserve_children: bool = False


# Empty, or ((entry, causal address), previous pair). Updates retain task-local
# ancestry without copying every ancestor at each entry and return.
_stack: contextvars.ContextVar[tuple] = contextvars.ContextVar(
    "ldr_stack", default=()
)


_INHERIT_ROOT = object()
@dataclass(slots=True)
class _Invocation:
    sizes: object = None
    receiver: object = None
    immutable: object = None
    timing: object = None
    frame: object = None
    mutable: object = None
    suspended_receiver: object = None
    generator: object = None
    pending_cleanup: object = None
    suspended_entry: object = None
    root: object = _INHERIT_ROOT

    def release(self):
        self.sizes = None
        self.receiver = None
        self.immutable = None
        self.timing = None
        self.frame = None
        self.mutable = None
        self.suspended_receiver = None
        self.generator = None
        self.pending_cleanup = None
        self.suspended_entry = None
        self.root = _INHERIT_ROOT


def _push_stack(entry, address, stack, root=_INHERIT_ROOT):
    # A copied task context can outlive a closed streaming call. Keep its
    # causal address with that context, not in the active-address registry.
    if root is _INHERIT_ROOT:
        root = stack[0][2] if stack else (root_of(address) if "::" in address else None)
    _stack.set(((entry, address, root), stack))


def _mark_handled(node: Node) -> None:
    if node.error is not None:
        node.handled = True
    for child in node.children:
        _mark_handled(child)


MIN_PYTHON = (3, 12)


def python_version_message() -> str | None:
    """Why LDR cannot run on this interpreter, or None if it can."""
    if sys.version_info[:2] >= MIN_PYTHON and hasattr(sys, "monitoring"):
        return None
    return (
        f"LDR needs Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+. "
        f"You are on {sys.version_info[0]}.{sys.version_info[1]}."
    )


CHILD_PROCESS_NOTE = ("fork_calls includes failed forks; a failed fork raises in your program; "
                      "launch_attempts_seen: an earlier audit hook can block a launch before LDR sees it; "
                      "multiprocessing spawn children on Linux and macOS on Python "
                      "3.12/3.13 raise no audit event and may be missing")
_launch_local = local()
_launch_audit_installed = False
_launch_audit_ready = False
_launch_audit_error = None
_launch_probe = object()


def _audit_child_launch(event, args):
    global _launch_audit_ready, _launch_audit_error
    if event == "ldr.child_launch_probe" and args and args[0] is _launch_probe:
        _launch_audit_ready = True
        return
    if event not in ("subprocess.Popen", "os.posix_spawn",
                     "_winapi.CreateProcess", "_posixsubprocess.fork_exec"):
        return
    try:
        frame = sys._getframe(1)
        if event == "subprocess.Popen":
            _launch_local.popen = (_object_id(frame), frame.f_code)
        else:
            root = getattr(_launch_local, "popen", None)
            while frame is not None:
                if root == (_object_id(frame), frame.f_code):
                    return
                frame = frame.f_back
        for recorder in list(_recorders):
            if recorder._active and not recorder._forked:
                with recorder._child_count_lock:
                    recorder._launch_attempts += 1
    except Exception as error:
        _launch_audit_error = capture_error(error)


def _install_child_audit():
    global _launch_audit_installed, _launch_audit_error
    if not _launch_audit_installed:
        _launch_audit_installed = True
        try:
            observer = _audit_child_launch
            reader = _fingerprint_module._native_reader
            if reader is not None:
                observer = reader.module._child_audit_filter(observer)
            sys.addaudithook(observer)
            sys.audit("ldr.child_launch_probe", _launch_probe)
            if not _launch_audit_ready:
                _launch_audit_error = "an existing audit hook prevented registration"
        except Exception as error:
            _launch_audit_error = capture_error(error)


def _after_fork_parent():
    for recorder in list(_recorders):
        if recorder._active and not recorder._forked:
            with recorder._child_count_lock:
                recorder._fork_calls += 1


_generator_api = None


def _frame_generator(frame):
    global _generator_api
    if _generator_api is None:
        import ctypes
        get = ctypes.PYFUNCTYPE(ctypes.c_void_p, ctypes.py_object)(
            ("PyFrame_GetGenerator", ctypes.pythonapi))
        release = ctypes.PYFUNCTYPE(None, ctypes.c_void_p)(
            ("Py_DecRef", ctypes.pythonapi))
        _generator_api = get, release, ctypes
    get, release, ctypes = _generator_api
    pointer = get(frame)
    if pointer is None:
        return None
    try:
        return ctypes.cast(pointer, ctypes.py_object).value
    finally:
        release(pointer)


_recorders = WeakSet()
_forked_process = False
_gc_epochs = []
_gc_completed = WeakSet()
_cleanup_local = local()


class _CollectionEpoch:
    __slots__ = ("__weakref__",)


def _generator_collection(phase, info):
    # Cyclic GC clears weakrefs before running generator finalizers. Do not
    # retire their invocation until their real monitoring events have run.
    if phase == "start":
        _gc_epochs.append(_CollectionEpoch())
    elif phase == "stop":
        epoch = _gc_epochs.pop() if _gc_epochs else None
        if epoch is not None:
            _gc_completed.add(epoch)
        if not _gc_epochs:
            for recorder in list(_recorders):
                if recorder._active and not recorder._forked:
                    try:
                        recorder._drain_generator_cleanup(collected=epoch)
                    except BaseException as error:
                        kind = type(error)
                        if not isinstance(error, Exception) and not (kind.__name__ == "PanicException" and kind.__module__ == "pyo3_runtime"):
                            raise
                        recorder._callback_failed(_generator_collection.__code__, "GC_STOP", error, None)


import gc as _gc
_gc.callbacks.append(_generator_collection)


def _after_fork_child():
    global _forked_process
    _forked_process = True
    for recorder in list(_recorders):
        recorder._forked = True
        recorder._active = False
        if recorder._tool_id is not None:
            sys.monitoring.set_events(recorder._tool_id, 0)
            for code in recorder._deep_codes:
                sys.monitoring.set_local_events(recorder._tool_id, code, 0)
            for event in recorder._registered_events:
                sys.monitoring.register_callback(recorder._tool_id, event, None)
            sys.monitoring.free_tool_id(recorder._tool_id)
            recorder._tool_id = None
        recorder._active = False
        recorder._forked = True


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork_child, after_in_parent=_after_fork_parent)


class Recorder:
    def __init__(
        self,
        scope: list[str],
        lines_for: set[str] | None = None,
        project_root: str | None = None,
        display_root: str | None = None,
        focus_frame: str | None = None,
        deep_functions: list[str] | None = None,
        boundary_modules: list[str] | None = None,
        build_tree: bool = True,
        uncapped: list[str] | None = None,
    ):
        self._forked = _forked_process
        self._child_count_lock = Lock()
        self._fork_calls = 0
        self._launch_attempts = 0
        self.scope = [os.path.realpath(p) for p in scope]
        self.project_root = os.path.realpath(project_root or os.getcwd())
        self.display_root = os.path.realpath(display_root or os.getcwd())
        # False: no node is built per call. The calls are in SQLite, and the report reads
        # them from there. Light entries keep addresses and failures working.
        self.build_tree = build_tree
        self.lines_for = lines_for or set()
        self.focus_frame = focus_frame
        self.frame_prefix = ""
        self.call_stream = None
        # Per live recorded call: (frame, receiver object or None, receiver not re-read).
        self._invocations: dict[int, _Invocation] = {}
        self._pending_cleanup_ids = set()
        self._generator_ids = set()
        self._lifetime_lock = RLock()
        # Per live call: the walks its fingerprints made, until the call closes (size counter).
        # Entry state of caller-owned containers, for calls that keep detail when no tree is built.
        self.deep_functions = frozenset(deep_functions or ())
        # Functions whose values are walked without the node ceiling (--uncap).
        self.uncapped = frozenset(uncapped or ())
        self._uncap_codes: dict[object, bool] = {}
        self.boundary_modules = tuple(boundary_modules or ())
        self.boundaries = None
        self._deep_codes: set[object] = set()
        self._global_lines = False
        self.inspection_matches = 0
        self.roots: list[Node] = []
        self.n_nodes = 0
        self.dropped_nodes = 0
        self.sampled_nodes = 0
        self.truncated = False
        self._active = False
        self._callback_failure_counts = {}
        self._tool_id: int | None = None
        self._scope_cache: dict[str, bool] = {}
        self._display_cache: dict[str, str] = {}
        self._source_cache: dict[str, str] = {}
        self._code_cache: dict[object, tuple[int, str, str]] = {}
        self._function_ids: dict[str, int] = {}
        self._address_keys: dict[int, tuple[object, tuple[int, str]]] = {}
        self._function_sequence = count()
        self._address_sequence = count(1)
        self._addresses: dict[int, str] = {}
        # Address state: calls with no recorded caller count under the current
        # test root (or the run, outside pytest).
        self._halted = False
        self._quiet_thread = None
        self._root_counts: dict[int, int] = {}
        self._test_root = ""
        self._test_code = None
        self._registered_events: list[int] = []
        # Code outside the project that boundary capture wants events from, by code
        # object. Everything else outside the project is switched off for the run.
        self._boundary_code: dict[object, bool] = {}

    # Only module frames are skipped. List, dict and set comprehensions are
    # inlined into their parent on Python 3.12+ and have no frame. Generator
    # expressions and lambdas are recorded as calls and folded in the default view.
    _NOISE = ("<module>",)
    _FOLDED = ("<genexpr>", "<lambda>")

    def _skip(self, code) -> bool:
        return code.co_name in self._NOISE or not (code.co_flags & inspect.CO_OPTIMIZED)

    def _in_scope(self, filename: str) -> bool:
        if not filename or filename.startswith("<"):
            return False
        cached = self._scope_cache.get(filename)
        if cached is not None:
            return cached
        candidate = os.path.realpath(filename)
        if f"{os.sep}site-packages{os.sep}" in candidate:
            self._scope_cache[filename] = False
            return False
        for root in self.scope:
            try:
                if os.path.commonpath((candidate, root)) == root:
                    self._scope_cache[filename] = True
                    return True
            except ValueError:
                continue
        self._scope_cache[filename] = False
        return False

    def executed_files(self) -> list[tuple[str, str]]:
        """(shown path, path) of each project file that ran, for the baseline's file hashes."""
        return sorted(
            (self._display_path(name), name)
            for name, inside in self._scope_cache.items() if inside and os.path.isfile(name)
        )

    def _display_path(self, filename: str) -> str:
        cached = self._display_cache.get(filename)
        if cached is not None:
            return cached
        absolute = os.path.realpath(filename)
        try:
            if os.path.commonpath((absolute, self.display_root)) == self.display_root:
                result = os.path.relpath(absolute, self.display_root).replace(os.sep, "/")
                self._display_cache[filename] = result
                return result
        except ValueError:
            pass
        self._display_cache[filename] = absolute
        return absolute

    def _source_id(self, filename: str) -> str:
        """Stable source identity, independent of the checkout directory."""
        cached = self._source_cache.get(filename)
        if cached is not None:
            return cached
        absolute = os.path.realpath(filename)
        try:
            if os.path.commonpath((absolute, self.project_root)) == self.project_root:
                result = os.path.relpath(absolute, self.project_root).replace(os.sep, "/")
                self._source_cache[filename] = result
                return result
        except ValueError:
            pass
        matching_roots = []
        for index, root in enumerate(self.scope):
            try:
                if os.path.commonpath((absolute, root)) == root:
                    matching_roots.append((len(root), index, root))
            except ValueError:
                continue
        if matching_roots:
            _, index, root = max(matching_roots)
            relative = os.path.relpath(absolute, root).replace(os.sep, "/")
            label = os.path.basename(root.rstrip(os.sep)) or f"scope-{index}"
            result = f"@{label}/{relative}"
        else:
            # This should only occur for synthetic frames. It deliberately
            # remains display-only rather than pretending to be portable.
            result = absolute.replace(os.sep, "/")
        self._source_cache[filename] = result
        return result

    def _metadata(self, code, frame) -> tuple[str, str, int, str, str]:
        cached = self._code_cache.get(code)
        if cached is None:
            cached = (
                code.co_firstlineno,
                self._display_path(code.co_filename),
                self._source_id(code.co_filename),
            )
            self._code_cache[code] = cached
        line, file, source_id = cached
        module = str(frame.f_globals.get("__name__", ""))
        callsite = ""
        caller = frame.f_back
        if caller is not None and caller.f_code.co_filename and not caller.f_code.co_filename.startswith("<"):
            callsite = f"{self._display_path(caller.f_code.co_filename)}:{caller.f_lineno}"
        return source_id, module, line, file, callsite

    def _arguments(self, code, frame, *, detailed: bool = False) -> dict[str, str]:
        names = self._argument_names(code)
        return {
            name: (capture_state if detailed else capture)(frame.f_locals[name], name)
            for name in names
            if name in frame.f_locals and name not in ("self", "cls")
        }

    def _invocation(self, fid):
        state = self._invocations.get(fid)
        if state is None:
            state = self._invocations[fid] = _Invocation()
        return state

    def _argument_fingerprints(self, code, frame, entering=False, parent_fid=None) -> dict[str, str]:
        """Fingerprint each argument, reusing proven stable entry digests at exit."""
        walked = 0
        result: dict[str, str] = {}
        names, receiver = _code_arguments(code)
        reader = _fingerprint_module._native_reader
        if reader is not None and type(frame) is FrameType:
            locals_ = reader.module._frame_arguments(frame, names)
        else:
            locals_ = frame.f_locals
        remember = entering and self.call_stream is not None
        policy = text_policy() if remember else None
        reusable = {}
        fid = _object_id(frame)
        state = self._invocation(fid)
        saved = state.immutable
        state.immutable = None
        saved_policy, saved_values = saved if saved is not None else (None, {})
        # A receiver that is the same object as the calling call's receiver is read by
        # that call (at its entry and exit), not again here. The first parameter only.
        skipped = None
        if remember:
            held = locals_.get(receiver) if receiver is not None else None
            if receiver is not None and held is not None:
                parent_state = self._invocations.get(parent_fid) if parent_fid is not None else None
                caller = parent_state.receiver if parent_state is not None else None
                owner = (caller[1] if caller is not None and _object_id(caller[0]) == parent_fid
                         else self._caller_receiver(frame))
                skipped = held is owner
            else:
                skipped = False
            state.receiver = (frame, held, skipped)
            if skipped:
                self.call_stream.receivers_shared += 1
        else:
            # Every call is registered at entry, so every call is released here.
            known = state.receiver
            state.receiver = None
            skipped = known is not None and known[0] is frame and known[2]
        for name in names:
            if name not in locals_:
                continue
            if skipped and name == receiver:
                continue
            value = locals_[name]
            previous = saved_values.get(name)
            if (
                previous is not None
                and value is previous[0]
                and same_text_policy(saved_policy)
            ):
                result[name] = previous[1]
            elif remember:
                if is_secret_name(name):
                    result[name] = REDACTED
                    continue
                details = fingerprint_details(value, partial_ok=name in _RECEIVERS)
                token, immutable = details
                walked += details.visited
                if details.visited:
                    self._note_walk(frame, "entry", name, details)
                if immutable:
                    # Keep the original object alive for the identity check at exit.
                    reusable[name] = (value, token)
                result[name] = token
            else:
                if is_secret_name(name):
                    result[name] = REDACTED
                    continue
                details = fingerprint_details(value, partial_ok=name in _RECEIVERS)
                result[name] = details[0]
                walked += details.visited
                if details.visited:
                    self._note_walk(frame, "entry" if entering else "exit", name, details)
        if reusable and same_text_policy(policy):
            state.immutable = (policy, reusable)
        self._charge(code, walked)
        return result

    def _note_walk(self, frame, phase: str, name: str | None, details) -> None:
        """Log the walk that has just finished: where it was, what it walked, and how large it was."""
        if self.call_stream is None:
            return
        role = "return" if name is None else "receiver" if name in _RECEIVERS else "argument"
        state = self._invocation(_object_id(frame))
        if state.sizes is None:
            state.sizes = []
        state.sizes.append(
            (phase, role, name or "", type_label(details.value_type), details.visited)
        )

    def _take_sizes(self, frame):
        """Move all walk rows into the call's atomic completed batch."""
        state = self._invocations.get(_object_id(frame))
        if state is None or state.sizes is None:
            return ()
        rows, state.sizes = state.sizes, None
        return rows

    def _caller_receiver(self, frame):
        """The receiver of the nearest recorded call that is running this one, or None."""
        caller = frame.f_back
        while caller is not None:
            state = self._invocations.get(_object_id(caller))
            known = state.receiver if state is not None else None
            if known is not None and known[0] is caller:
                return known[1]
            caller = caller.f_back
        return None

    def _charge(self, code, spent: int) -> None:
        """Record this call phase's own fingerprint work against its function."""
        if spent and self.call_stream is not None:
            entry = self._address_keys.get(_object_id(code))
            identity = entry[1][1] if entry is not None else self._address_key(code)[1]
            self.call_stream.add_cost(identity, spent)

    def _halt(self) -> None:
        """Stop receiving events, keeping what was recorded. The run is marked incomplete."""
        if self._tool_id is not None and not self._halted:
            sys.monitoring.set_events(self._tool_id, 0)
            self._halted = True

    def _late_preview(self, frame, mutated: list[str]) -> dict[str, str]:
        """Argument previews read at return, with changed arguments marked."""
        previews = self._arguments(frame.f_code, frame)
        for name in mutated:
            if name in previews:
                previews[name] = "<mutated in call>"
        return previews

    def _no_ceiling(self, code):
        """A context in which fingerprints of this function's values have no node ceiling."""
        if not self.uncapped:
            return _NO_CONTEXT
        wanted = self._uncap_codes.get(code)
        if wanted is None:
            identity = f"{self._source_id(code.co_filename)}:{code.co_qualname}"
            wanted = (
                code.co_name in self.uncapped or code.co_qualname in self.uncapped
                or identity in self.uncapped
            )
            self._uncap_codes[code] = wanted
        return fingerprint_lifted() if wanted else _NO_CONTEXT

    def _lines_wanted(self, code) -> bool:
        """Hook point: whether to record which lines ran inside this function.

        Reserved for a later feature that records executed lines for selected
        functions. Nothing calls it yet, and it selects nothing.
        """
        return False

    @staticmethod
    def _argument_names(code) -> tuple[str, ...]:
        return _code_arguments(code)[0]

    def _mutable_argument_evidence(self, code, frame) -> dict[str, tuple[int, str]]:
        """Capture bounded entry state for common caller-owned mutable values."""
        evidence: dict[str, tuple[int, str]] = {}
        for name in self._argument_names(code):
            if name in ("self", "cls") or name not in frame.f_locals:
                continue
            value = frame.f_locals[name]
            if type(value) not in (dict, list, set, bytearray):
                continue
            evidence[name] = (_object_id(value), capture_state(value, name))
        return evidence

    @staticmethod
    def _changed_arguments(evidence, frame) -> dict[str, dict[str, str]]:
        """In-place changes visible through the original object, with entry and exit state."""
        changes = {}
        for name, (object_id, before) in evidence.items():
            if name not in frame.f_locals:
                continue
            value = frame.f_locals[name]
            if _object_id(value) != object_id:
                continue
            after = capture_state(value, name)
            if before != after:
                changes[name] = {"before": before, "after": after}
        return changes

    @classmethod
    def _finish_mutable_argument_evidence(cls, entry: Node, frame) -> None:
        """Record only in-place changes visible through the original object."""
        entry.input_changes.update(
            cls._changed_arguments(entry.__dict__.get("_mutable_argument_evidence", {}), frame)
        )

    def begin_test(self, root: str, code=None, partition: str = "") -> None:
        """Make ``root`` (a pytest node id) the root of the addresses that follow.

        ``code`` is the test function's code object: its own frame is the root
        itself. ``partition`` keys the per-function rolling digests.
        """
        self._test_root = root
        self._test_code = code
        self._root_counts = {}
        self.frame_prefix = partition

    @staticmethod
    def _entry_segment(entry: Node | _Shadow | None) -> str:
        return entry.__dict__.get("_segment", "") if isinstance(entry, Node) else ""

    def _address_key(self, code) -> tuple[int, str]:
        entry = self._address_keys.get(_object_id(code))
        if entry is not None:
            return entry[1]
        name = f"{self._source_id(code.co_filename)}:{code.co_qualname}"
        key = (self._function_ids.setdefault(name, next(self._function_sequence)), name)
        # Code equality ignores the source path. Keep the object to prevent ID reuse.
        self._address_keys[_object_id(code)] = (code, key)
        return key

    def _next_address(self, code, parent, key, name):
        """Number siblings by function ID and preserve the external call path."""
        if parent is None:
            seen = self._root_counts
            base = self._test_root
        else:
            parent, base = parent[0], parent[1]
            if isinstance(parent, _Shadow):
                if parent.seen is None:
                    parent.seen = {}
                seen = parent.seen
            else:
                seen = parent.__dict__.setdefault("_seen", {})
        number = seen.get(key, 0) + 1
        seen[key] = number
        root_test = parent is None and code is self._test_code and number == 1 and base
        if not self.build_tree:
            address = next(self._address_sequence)
            if root_test:
                text = base
            else:
                text = f"{base}/{name}#{number}" if base else f"{name}#{number}"
            self._addresses[address] = text
            return address, ""
        segment = f"{name}#{number}"
        return (base if root_test else f"{base}/{segment}" if base else segment), segment

    def _new_node(self, code, frame, frame_id: str, *, detailed: bool = False) -> Node:
        source_id, module, line, file, callsite = self._metadata(code, frame)
        try:
            arguments = self._arguments(code, frame, detailed=detailed)
        except Exception:
            arguments = {}
        try:
            with self._no_ceiling(code):
                argument_fps = self._argument_fingerprints(code, frame, entering=True)
        except Exception:
            argument_fps = {}
        node = Node(
            name=code.co_qualname,
            in_=arguments,
            in_fp=argument_fps,
            module=module,
            file=file,
            source_id=source_id,
            line=line,
            callsite=callsite,
            frame_id=frame_id,
        )
        node.__dict__["_fid"] = _object_id(frame)
        node.__dict__["_code"] = code
        node.__dict__["_mutable_argument_evidence"] = self._mutable_argument_evidence(
            code, frame
        )
        return node

    def _new_shadow(
        self,
        code,
        frame,
        address: int,
        *,
        preserve_children: bool = False,
    ) -> _Shadow:
        return _Shadow(
            code=code,
            fid=_object_id(frame),
            address=address,
            preserve_children=preserve_children,
        )

    @staticmethod
    def _entry_fid(entry: Node | _Shadow) -> int:
        return entry.fid if isinstance(entry, _Shadow) else entry.__dict__.get("_fid", -1)

    def _entry_frame_id(self, entry: Node | _Shadow) -> str:
        return self._addresses[entry.address] if isinstance(entry, _Shadow) else entry.frame_id

    def _attach(self, node: Node, stack: tuple) -> None:
        if not stack:
            self.roots.append(node)
        else:
            stack[0][0].children.append(node)

    def _focus_matches(self, frame_id: str, segment: str) -> bool:
        if not self.focus_frame:
            return False
        if self.focus_frame.endswith("#*"):
            return segment.startswith(self.focus_frame[:-1])
        return frame_id == self.focus_frame

    def _timing_parent(self, frame):
        caller = frame.f_back
        while caller is not None:
            state = self._invocations.get(_object_id(caller))
            known = state.receiver if state is not None else None
            owned = (state is not None and state.frame is caller) or (known is not None and known[0] is caller)
            parent = state.timing if owned else None
            if parent is not None and parent.active_since is not None:
                return parent
            caller = caller.f_back
        return None

    def _start_capture(self, code, frame, frame_id, identity, at, node=None):
        parent_fid = None
        stack = _stack.get()
        if self.call_stream is not None:
            if getattr(self.call_stream, "_invocation_owners", None) is None:
                self.call_stream._invocation_owners = self._invocations
            if stack:
                caller = frame.f_back
                fid = _object_id(caller)
                parent_state = self._invocations.get(fid)
                known = parent_state.receiver if parent_state is not None else None
                if (caller is not None and known is not None and known[0] is caller
                        and self._entry_fid(stack[0][0]) == fid):
                    parent_fid = fid
        timing = CallTiming(at)
        parent_state = self._invocations.get(parent_fid) if parent_fid is not None else None
        parent = parent_state.timing if parent_state is not None else None
        if parent is None or parent.active_since is None:
            parent = self._timing_parent(frame)
        timing.resume(at, parent)
        state = self._invocation(_object_id(frame))
        state.timing = timing
        state.frame = frame
        if self.call_stream is None:
            return
        with self._no_ceiling(code):
            inputs = (
                node.in_fp
                if node is not None
                else self._argument_fingerprints(code, frame, True, parent_fid)
            )
        function = f"{self.frame_prefix}{identity}"
        if function not in self.call_stream.locations:
            self.call_stream.locations[function] = (
                self._display_path(code.co_filename), code.co_firstlineno
            )
        deep = bool(self.deep_functions) and (
            "*" in self.deep_functions
            or code.co_name in self.deep_functions
            or code.co_qualname in self.deep_functions
            or identity in self.deep_functions
        )
        # Only the first N calls of a function keep detail; the rest keep fingerprints.
        detail_address = frame_id
        if self.call_stream.full_tests and type(frame_id) is int:
            detail_address = self._addresses[frame_id]
        detail = self.call_stream.note_call(function, deep, detail_address)
        if detail and not self.build_tree and node is None:
            evidence = self._mutable_argument_evidence(code, frame)
            if evidence:
                state.mutable = evidence
        preview = None
        if detail:
            preview = node.in_ if node is not None else self._arguments(code, frame)
        if deep and code not in self._deep_codes:
            if not self._global_lines:
                mon = sys.monitoring
                mon.set_local_events(self._tool_id, code, mon.events.LINE)
            self._deep_codes.add(code)
        self.call_stream.start(frame, frame_id, function, inputs, preview, parent_fid,
                               deep=deep, detail=detail)

    def _finish_timing(self, frame, at):
        state = self._invocations.get(_object_id(frame))
        timing = state.timing if state is not None else None
        if state is not None:
            state.timing = None
        if timing is not None:
            timing.pause(at)
            return timing, at
        return None

    @staticmethod
    def _set_node_timing(node, timing):
        if timing is not None:
            node.timing = timing
            node.ms = timing["elapsed_ms"]

    def child_processes(self):
        with self._child_count_lock:
            return {"fork_calls": self._fork_calls,
                    "launch_attempts_seen": self._launch_attempts if _launch_audit_error is None else None,
                    "audit_error": _launch_audit_error, "note": CHILD_PROCESS_NOTE}

    def callback_failures(self):
        entries = [
            {"exception": key[0], "message": key[1], "function": key[2],
             "event": key[3], "loss": key[4], "address": key[5], "count": count}
            for key, count in self._callback_failure_counts.items()
        ]
        return {"total": sum(item["count"] for item in entries), "entries": entries}

    def _callback_failed(self, code, event, error, frame):
        address = self.call_stream.frame_address(frame) if self.call_stream is not None else None
        def note(error, loss):
            kind = type(error)
            text = capture_error(error)
            prefix = kind.__name__ + ": "
            message = text[len(prefix):] if text.startswith(prefix) else text
            key = (kind.__module__ + "." + kind.__qualname__, message,
                   code.co_qualname, event, loss, address)
            self._callback_failure_counts[key] = self._callback_failure_counts.get(key, 0) + 1

        note(error, "remaining capture for this call")
        try:
            fid = _object_id(frame)
            stack = _stack.get()
            frames = []
            cursor = stack
            while cursor:
                saved, cursor = cursor
                frames.append(saved)
            frames.reverse()
            entries = [saved[0] for saved in frames if self._entry_fid(saved[0]) == fid]
            state = self._invocations.get(fid)
            suspended = state.suspended_entry if state is not None else None
            if state is not None:
                state.root = _INHERIT_ROOT
                state.suspended_entry = None
            if suspended is not None:
                entries.append(suspended)
            traceback = error.__traceback__
            while traceback is not None:
                if traceback.tb_frame.f_code.co_filename == __file__:
                    entry = traceback.tb_frame.f_locals.get("entry")
                    if isinstance(entry, (Node, _Shadow)) and self._entry_fid(entry) == fid:
                        entries.append(entry)
                traceback = traceback.tb_next
            parent_stack = ()
            for saved in frames:
                if self._entry_fid(saved[0]) != fid:
                    parent_stack = (saved, parent_stack)
            _stack.set(parent_stack)
            children = parent_stack[0][0].children if parent_stack else self.roots
            for entry in entries:
                if isinstance(entry, _Shadow):
                    self._addresses.pop(entry.address, None)
                    # Keep completed children even when their parent's event failed.
                    for child in entry.children:
                        if not any(known is child for known in children):
                            children.append(child)
            self._release_frame(fid)
            if self.call_stream is not None:
                with self.call_stream.lock:
                    self.call_stream.active.pop(fid, None)
                    self.call_stream.deep.pop(fid, None)
        except BaseException as cleanup_error:
            kind = type(cleanup_error)
            if not isinstance(cleanup_error, Exception) and not (kind.__name__ == "PanicException" and kind.__module__ == "pyo3_runtime"):
                raise
            note(cleanup_error, "call bookkeeping could not be restored")

    def _on_start(self, code, offset):
        try:
            if self._pending_cleanup_ids or getattr(_cleanup_local, "pending", ()):
                self._drain_generator_cleanup(sys._getframe(1).f_back, advanced=True)
            if self.call_stream is not None and not self.call_stream.keeping_details:
                self._halt()
                return
            if get_ident() == self._quiet_thread:
                return  # LDR's own sending thread is never recorded
            mon = sys.monitoring
            if not self._in_scope(code.co_filename):
                if self._skip(code) or not self._boundary_wanted(code):
                    # Not recorded: switched off at its first event, for the whole run.
                    return mon.DISABLE
                self._start_boundary(code, sys._getframe(1))
                # This code can be called directly from the project on another invocation.
                return
            if self._skip(code):
                return mon.DISABLE
            try:
                frame = sys._getframe(1)
            except Exception:
                return
            state = self._invocations.get(_object_id(frame))
            reference = state.generator if state is not None else None
            if reference is not None:
                self._retire_generator(_object_id(frame), reference)
            at = perf_counter_ns()
            stack = _stack.get()
            parent = stack[0] if stack else None
            key, identity = self._address_key(code)
            frame_id, segment = self._next_address(code, parent, key, identity)
            if not self.build_tree:
                entry = self._new_shadow(code, frame, frame_id)
                self._start_capture(code, frame, frame_id, identity, at)
                _push_stack(entry, self._addresses[frame_id], stack)
                return
            focused = self._focus_matches(frame_id, segment)
            entry = self._new_node(code, frame, frame_id, detailed=focused)
            entry.__dict__["_segment"] = segment
            self._attach(entry, stack)
            self.n_nodes += 1
            if focused:
                self.inspection_matches += 1
            self._start_capture(code, frame, frame_id, identity, at, entry)
            _push_stack(entry, frame_id, stack)
        except BaseException as error:
            kind = type(error)
            if not isinstance(error, Exception) and not (kind.__name__ == "PanicException" and kind.__module__ == "pyo3_runtime"):
                raise
            self._callback_failed(code, 'PY_START', error, sys._getframe(1))

    def _boundary_wanted(self, code) -> bool:
        """Whether boundary capture records calls into this code outside the project.

        Decided once per code object from its module, never from who called it, so
        a switched-off function cannot be one the project calls on another run.
        """
        if self.boundaries is None:
            return False
        wanted = self._boundary_code.get(code)
        if wanted is None:
            module = sys._getframe(2).f_globals.get("__name__")
            wanted = type(module) is str and any(
                module == selected or module.startswith(selected + ".")
                for selected in self.boundary_modules
            )
            self._boundary_code[code] = wanted
        return wanted

    def _start_boundary(self, code, frame):
        caller = frame.f_back
        if caller is None or not self._in_scope(caller.f_code.co_filename):
            return
        module = frame.f_globals.get("__name__")  # already known to be a wanted module
        address = self.call_stream.frame_address(caller)
        if type(address) is int:
            address = self._addresses[address]
        source = self._display_path(caller.f_code.co_filename)
        site = {
            "file": redact(source)[0],
            "line": caller.f_lineno,
            "frame_id": redact(address)[0] if address is not None else None,
        }
        locals_ = frame.f_locals
        bindings = (
            (name, locals_[name]) for name in self._argument_names(code) if name in locals_
        )
        self.boundaries.start(_object_id(frame), module, code.co_qualname, site, bindings)

    @staticmethod
    def _state_locals(frame) -> dict[str, str]:
        captured: dict[str, str] = {}
        for name, value in frame.f_locals.items():
            if name in ("self", "cls") or name.startswith("__"):
                continue
            captured[name] = capture_state(value, name)
        return captured

    @staticmethod
    def _state_changes(before: dict[str, str], after: dict[str, str]) -> list[dict[str, str]]:
        changes = []
        for name in sorted(set(before) | set(after)):
            left = before.get(name, "<unset>")
            right = after.get(name, "<deleted>")
            if left != right:
                changes.append({"name": name, "before": left, "after": right})
        return changes

    def _append_state_step(
        self,
        entry: Node,
        code,
        line: int,
        before: dict[str, str],
        after: dict[str, str],
    ) -> None:
        statement = redact_source_line(linecache.getline(code.co_filename, line).strip())
        entry.state_steps.append(
            {
                "line": line,
                "statement": statement,
                "changes": self._state_changes(before, after),
            }
        )

    def _capture_state_transition(self, code, frame, next_line: int | None) -> None:
        if not self.focus_frame:
            return
        matched = self._matching_stack(frame)
        if matched is None:
            return
        entry = matched[1]
        if not isinstance(entry, Node) or not self._focus_matches(
            entry.frame_id, self._entry_segment(entry)
        ):
            return
        current = self._state_locals(frame)
        previous = entry.__dict__.get("_state_locals")
        previous_line = entry.__dict__.get("_state_line")
        if previous is not None and previous_line is not None:
            self._append_state_step(entry, code, previous_line, previous, current)
        entry.__dict__["_state_locals"] = current
        entry.__dict__["_state_line"] = next_line

    def _on_line(self, code, line_number):
        try:
            if not self._in_scope(code.co_filename) or self._skip(code):
                return sys.monitoring.DISABLE
            try:
                frame = sys._getframe(1)
            except Exception:
                return
            if self.call_stream is not None and self.call_stream.store.capture_lines:
                self.call_stream.record_line(_object_id(frame), line_number)
            if code in self._deep_codes:
                self.call_stream.record_deep(frame, line_number, "line")
            if self.focus_frame:
                self._capture_state_transition(code, frame, line_number)
        except BaseException as error:
            kind = type(error)
            if not isinstance(error, Exception) and not (kind.__name__ == "PanicException" and kind.__module__ == "pyo3_runtime"):
                raise
            self._callback_failed(code, 'LINE', error, sys._getframe(1))

    def _matching_stack(self, frame, suspend=False) -> tuple[tuple, Node | _Shadow, str | None] | None:
        stack = _stack.get()
        original = stack
        fid = _object_id(frame)
        while stack:
            saved, parent = stack
            entry = saved[0]
            if self._entry_fid(entry) == fid:
                if stack is not original:
                    self.truncated = True
                root = saved[2]
                if suspend:
                    self._invocation(fid).root = root
                return parent, entry, root
            stack = parent
        return None

    def _track_generator(self, frame):
        fid = _object_id(frame)
        state = self._invocation(fid)
        if state.generator is not None:
            return
        generator = _frame_generator(frame)
        if generator is None:
            return
        owner = ref(self)
        def gone(reference):
            recorder = owner()
            current = recorder._invocations.get(fid) if recorder is not None else None
            if recorder is not None and not recorder._forked and current is not None and current.generator is reference:
                origin = sys._getframe(1)
                pending = getattr(_cleanup_local, "pending", None)
                if pending is None:
                    pending = _cleanup_local.pending = []
                # Never mutate recorder dictionaries from a weakref callback:
                # a signature walk may be iterating those very dictionaries.
                pending.append((owner, fid, reference, get_ident(), _object_id(origin), origin.f_lasti,
                                _gc_epochs[-1] if _gc_epochs else None))
        state.generator = ref(generator, gone)
        self._generator_ids.add(fid)

    def _drain_generator_cleanup(self, frame=None, *, advanced=False, collected=None):
        queued = getattr(_cleanup_local, "pending", ())
        if (self._forked or _gc_epochs or getattr(_cleanup_local, "draining", False)
                or not (queued or self._pending_cleanup_ids)):
            return
        if _fingerprint_module._stats_lock._is_owned():
            return  # normal capture takes stream -> stats, never stats -> stream
        # GC callbacks can re-enter Python even while monitoring callbacks are
        # suppressed. Preserve the dictionaries an in-progress reader observes.
        cursor = sys._getframe(1)
        while cursor is not None:
            if cursor.f_code is _fingerprint_module._compute_details.__code__:
                return
            cursor = cursor.f_back
        _cleanup_local.draining = True
        try:
            _cleanup_local.pending = []
            for owner, fid, reference, thread, origin, instruction, epoch in queued:
                recorder = owner()
                if recorder is self:
                    state = self._invocations.get(fid)
                    if state is not None and state.generator is reference:
                        state.pending_cleanup = (reference, thread, origin, instruction, epoch)
                        self._pending_cleanup_ids.add(fid)
                elif recorder is not None and not recorder._forked:
                    _cleanup_local.pending.append((owner, fid, reference, thread, origin, instruction, epoch))
            thread = get_ident()
            for fid in tuple(self._pending_cleanup_ids):
                state = self._invocations.get(fid)
                pending = state.pending_cleanup if state is not None else None
                if pending is None:
                    continue
                reference, owner, origin, instruction, epoch = pending
                if owner != thread:
                    continue
                if epoch is not None and epoch in _gc_completed:
                    pass  # finalizers of this exact collection have completed
                elif collected is not None:
                    continue
                elif frame is None or _object_id(frame) != origin:
                    continue
                elif advanced and frame.f_lasti == instruction:
                    continue  # still inside a user weakref callback at the same opcode
                self._retire_generator(fid, reference)
        finally:
            _cleanup_local.draining = False

    def _retire_generator(self, fid, reference=None):
        if self._forked:
            return
        stream_lock = self.call_stream.lock if self.call_stream is not None else _NO_CONTEXT
        with stream_lock, self._lifetime_lock:
            state = self._invocations.get(fid)
            pending = state.pending_cleanup if state is not None else None
            if pending is not None and pending[0] is reference:
                state.pending_cleanup = None
                self._pending_cleanup_ids.discard(fid)
            if reference is not None and (state is None or state.generator is not reference):
                return
            entry = state.suspended_entry if state is not None else None
            if isinstance(entry, Node):
                timing = state.timing
                if timing is not None:
                    self._set_node_timing(entry, timing.snapshot(perf_counter_ns(), complete=False))
            if self.call_stream is not None:
                active = self.call_stream.active.pop(fid, None)
                deep = self.call_stream.deep.pop(fid, None)
                if active is not None:
                    self.call_stream.retired.append((active, state.sizes if state is not None and state.sizes is not None else (), deep))
            self._release_frame(fid)

    def _on_c_return(self, code, offset, callable_, arg):
        try:
            self._closed_c_call(callable_, arg)
            self._drain_generator_cleanup(sys._getframe(1))
        except BaseException as error:
            kind = type(error)
            if not isinstance(error, Exception) and not (kind.__name__ == "PanicException" and kind.__module__ == "pyo3_runtime"):
                raise
            self._callback_failed(code, "C_RETURN", error, sys._getframe(1))

    def _closed_c_call(self, callable_, arg):
        # CPython 3.13 can close a suspended generator without a Python return
        # or unwind event. Keep the record explicitly unfinished, without keeping
        # its dead frame ID active.
        import types
        if callable_ is types.GeneratorType.close:
            generator = arg
        elif type(callable_) is types.BuiltinMethodType and callable_.__name__ == "close":
            generator = callable_.__self__
        else:
            return
        if type(generator) is not types.GeneratorType or generator.gi_frame is not None:
            return
        for fid in tuple(self._generator_ids):
            state = self._invocations.get(fid)
            reference = state.generator if state is not None else None
            current = self._invocations.get(fid)
            if reference is not None and reference() is generator and current is state:
                self._retire_generator(fid, reference)

    def _release_frame(self, fid):
        """Release this invocation's recorder-owned data after evidence is transferred."""
        queued = getattr(_cleanup_local, "pending", ())
        if queued:
            _cleanup_local.pending = [item for item in queued if item[0]() is not self or item[1] != fid]
        self._pending_cleanup_ids.discard(fid)
        self._generator_ids.discard(fid)
        state = self._invocations.pop(fid, None)
        if state is not None:
            entry = state.suspended_entry
            if isinstance(entry, _Shadow):
                self._addresses.pop(entry.address, None)
            state.release()

    def _close(self, code, frame, timing, *, error=None, return_value=None):
        try:
            return self._close_frame(code, frame, timing, error=error, return_value=return_value)
        finally:
            self._release_frame(_object_id(frame))

    def _close_frame(self, code, frame, timing, *, error=None, return_value=None):
        matched = self._matching_stack(frame)
        if matched is None:
            state = self._invocations.get(_object_id(frame))
            if state is not None:
                state.sizes = state.immutable = state.receiver = state.mutable = None
            return
        parent_stack, entry, root = matched
        node_retained = isinstance(entry, Node)
        if isinstance(timing, tuple) and (node_retained or error is not None):
            timing = timing[0].snapshot(timing[1], complete=True)
        frame_id = entry.frame_id if node_retained else self._addresses[entry.address]
        stream = self.call_stream
        out = out_fp = None
        if error is None:
            if node_retained or (stream is not None and stream.detail_for(frame)):
                out = capture(return_value)
            if node_retained or stream is not None:
                with self._no_ceiling(code):
                    details = fingerprint_details(return_value)
                    out_fp = details[0]
                if details.visited:
                    self._note_walk(frame, "exit", None, details)
                self._charge(code, details.visited)
        if isinstance(entry, Node) and self._focus_matches(
            entry.frame_id, self._entry_segment(entry)
        ):
            self._capture_state_transition(code, frame, None)
        if isinstance(entry, Node):
            self._finish_mutable_argument_evidence(entry, frame)
        state = self._invocations.get(self._entry_fid(entry))
        if state is not None:
            state.suspended_entry = None
        _stack.set(parent_stack)
        changes = None
        if state is not None and not isinstance(entry, Node):
            saved, state.mutable = state.mutable, None
            if saved:
                changes = self._changed_arguments(saved, frame)
        if self.call_stream is not None:
            with self._no_ceiling(code):
                exit_fps = self._argument_fingerprints(code, frame)
            self.call_stream.close(
                frame,
                frame_id,
                exit_fps,
                out_fp,
                error,
                out,
                timing,
                return_value,
                shape_of(return_value) if error is None else None,
                changes,
                sizes=self._take_sizes(frame), root=root,
            )

        if isinstance(entry, _Shadow):
            del self._addresses[entry.address]
            if error is None:
                for child in entry.children:
                    _mark_handled(child)
                    if entry.preserve_children:
                        self._attach(child, parent_stack)
                return
            try:
                arguments = self._arguments(code, frame)
            except Exception:
                arguments = {}
            source_id, module, line, file, callsite = self._metadata(code, frame)
            promoted = Node(
                name=code.co_qualname,
                in_=arguments,
                error=error,
                module=module,
                file=file,
                source_id=source_id,
                line=line,
                callsite=callsite,
                children=entry.children,
                frame_id=frame_id,
            )
            self._set_node_timing(promoted, timing)
            self._attach(promoted, parent_stack)
            return

        self._set_node_timing(entry, timing)
        entry.out = out
        entry.out_fp = out_fp
        entry.error = error
        if error is None:
            for child in entry.children:
                _mark_handled(child)

    def _on_return(self, code, offset, retval):
        try:
            if not self._in_scope(code.co_filename):
                if self._skip(code) or not self._boundary_wanted(code):
                    return sys.monitoring.DISABLE
                self.boundaries.close(_object_id(sys._getframe(1)), retval)
                return
            if self._skip(code):
                return sys.monitoring.DISABLE
            frame = sys._getframe(1)
            timing = self._finish_timing(frame, perf_counter_ns())
            if code in self._deep_codes:
                self.call_stream.record_deep(frame, None, "return")
            self._close(code, frame, timing, return_value=retval)
        except BaseException as error:
            kind = type(error)
            if not isinstance(error, Exception) and not (kind.__name__ == "PanicException" and kind.__module__ == "pyo3_runtime"):
                raise
            self._callback_failed(code, 'PY_RETURN', error, sys._getframe(1))

    def _on_yield(self, code, offset, retval):
        try:
            if not self._in_scope(code.co_filename) or self._skip(code):
                return sys.monitoring.DISABLE  # boundary capture does not follow yields
            try:
                frame = sys._getframe(1)
            except Exception:
                return
            state = self._invocations.get(_object_id(frame))
            timing = state.timing if state is not None else None
            if timing is not None:
                timing.pause(perf_counter_ns())
            if code in self._deep_codes:
                self.call_stream.record_deep(frame, None, "yield")
            if state is not None:
                state.frame = None
            matched = self._matching_stack(frame, True)
            if matched is None:
                return
            parent_stack, entry, root = matched
            state = self._invocation(_object_id(frame))
            state.suspended_entry = entry
            receiver, state.receiver = state.receiver, None
            if receiver is not None:
                try:
                    held = ref(receiver[1])
                except TypeError:
                    held = None
                state.suspended_receiver = (held, receiver[2])
            self._track_generator(frame)
            _stack.set(parent_stack)
        except BaseException as error:
            kind = type(error)
            if not isinstance(error, Exception) and not (kind.__name__ == "PanicException" and kind.__module__ == "pyo3_runtime"):
                raise
            self._callback_failed(code, 'PY_YIELD', error, sys._getframe(1))

    def _on_resume(self, code, offset):
        try:
            if not self._in_scope(code.co_filename) or self._skip(code):
                return sys.monitoring.DISABLE
            self._resumed(code, sys._getframe(1))
        except BaseException as error:
            kind = type(error)
            if not isinstance(error, Exception) and not (kind.__name__ == "PanicException" and kind.__module__ == "pyo3_runtime"):
                raise
            self._callback_failed(code, 'PY_RESUME', error, sys._getframe(1))

    def _on_throw(self, code, offset, _exception):
        try:
            # PY_THROW cannot be switched off per code object.
            if self._in_scope(code.co_filename) and not self._skip(code):
                self._resumed(code, sys._getframe(1))
        except BaseException as error:
            kind = type(error)
            if not isinstance(error, Exception) and not (kind.__name__ == "PanicException" and kind.__module__ == "pyo3_runtime"):
                raise
            self._callback_failed(code, 'PY_THROW', error, sys._getframe(1))

    def _resumed(self, code, frame):
        fid = _object_id(frame)
        state = self._invocations.get(fid)
        if state is None:
            return
        state.pending_cleanup = None
        self._pending_cleanup_ids.discard(fid)
        if state.timing is not None:
            state.frame = frame
        receiver, state.suspended_receiver = state.suspended_receiver, None
        if receiver is not None:
            held, skipped = receiver
            state.receiver = (frame, held() if held is not None else None, skipped)
        if code in self._deep_codes:
            self.call_stream.resume_deep(frame)
        timing = state.timing
        if timing is not None:
            timing.resume(perf_counter_ns(), self._timing_parent(frame))
        entry, state.suspended_entry = state.suspended_entry, None
        if entry is not None:
            address = self._entry_frame_id(entry)
            root, state.root = state.root, _INHERIT_ROOT
            if root is _INHERIT_ROOT:
                root = root_of(address) if "::" in address else None
            _push_stack(entry, address, _stack.get(), root)

    def _on_unwind(self, code, offset, exc):
        try:
            if not self._in_scope(code.co_filename):
                # PY_UNWIND cannot be switched off per code object.
                if self.boundaries is not None and self._boundary_code.get(code):
                    self.boundaries.close(_object_id(sys._getframe(1)), exc, raised=True)
                return
            if self._skip(code):
                return
            frame = sys._getframe(1)
            timing = self._finish_timing(frame, perf_counter_ns())
            if code in self._deep_codes:
                self.call_stream.record_deep(frame, None, "unwind")
            self._close(code, frame, timing, error=capture_error(exc))
        except BaseException as error:
            kind = type(error)
            if not isinstance(error, Exception) and not (kind.__name__ == "PanicException" and kind.__module__ == "pyo3_runtime"):
                raise
            self._callback_failed(code, 'PY_UNWIND', error, sys._getframe(1))

    def _claim_tool_id(self) -> int:
        mon = sys.monitoring
        candidates = [
            getattr(mon, "PROFILER_ID", 2),
            3,
            4,
            getattr(mon, "OPTIMIZER_ID", 5),
        ]
        errors = []
        for tool_id in dict.fromkeys(candidates):
            try:
                mon.use_tool_id(tool_id, "ldr")
                return tool_id
            except ValueError as exc:
                errors.append(str(exc))
        raise RuntimeError(
            "LDR could not acquire a sys.monitoring slot; stop another active profiler "
            "or coverage/debugging tool first. " + "; ".join(errors)
        )

    def start(self) -> None:
        if self._forked or _forked_process:
            return
        _recorders.add(self)
        unsupported = python_version_message()
        if unsupported:
            raise RuntimeError(unsupported)
        if self.deep_functions and self.call_stream is None:
            raise RuntimeError("deep capture requires SQLite trace storage")
        if self.boundary_modules:
            if self.call_stream is None or self.call_stream.boundaries is None:
                raise RuntimeError("boundary capture requires SQLite trace storage")
            self.boundaries = self.call_stream.boundaries
        mon = sys.monitoring
        tool_id = self._claim_tool_id()
        self._tool_id = tool_id
        events = mon.events
        callbacks = {
            events.PY_START: self._on_start,
            events.PY_RETURN: self._on_return,
            events.PY_YIELD: self._on_yield,
            events.PY_RESUME: self._on_resume,
            events.PY_THROW: self._on_throw,
            events.PY_UNWIND: self._on_unwind,
        }
        if sys.version_info >= (3, 13):
            callbacks[events.C_RETURN] = self._on_c_return
        self._global_lines = bool(
            self.focus_frame
            or (self.call_stream is not None and self.call_stream.store.capture_lines)
        )
        if self._global_lines or self.deep_functions:
            callbacks[events.LINE] = self._on_line
        try:
            for event, callback in callbacks.items():
                mon.register_callback(tool_id, event, callback)
            mon.set_events(
                tool_id,
                sum(event for event in callbacks if (self._global_lines or event != events.LINE) and event != events.C_RETURN)
                | (events.CALL if events.C_RETURN in callbacks else 0),
            )
            self._registered_events = list(callbacks)
        except Exception:
            try:
                mon.set_events(tool_id, 0)
                for event in callbacks:
                    mon.register_callback(tool_id, event, None)
            finally:
                mon.free_tool_id(tool_id)
                self._tool_id = None
            raise
        if self.call_stream is not None:
            self.call_stream.preview_of = self._late_preview
            self.call_stream._callback_failures = self.callback_failures
            self.call_stream._child_processes = self.child_processes
            self._quiet_thread = self.call_stream.flusher_ident
        self._active = True
        _install_child_audit()

    def _fold(self, nodes: list[Node]) -> list[Node]:
        """Replace generator-expression and lambda calls by their children."""
        result: list[Node] = []
        for node in nodes:
            node.children = self._fold(node.children)
            if node.name.rsplit(".", 1)[-1] in self._FOLDED:
                result.extend(node.children)
            else:
                result.append(node)
        return result

    def finalize(self, success: bool, escaped_exception: BaseException | None = None) -> None:
        self.roots = self._fold(self.roots)
        if success:
            for root in self.roots:
                _mark_handled(root)
            return

    def stop(self) -> None:
        if not self._active or self._tool_id is None:
            return
        mon = sys.monitoring
        tool_id = self._tool_id
        mon.set_events(tool_id, 0)
        if not self._global_lines:
            for code in self._deep_codes:
                mon.set_local_events(tool_id, code, 0)
        self._deep_codes.clear()
        for event in self._registered_events:
            mon.register_callback(tool_id, event, None)
        mon.free_tool_id(tool_id)
        self._active = False
        self._tool_id = None
        self._registered_events.clear()
        _stack.set(())
        stopped = perf_counter_ns()
        for fid, state in tuple(self._invocations.items()):
            entry = state.suspended_entry
            if isinstance(entry, Node) and entry.out is None and entry.error is None:
                entry.out = "<suspended>"
                timing = state.timing
                if timing is not None:
                    self._set_node_timing(entry, timing.snapshot(stopped, complete=False))
        for fid in tuple(self._invocations):
            self._release_frame(fid)
        self._addresses.clear()
