"""Atomic, invocation-scoped persistence for traces and agent results."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from typing import Any

from .redact import redact_argv

SCHEMA_VERSION = 7


def _portable_path(value: str, root: str) -> str:
    absolute = os.path.realpath(value)
    try:
        if os.path.commonpath((absolute, root)) == root:
            return os.path.relpath(absolute, root).replace(os.sep, "/")
    except ValueError:
        pass
    return absolute


def _portable_argument(value: str, root: str) -> str:
    prefix = ""
    candidate = value
    if "=" in value and value.startswith("-"):
        prefix, candidate = value.split("=", 1)
        prefix += "="
    file_part = candidate.split("::", 1)[0]
    suffix = candidate[len(file_part):]
    if file_part and os.path.exists(file_part):
        return prefix + _portable_path(file_part, root) + suffix
    return value


def invocation_descriptor(
    runner: str,
    target: str,
    arguments: list[str],
    scope: list[str],
    cwd: str | None = None,
    project_root: str | None = None,
    only: list[str] | None = None,
) -> dict[str, Any]:
    cwd = os.path.realpath(cwd or os.getcwd())
    project_root = os.path.realpath(project_root or cwd)
    target_file = target.split("::", 1)[0]
    suffix = target[len(target_file):]
    normalized_target = target
    if os.path.exists(target_file):
        normalized_target = _portable_path(target_file, project_root) + suffix
    from .fingerprint import SIGNATURE_VERSION

    return {
        "signature_version": SIGNATURE_VERSION,
        "runner": runner,
        "target": normalized_target,
        # Credentials on the command line must not be stored or hashed into a key.
        "arguments": [
            _portable_argument(argument, project_root) for argument in redact_argv(arguments)
        ],
        "scope": sorted({_portable_path(path, project_root) for path in scope}),
        # What the user asked to trace with --only. The scope LDR infers is not part of the command.
        "only": sorted({_portable_path(path, project_root) for path in only or ()}),
    }


def invocation_key(descriptor: dict[str, Any]) -> str:
    # The command: runner, target, arguments and --only. The inferred scope is left out, so
    # adding a package to the project does not make the same command a different target.
    command = {key: descriptor.get(key) for key in ("runner", "target", "arguments")}
    command["only"] = descriptor.get("only") or []
    payload = json.dumps(command, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()[:20]


def atomic_json(path: str, payload: Any) -> int:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("ascii")
    return _atomic_bytes(path, (encoded,))


def _atomic_bytes(path, fragments):
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".ldr-", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            written = 0
            for fragment in fragments:
                written += handle.write(fragment)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
        return written
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def merge_machine(path, run_id, facts):
    """Replace the top-level status of a canonical run-owned JSON file."""
    # Do not retain the binary copy while a decoded member tree is alive.
    with open(path, encoding="ascii", newline="") as handle:
        text = handle.read()
    decoder = json.JSONDecoder()
    # Decode one top-level member at a time. Large frame trees are released
    # before the next member and never serialized again.
    if not text.startswith("{"):
        raise ValueError("result is not an object")
    offset = 1
    status = None
    while offset < len(text) and text[offset] != "}":
        key, end = decoder.raw_decode(text, offset)
        if text[end:end+1] != ":":
            raise ValueError("result is not canonical JSON")
        begin = end + 1
        value, end = decoder.raw_decode(text, begin)
        if key == "status":
            status = value
            span = begin, end
        del value
        if text[end:end+1] == "}":
            offset = end
            break
        if text[end:end+1] != ",":
            raise ValueError("result is not canonical JSON")
        offset = end + 1
    if text[offset:] != "}" or type(status) is not dict or status.get("run_id") != run_id:
        raise ValueError("result belongs to another run or is invalid")
    status["machine"] = facts
    replacement = json.dumps(status, sort_keys=True, separators=(",", ":")).encode("ascii")
    begin, end = span
    raw = text.encode("ascii")
    del text
    return _atomic_bytes(path, (memoryview(raw)[:begin], replacement, memoryview(raw)[end:]))


def atomic_text(path: str, text: str) -> None:
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".ldr-", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text.rstrip() + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


from contextlib import contextmanager


@contextmanager
def publication_lock(directory):
    """Serialize result pointers and machine merges across all publishers."""
    latest = os.path.join(directory, "latest")
    os.makedirs(latest, exist_ok=True)
    with open(os.path.join(latest, ".lock"), "a+b") as handle:
        if os.name == "nt":
            import ctypes
            import msvcrt
            from ctypes import wintypes
            class Overlapped(ctypes.Structure):
                _fields_ = [("Internal", ctypes.c_size_t),
                            ("InternalHigh", ctypes.c_size_t),
                            ("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD),
                            ("hEvent", wintypes.HANDLE)]
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            native_handle = wintypes.HANDLE(msvcrt.get_osfhandle(handle.fileno()))
            overlapped = Overlapped()
            kernel.LockFileEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                                          wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(Overlapped)]
            kernel.UnlockFileEx.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                            wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(Overlapped)]
            if not kernel.LockFileEx(native_handle, 2, 0, 1, 0, ctypes.byref(overlapped)):
                raise ctypes.WinError(ctypes.get_last_error())
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                if not kernel.UnlockFileEx(native_handle, 0, 1, 0, ctypes.byref(overlapped)):
                    raise ctypes.WinError(ctypes.get_last_error())
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def publication_error(run_id, path, error):
    import sys
    message = (f"LDR: result publication failed for run {run_id} at {path}: "
               f"{type(error).__name__}: {error}")
    print(message, file=sys.stderr, flush=True)
    return message


def publish_result(directory, name, text, payload, *, full_payload=None):
    """Write owned evidence first, then atomically publish the bounded latest result."""
    import sqlite3
    from pathlib import Path
    from contextlib import closing
    import uuid
    run_id = payload.get("status", {}).get("run_id")
    path = os.path.join(directory, "latest", name + ".json")
    try:
        with publication_lock(directory):
            owned = os.path.join(directory, "runs", run_id or uuid.uuid4().hex)
            path = os.path.join(owned, name + ".json")
            full_characters = atomic_json(path, payload if full_payload is None else full_payload)
            full_path = path
            atomic_text(os.path.join(owned, name + ".txt"), text)
            started = os.stat(full_path).st_mtime_ns
            latest = os.path.join(directory, "latest", name + ".json")
            try:
                with open(latest, encoding="utf-8") as handle:
                    previous_id = json.load(handle).get("status", {}).get("run_id")
            except FileNotFoundError:
                previous_id = None
            previous_started = -1
            database = os.path.join(directory, "traces.sqlite3")
            if os.path.isfile(database):
                with closing(sqlite3.connect(Path(database).resolve().as_uri() + "?mode=ro", uri=True)) as connection:
                    row = connection.execute("SELECT started_ns FROM runs WHERE id=?", (run_id,)).fetchone()
                    if row is not None:
                        started = row[0]
                    row = connection.execute("SELECT started_ns FROM runs WHERE id=?", (previous_id,)).fetchone()
                    if row is not None:
                        previous_started = row[0]
            elif previous_id:
                previous_path = os.path.join(directory, "runs", previous_id, name + ".json")
                if os.path.isfile(previous_path):
                    previous_started = os.stat(previous_path).st_mtime_ns
            if previous_started > started:
                return
            if full_payload is not None:
                payload = dict(payload)
                summary = dict(payload.get("summary") or {})
                payload["summary"] = summary
                summary["full_result"] = {
                    "path": os.path.relpath(full_path, directory),
                    "characters": full_characters}
            path = os.path.join(directory, "latest", name + ".txt")
            atomic_text(path, text)
            path = latest
            atomic_json(path, bounded_result(payload, directory, full_path))
    except (OSError, sqlite3.Error, ValueError) as error:
        return publication_error(run_id or "unknown", path, error)


def bounded_result(payload, directory, full_path):
    """Bound the final mirror; the authoritative run file retains every value."""
    from .summary import LIMIT
    def encoded(value):
        return json.dumps(value, sort_keys=True, separators=(",", ":"))
    original = encoded(payload)
    if len(original) < LIMIT:
        return payload
    short = json.loads(original)
    reference = {"path": os.path.relpath(full_path, directory),
                 "characters": len(original)}
    summary = short.get("summary") or {}
    previous = summary.get("full_result") or {}
    if previous.get("path") == reference["path"]:
        reference["characters"] = previous["characters"]
    short["summary"] = summary
    summary["limit_chars"] = LIMIT
    summary["full_result"] = reference
    moved = []
    summary["moved"] = moved
    while len(encoded(short)) >= LIMIT:
        status = short.get("status", {})
        candidates = [(("status", key), value) for key, value in status.items()
                      if key not in ("run_id", "ok", "exit_code")
                      and not (isinstance(value, dict) and "moved_to" in value)]
        if not candidates:
            candidates = [((key,), value) for key, value in short.items()
                          if key not in ("status", "summary")
                          and not (isinstance(value, dict) and "moved_to" in value)]
        if not candidates:
            return {"status": {key: status[key] for key in ("run_id", "ok", "exit_code") if key in status},
                    "summary": {"limit_chars": LIMIT, "full_result": reference,
                                "moved_parts": len(payload), "moved_characters": len(original)}}
        path, value = max(candidates, key=lambda item: len(encoded(item[1])))
        size = len(encoded(value))
        marker = {"moved_to": reference["path"], "json_path": list(path), "characters": size}
        if isinstance(value, (list, dict)):
            marker["entries"] = len(value)
        if isinstance(value, dict):
            for key in ("total", "name"):
                if key in value and isinstance(value[key], (int, str)):
                    marker[key] = value[key]
        target = short
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = marker
        moved.append({"part": ".".join(path), "characters": size})
    return short


class ResultUnavailable(ValueError):
    """An explicitly referenced result cannot be reconstructed in full."""


def _result_document(payload, directory):
    reference = (payload.get("summary") or {}).get("full_result")
    if reference is None:
        return payload, directory
    run_id = payload.get("status", {}).get("run_id")
    path = os.path.join(directory, reference["path"])
    try:
        with open(path, encoding="utf-8") as handle:
            full = json.load(handle)
    except (OSError, ValueError) as error:
        raise ResultUnavailable(f"Full result for run {run_id} is unavailable at {path}: {error}") from error
    if full.get("status", {}).get("run_id") != run_id:
        raise ResultUnavailable(f"Full result for run {run_id} belongs to another run")
    return full, os.path.dirname(path)


def expand_result(payload, directory):
    """Reconstruct canonical content, or name the unavailable run and section."""
    from contextlib import closing
    from pathlib import Path
    import sqlite3
    full, document_directory = _result_document(payload, directory)
    references = full.get("section_references")
    if references is None:
        return full
    run_id = full.get("status", {}).get("run_id", "unknown")
    if references.get("run_id") != run_id:
        raise ResultUnavailable(f"Result section reference for run {run_id} belongs to another run")
    path = Path(document_directory, references["database"]).resolve()
    result = dict(full)
    try:
        # One read-only snapshot: retention cannot remove half of this result
        # between section reads, and a missing database is never created.
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
            connection.execute("BEGIN")
            if connection.execute("SELECT 1 FROM runs WHERE id=?", (run_id,)).fetchone() is None:
                raise ResultUnavailable(f"Full result for run {run_id} is unavailable: run is not present in {path}")
            for name in references["sections"]:
                if full.get(name) != {"sqlite_section": name}:
                    raise ResultUnavailable(f"Full result for run {run_id} has an invalid section reference {name!r}")
                row = connection.execute("SELECT payload FROM run_sections WHERE run_id=? AND name=?", (run_id, name)).fetchone()
                if row is None:
                    raise ResultUnavailable(f"Full result for run {run_id}: referenced section {name!r} is unavailable in {path}")
                result[name] = json.loads(row[0])
    except (OSError, sqlite3.Error, ValueError) as error:
        if isinstance(error, ResultUnavailable):
            raise
        raise ResultUnavailable(f"Full result for run {run_id} is unavailable in {path}: {error}") from error
    del result["section_references"]
    return result


def read_result(path):
    """Read complete content from a bounded preview or a run-owned result."""
    with open(path, encoding="utf-8") as handle:
        directory = os.path.dirname(os.fspath(path))
        if os.path.basename(directory) == "latest":
            directory = os.path.dirname(directory)
        return expand_result(json.load(handle), directory)
