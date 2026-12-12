"""The previous run of the same target, and the comparison recorded during execution.

Every run is compared with the previous run of the same target (n against n-1):

* a pytest run is compared with the latest earlier pytest run that shares test node ids with
  it. Tests in both runs are compared; the others are listed as "not compared";
* any other run is compared with the latest earlier run of exactly the same command (runner,
  target, arguments and ``--only``; the scope LDR infers is not part of it).

The recorder loads the previous run's signatures once and looks them up in memory.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

from .store import invocation_key

KEEP_RUNS = 2  # runs kept per target; [tool.ldr.storage] keep_runs changes it
VARIED_RUNS = 2  # the two consecutive runs of identical files that the note speaks of
VARIED_NOTE = "also varied across {runs} runs with no edit"

_ROOT = re.compile(r"(?:[^/:]+/)*[^/]*?::[^/]*")


def encode_node_id(node_id: str) -> str:
    """Keep the file path, and percent-encode ``%``, ``/`` and ``#`` after it.

    Those characters separate the segments of an address, so they must not
    appear inside the test's own segment.
    """
    path, separator, rest = node_id.partition("::")
    rest = rest.replace("%", "%25").replace("/", "%2F").replace("#", "%23")
    return path + separator + rest


def root_of(frame_id: str) -> str:
    """The test at the front of a call's address (``path::name``), or the address itself."""
    match = _ROOT.match(frame_id)
    return match.group(0) if match else frame_id


def _skipped(status: dict) -> bool:
    """Detail reruns are not n-1; partial recordings remain evidence."""
    return bool(status.get("rerun"))


def _candidates(connection, run_id: str):
    row = connection.execute("SELECT invocation, started_ns FROM runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        return None, []
    invocation = json.loads(row[0])
    earlier = connection.execute(
        "SELECT id, invocation, status FROM runs WHERE status IS NOT NULL AND id != ? "
        "AND (started_ns < ? OR (started_ns = ? AND id < ?)) ORDER BY started_ns DESC, id DESC",
        (run_id, row[1], row[1], run_id),
    ).fetchall()
    return invocation, earlier


def script_run(connection, run_id: str) -> str | None:
    """For a script (not pytest): the latest earlier run of exactly the same command. A pytest run
    chooses its previous run once it has collected its tests (``run_for_tests``)."""
    invocation, earlier = _candidates(connection, run_id)
    if invocation is None or invocation.get("runner") == "pytest":
        return None
    key = invocation_key(invocation)
    for other, text, status in earlier:
        candidate = json.loads(text)
        if not _skipped(json.loads(status)) and invocation_key(candidate) == key:
            return other if candidate.get("signature_version", 1) == invocation.get("signature_version", 1) else None
    return None


def incompatible_reference(connection, run_id: str, reference_id: str) -> str | None:
    rows = connection.execute("SELECT id, invocation FROM runs WHERE id IN (?, ?)", (run_id, reference_id)).fetchall()
    invocations = {row[0]: json.loads(row[1]) for row in rows}
    if run_id not in invocations or reference_id not in invocations:
        return None
    old = invocations[reference_id].get("signature_version", 1)
    current = invocations[run_id].get("signature_version", 1)
    return f"signature format v{old} is incompatible with v{current}" if old != current else None


def incompatible_previous(connection, run_id: str) -> str | None:
    """Explain an incompatible immediately preceding matching recording, if any."""
    invocation, earlier = _candidates(connection, run_id)
    if invocation is None:
        return None
    runner = invocation.get("runner")
    mine = tests_of(connection, run_id) if runner == "pytest" else None
    for other, text, status in earlier:
        if _skipped(json.loads(status)):
            continue
        candidate = json.loads(text)
        if runner == "pytest":
            theirs = tests_of(connection, other)
            shared = mine & theirs
            if not shared:
                shared = {node for node in theirs if re.match(r"gw\d+/", node) and node.split("/", 1)[1] in mine}
            if candidate.get("runner") != "pytest" or not shared:
                continue
        elif invocation_key(candidate) != invocation_key(invocation):
            continue
        old = candidate.get("signature_version", 1)
        current = invocation.get("signature_version", 1)
        if old != current:
            return f"signature format v{old} is incompatible with v{current}"
        return None
    return None


class Previous:
    """The signatures of the previous run's calls, by address, held in memory.

    Loaded in one query, so that a call asks a dict and never SQLite. ``roots`` limits it to the
    tests (or the one test of a rerun) that both runs have; a call outside them is not compared.
    """

    def __init__(self, run_id: str, table: dict, roots=None, functions=(), coverage=()):
        self.run_id = run_id
        self.table = table
        self.functions = functions
        self.coverage = coverage
        self.roots = frozenset(roots) if roots is not None else None

    def covers(self, frame_id: str, root=None) -> bool:
        """Whether this call is in the part of the previous run that is compared."""
        return self.roots is None or (root if root is not None else root_of(frame_id)) in self.roots

    def gap_reason(self, frame_id, root=None):
        reasons = []
        for gap in self.coverage:
            scope = gap.get("root")
            if scope is not None and (root if root is not None else root_of(frame_id)) != scope:
                continue
            if gap.get("missing_only") and frame_id in self.table:
                continue
            reasons.append(gap["reason"])
        return "; ".join(reasons) if reasons else None

    def signature(self, frame_id: str):
        entry = self.table.get(frame_id)
        return entry[0] if entry is not None else None

    def addresses(self):
        return self.table.keys()

    def __len__(self) -> int:
        return len(self.table)


def load(connection, run_id: str, roots=None) -> Previous:
    """Read the previous run's (address, signature) rows with one query."""
    wanted = frozenset(roots) if roots is not None else None
    names = {}
    table = {}
    rows = connection.execute(
        "SELECT NULL, NULL, NULL, status FROM runs WHERE id=? UNION ALL "
        "SELECT frame_id, signature, function, NULL FROM call_records WHERE run_id=?", (run_id, run_id)
    )
    status = {}
    for address, signature, function, payload in rows:
        if address is None:
            status = json.loads(payload) if payload else {}
        elif wanted is None or root_of(address) in wanted:
            table[address] = (bytes(signature), names.setdefault(function, len(names)))
    coverage = []
    failures = status.get("callback_failures") or {}
    entries = failures.get("entries") or ([{}] if failures.get("total") else [])
    for entry in entries:
        address = entry.get("address")
        scope = root_of(address) if address and _ROOT.match(address) else None
        location = address or "unknown address"
        affected = scope or "entire recording"
        coverage.append({"root": scope, "reason":
            f"previous run lost capture at {location} (affected scope: {affected}; call-address continuity unavailable)"})
    if status.get("coverage_error"):
        coverage.append({"root":None,"reason":
                         "previous run capture coverage unavailable: "+status["coverage_error"]})
    if status.get("died") or status.get("incomplete"):
        failure = status.get("incomplete")
        stopped = (status.get("last_address") or status.get("died_at")
                   or (failure.get("last_address") if type(failure) is dict else None) or "unknown address")
        reason = "died" if status.get("died") else "lost capture"
        coverage.append({"root": None, "missing_only": True,
                         "reason": f"previous run {reason} at {stopped}"})
    return Previous(run_id, table, wanted, tuple(names), tuple(coverage))


def run_for_tests(connection, run_id: str, node_ids, *, replicated=False) -> tuple[str | None, list[str] | None]:
    """Once a pytest run has collected its tests: the latest earlier pytest run that shares a test
    with it, and the (encoded) ids of the tests they share."""
    invocation, earlier = _candidates(connection, run_id)
    if invocation is None:
        return None, None
    mine = set(node_ids)
    for other, text, status in earlier:
        if _skipped(json.loads(status)) or json.loads(text).get("runner") != "pytest":
            continue
        theirs = tests_of(connection, other)
        if replicated:
            shared = {
                node for node in theirs
                if re.match(r"gw\d+/", node) and node.split("/", 1)[1] in mine
            }
        else:
            shared = theirs & mine
        if shared:
            if json.loads(text).get("signature_version", 1) != invocation.get("signature_version", 1):
                return None, None
            return other, [encode_node_id(node) for node in sorted(shared)]
    return None, None


def tests_of(connection, run_id: str) -> set[str]:
    return {node for (node,) in connection.execute("SELECT DISTINCT node_id FROM run_tests WHERE run_id = ?", (run_id,))}


def same_files(before: dict, after: dict) -> bool:
    """Both runs executed the same files with the same content hashes."""
    return bool(before) and before == after


class Comparison:
    """Collect committed verdict counts and merge addresses across recording workers."""

    def __init__(self, previous, files, tests):
        self.previous = previous
        self.files = files
        self.tests = tests
        self.seen = set()
        self.counts = {}
        self.last_address = None
        self.not_compared_reasons = {}

    def record(self, fingerprints):
        for row in fingerprints:
            address, function, verdict = row[1], row[3], row[8]
            self.last_address = address
            if verdict is None:
                continue
            reason = self.previous.gap_reason(address, row[9] if len(row)>9 else None)
            if reason:
                self.not_compared_reasons[reason] = self.not_compared_reasons.get(reason,0)+1
            if verdict != "new":
                self.seen.add(address)
            root = (row[9] if len(row) > 9 and row[9] is not None else root_of(address)) if self.tests is not None else None
            by_function = self.counts.setdefault(root, {})
            key = (function, verdict)
            by_function[key] = by_function.get(key, 0) + 1

    def result(self, files, tests, stopped=None):
        counts = {"compared": 0, "same": 0, "different": 0, "new": 0, "not_compared": 0}
        changed = {}
        result = {"run_id": self.previous.run_id, "error": None}
        if stopped and self.tests is not None:
            # A process can die before pytest flushes the list of tests it started.
            tests = tests | {node for node in self.tests if encode_node_id(node) in self.counts}
        shared = tests & self.tests if self.tests is not None else None
        roots = {encode_node_id(node) for node in shared} if shared is not None else None
        if shared is not None:
            result["tests"] = {
                "compared": len(shared),
                "only_in_this_run": sorted(tests - self.tests),
                "only_in_previous": sorted(self.tests - tests),
            }
        for root, grouped in self.counts.items():
            if roots is not None and root not in roots:
                continue
            for (function, verdict), number in grouped.items():
                key = {"changed": "different", "not compared": "not_compared"}.get(verdict, verdict)
                counts[key] += number
                if verdict != "new":
                    counts["compared"] += number
                if verdict in ("changed", "new"):
                    changed[function] = changed.get(function, 0) + number
        missing = {}
        gap_counts = dict(self.not_compared_reasons)
        if stopped:
            result["stopped"] = {"reason": stopped, "address": self.last_address}
        else:
            for address in self.previous.addresses() - self.seen:
                if roots is None or root_of(address) in roots:
                    reason = self.previous.gap_reason(address)
                    if reason:
                        counts["not_compared"] += 1
                        gap_counts[reason] = gap_counts.get(reason,0)+1
                        continue
                    function = self.previous.functions[self.previous.table[address][1]]
                    missing.setdefault(function, []).append(address)
                    changed[function] = changed.get(function, 0) + 1
        varied = files is not None and same_files(self.files, files)
        result.update(
            counts, missing=sum(map(len, missing.values())), changed=sorted(changed),
            changed_detail={function: [number, number if varied else 0] for function, number in sorted(changed.items())},
            files_unchanged=varied if files is not None else None,
        )
        if gap_counts:
            result["not_compared_reasons"] = [
                {"reason": reason, "count": count} for reason,count in gap_counts.items()]
        return result, missing


def keep_runs(project_root: str) -> int:
    """``[tool.ldr.storage] keep_runs``: how many runs of each target are kept."""
    import tomllib

    try:
        with open(Path(project_root) / "pyproject.toml", "rb") as handle:
            value = tomllib.load(handle).get("tool", {}).get("ldr", {}).get("storage", {}).get("keep_runs", KEEP_RUNS)
    except (OSError, tomllib.TOMLDecodeError):
        return KEEP_RUNS
    return value if type(value) is int and value >= 1 else KEEP_RUNS


_TABLES = (
    "workers", "calls", "stream_budget", "stream_calls", "call_records", "call_lookup",
    "call_records_stage", "call_lookup_stage", "stream_summary", "stream_value_budget",
    "stream_values", "stream_deep_budget", "stream_deep_frames", "stream_deep_steps",
    "stream_boundary_budget", "stream_boundaries", "run_environment", "run_tests", "run_rng",
    "run_sections", "value_sizes", "value_sizes_legacy",
)


def run_tables(connection):
    """Managed evidence tables present in this database, including legacy sizes."""
    present = {row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    return tuple(table for table in _TABLES if table in present)


def doomed(connection, keep: int) -> list[str]:
    """The runs beyond the newest ``keep`` of each target, with the reruns that belong to them.

    A target is a command (runner, target, arguments, ``--only``). A rerun made for detail
    belongs to the run it repeats: it is neither counted nor kept without it.
    """
    groups: dict[str, list[str]] = {}
    reruns: dict[str, list[str]] = {}
    for run_id, text, status in connection.execute(
        "SELECT id, invocation, status FROM runs WHERE status IS NOT NULL ORDER BY started_ns DESC, id DESC"
    ):
        status = json.loads(status)
        if status.get("rerun"):
            reruns.setdefault(status["rerun"].get("of"), []).append(run_id)
        else:
            groups.setdefault(invocation_key(json.loads(text)), []).append(run_id)
    found = [run for runs in groups.values() for run in runs[keep:]]
    found += [rerun for run in found for rerun in reruns.get(run, [])]
    return found


def prune(directory: str, keep: int = KEEP_RUNS) -> list[str]:
    """Delete every run of a target beyond the newest ``keep``. Returns the ids deleted."""
    path = Path(directory, "traces.sqlite3")
    if not path.exists():
        return []
    from .supervisor import read_state
    from .sqlite_store import prepare_writer

    directories = {}
    live = set()
    for directory in path.parent.glob("runs/*"):
        state = read_state(directory)
        if state and (run_id := state.get("store_run_id")):
            if state.get("state") == "finished":
                directories[run_id] = directory
            else:
                live.add(run_id)
    with closing(sqlite3.connect(path, timeout=30)) as connection:
        prepare_writer(connection, busy_timeout=30)
        found = [run_id for run_id in doomed(connection, keep) if run_id not in live]
        if not found:
            return []
        tables = run_tables(connection)
        with connection:
            for chunk in (found[i:i + 200] for i in range(0, len(found), 200)):
                marks = ",".join("?" * len(chunk))
                for table in tables:
                    connection.execute(f"DELETE FROM {table} WHERE run_id IN ({marks})", chunk)
                connection.execute(f"DELETE FROM runs WHERE id IN ({marks})", chunk)
        shrink(connection)
    for run_id in found:
        if directory := directories.get(run_id):
            shutil.rmtree(directory, ignore_errors=True)
    return found


def shrink(connection: sqlite3.Connection) -> bool:
    """Give the pages freed by deleted runs back to the file system. True when it was done.

    A database made with incremental auto-vacuum frees just the empty pages at the end of
    the file. An older database is converted by one VACUUM, which rewrites it once. If
    another process holds the database, the file stays as it is: nothing is lost.
    """
    try:
        if connection.execute("PRAGMA auto_vacuum").fetchone() == (2,):
            connection.execute("PRAGMA incremental_vacuum").fetchall()
        else:
            connection.execute("PRAGMA auto_vacuum = INCREMENTAL")
            connection.execute("VACUUM")
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        return True
    except sqlite3.Error:
        return False
