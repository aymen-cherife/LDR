"""Compare the evidence of two successive runs of orders, toolz or attrs.

--a can be a checkout or a saved JSON dump. With no --b, print the dump.
With both sides, print the first raw-byte difference and all five verdict counts.
"""

from __future__ import annotations

import argparse
import itertools
import marshal
import struct
import re
import json
import os
import sqlite3
import sys
import tempfile
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import overhead
from dump_run import TABLES, dump

COMMON = """
def c1_same(value):
    return value

def c1_changed(value):
    return VALUE

def c1_incomparable(api_key):
    return None

def c1_path():
    return PATH(11)
"""
VERSION = {"first": ("13", "c1_old"), "second": ("17", "c1_new")}
VERDICTS = ("same", "changed", "new", "missing", "not compared")


def source(version, *, pytest, library="toolz"):
    value, path = VERSION[version]
    common = COMMON.replace("VALUE", value).replace("PATH", path)
    common += f"\ndef {path}(value):\n    return value\n"
    if pytest:
        stage = "removed" if version == "first" else "added"
        result = common + f"""
from toolz import merge, take

def test_c1_toolz_operations():
    assert merge(dict(a=1), dict(b=2)) == dict(a=1, b=2)
    assert list(take(2, [1, 2, 3])) == [1, 2]

def test_c1_shared():
    assert c1_same(3) == 3
    assert c1_changed(7) == {value}
    assert c1_path() == 11
    assert c1_incomparable("test-fixture") is None

def test_c1_{stage}():
    assert c1_same(5) == 5
"""
        if library == "attrs":
            result = result.replace("from toolz import merge, take", "from attrs import define, evolve")
            result = result.replace("def test_c1_toolz_operations():\n    assert merge(dict(a=1), dict(b=2)) == dict(a=1, b=2)\n    assert list(take(2, [1, 2, 3])) == [1, 2]", "def test_c1_attrs_operations():\n    @define\n    class Item:\n        number: int\n    assert evolve(Item(1), number=2).number == 2")
        return result
    return common + '\nc1_same(3)\nc1_changed(7)\nc1_path()\nc1_incomparable("test-fixture")\n'


def capture_other_checkout(checkout, work, name, root):
    """Use that revision's own commands and result readers for a reference."""
    checkout = Path(checkout).resolve()
    provider = checkout / "evaluation" / "same_records.py"
    if not provider.is_file():
        raise FileNotFoundError(f"Selected checkout has no record gate: {provider}")
    from ldr import processes
    output = processes.check_output(
        [sys.executable, str(provider), "--a", str(checkout), "--only", name, "--work", str(work)],
        cwd=checkout, env=overhead.environment(checkout, root), text=True)
    lines = output.splitlines()
    if len(lines)>1:
        print("\n".join(lines[:-1]), file=sys.stderr)
    return json.loads(lines[-1])[name]


def run_and_dump(name, fixture, checkout, work=None):
    root, _, traced = fixture
    if work is not None and Path(checkout).resolve() != Path(__file__).resolve().parents[1]:
        return capture_other_checkout(checkout, work, name, root)
    env = overhead.environment(Path(checkout).resolve(), root)
    env["PYTHONHASHSEED"] = "0"
    is_pytest = name in ("toolz", "attrs")
    path = root / ({"toolz":"toolz/tests/test_ldr_c1_records.py", "attrs":"tests/test_ldr_c3_records.py"}.get(name,"app.py"))
    if is_pytest:
        # The upstream suite samples randomness and hashes identity-based objects.
        # Use actual library code with deterministic inputs for byte-level comparison.
        traced = traced[:4] + [path.relative_to(root).as_posix()] + traced[traced.index("--"): ]
    original = path.read_bytes() if path.exists() else None
    prefix = b"" if is_pytest else original
    overhead.clean(root)
    try:
        for version in ("first", "second"):
            path.write_bytes(prefix + source(version, pytest=is_pytest, library=name).encode())
            overhead.timed(traced, root, env)
        result = dump(root, include_records=True, include_verdicts=True)
        result["raw_tables"] = raw_tables(root)
        return result
    finally:
        if original is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(original)


def result_body(fixture, before, after):
    """Report environment independently from the result of comparing the calls."""
    before, after = (dict(side["records"]) for side in (before, after))
    for side in (before, after):
        side["status"] = dict(side["status"])
    old, new = (side["status"].pop("environment", None) for side in (before, after))
    if old != new:
        print(json.dumps({"fixture": fixture, "section": "environment", "before": old, "after": new}))
    return before, after


def _raw_bytes(value):
    if isinstance(value, bytes):
        return value
    if isinstance(value, dict) and set(value) == {"blob_hex"}:
        return bytes.fromhex(value["blob_hex"])
    if isinstance(value, str):
        return value.encode("utf-8", "surrogatepass")
    return json.dumps(value, separators=(",", ":"), ensure_ascii=True,
                      default=lambda cell: {"blob_hex": cell.hex()}).encode()


# Only clock values at these exact payload paths are excluded. All surrounding
# JSON bytes, including whitespace and key order, remain part of the comparison.
CLOCK_FIELDS = {
    ("calls", "payload", "ms"),
    ("calls", "payload", "timing", "elapsed_ms"),
    ("calls", "payload", "timing", "children_ms"),
    ("calls", "payload", "timing", "own_ms"),
    ("calls", "payload", "timing", "suspended_ms"),
    ("stream_summary", "summary", "previous_load_s"),
    ("stream_calls", "payload", "elapsed_ms"),
    ("stream_calls", "payload", "timing", "elapsed_ms"),
    ("stream_calls", "payload", "timing", "children_ms"),
    ("stream_calls", "payload", "timing", "own_ms"),
    ("stream_calls", "payload", "timing", "suspended_ms"),
}


def _without_clocks(table, column, cell, counts):
    if (table, column) not in {(field[0], field[1]) for field in CLOCK_FIELDS}:
        return _raw_bytes(cell)
    raw = _raw_bytes(cell)
    try:
        text = raw.decode("utf-8")
        decoder = json.JSONDecoder()
        spans = []

        def whitespace(index):
            while index < len(text) and text[index] in " \t\r\n":
                index += 1
            return index

        def value(index, path):
            index = whitespace(index)
            if (table, column, *path) in CLOCK_FIELDS:
                _, end = decoder.raw_decode(text, index)
                spans.append((index, end, ".".join((table, column, *path))))
                return end
            if text[index] == "{":
                index = whitespace(index + 1)
                while text[index] != "}":
                    key, index = decoder.raw_decode(text, index)
                    index = whitespace(index)
                    if text[index] != ":":
                        raise ValueError("invalid object")
                    index = whitespace(value(index + 1, (*path, key)))
                    if text[index] != ",":
                        break
                    index = whitespace(index + 1)
                if text[index] != "}":
                    raise ValueError("invalid object")
                return index + 1
            if text[index] == "[":
                index = whitespace(index + 1)
                while text[index] != "]":
                    index = whitespace(value(index, (*path, "[]")))
                    if text[index] != ",":
                        break
                    index = whitespace(index + 1)
                if text[index] != "]":
                    raise ValueError("invalid array")
                return index + 1
            return decoder.raw_decode(text, index)[1]

        if whitespace(value(0, ())) != len(text):
            raise ValueError("trailing JSON")
        for _, _, field in spans:
            counts[field] = counts.get(field, 0) + 1
        for start, end, _ in reversed(spans):
            text = text[:start] + "<clock>" + text[end:]
        return text.encode("utf-8")
    except (ValueError, UnicodeError, IndexError, TypeError):
        return raw


MARSHAL_COLUMNS = {("call_records", "parts")}
_GROUP_START = re.compile(rb"<id-order group ([0-9]+)\.\.([0-9]+)>")
_GROUP_END = b"</id-order group>"


def _without_id_groups(raw, counts):
    # Replace only explicitly bounded groups. Unbalanced text stays untouched.
    cursor = 0
    pieces = []
    while True:
        start = _GROUP_START.search(raw, cursor)
        if not start:
            pieces.append(raw[cursor:])
            return b"".join(pieces)
        depth = 1
        pos = start.end()
        while depth:
            child = _GROUP_START.search(raw, pos)
            end = raw.find(_GROUP_END, pos)
            if end < 0:
                return raw
            if child and child.start() < end:
                depth += 1
                pos = child.end()
            else:
                depth -= 1
                pos = end + len(_GROUP_END)
        pieces.extend((raw[cursor:start.start()], start.group(), _GROUP_END))
        counts["labelled_id_order_spans"] = counts.get("labelled_id_order_spans", 0) + 1
        cursor = pos


def _marshal_equal(left, right, seen=None):
    if type(left) is not type(right):
        return False
    if seen is None:
        seen = set()
    pair = (id(left), id(right))
    if pair in seen:
        return True
    seen.add(pair)
    kind = type(left)
    if kind is float:
        return struct.pack("<d", left) == struct.pack("<d", right)
    if kind is complex:
        return struct.pack("<dd", left.real, left.imag) == struct.pack("<dd", right.real, right.imag)
    if kind in (tuple, list, set, frozenset):
        return len(left) == len(right) and all(_marshal_equal(a, b, seen) for a, b in zip(left, right))
    if kind is dict:
        return len(left) == len(right) and all(_marshal_equal(a, c, seen) and _marshal_equal(b, d, seen)
                    for (a, b), (c, d) in zip(left.items(), right.items()))
    if kind in (type(None), bool, int, str, bytes, type(Ellipsis), type(NotImplemented)):
        return left == right
    return False


def first_differing_row(table, before, after, columns, exclusions=None):
    """Compare actual SQL cells, never decoded marshal or JSON equivalence."""
    if exclusions is None:
        exclusions = {}
    for index, (left, right) in enumerate(itertools.zip_longest(before, after)):
        if left == right and table not in {field[0] for field in CLOCK_FIELDS}:
            continue
        present = left if left is not None else right
        key = dict(zip(columns[:2], present[:2]))
        if left is None or right is None:
            return {"table": table, "row": index, "key": key, "column": "__row__",
                    "before_hex": None if left is None else _raw_bytes(left).hex(),
                    "after_hex": None if right is None else _raw_bytes(right).hex()}
        for column, a, b in zip(columns, left, right):
            clean_a = _without_clocks(table, column, a, exclusions)
            clean_b = _without_clocks(table, column, b, exclusions)
            if (table, column) in MARSHAL_COLUMNS and clean_a != clean_b:
                try:
                    equal = _marshal_equal(marshal.loads(clean_a), marshal.loads(clean_b))
                except (ValueError, TypeError, EOFError):
                    equal = False
                if equal:
                    name = f"marshal_equal.{table}.{column}"
                    detail = exclusions.setdefault(name, {"count": 0, "before_hex": clean_a.hex(), "after_hex": clean_b.hex()})
                    detail["count"] += 1
                    continue
            if (table, column) not in MARSHAL_COLUMNS:
                clean_a = _without_id_groups(clean_a, exclusions)
                clean_b = _without_id_groups(clean_b, exclusions)
            if clean_a != clean_b:
                return {"table": table, "row": index, "key": key, "column": column,
                        "before_hex": _raw_bytes(a).hex(), "after_hex": _raw_bytes(b).hex()}
    return None


def raw_tables(directory):
    """Keep selected evidence columns byte-for-byte; omit no payload fields."""
    with sqlite3.connect(Path(directory) / ".ldr" / "traces.sqlite3") as connection:
        run, = connection.execute("SELECT id FROM runs ORDER BY started_ns DESC LIMIT 1").fetchone()
        result = {}
        for table, (columns, order) in TABLES.items():
            if table == 'value_sizes':
                from ldr.sqlite_store import value_size_rows
                rows = value_size_rows(connection, run)
            else:
                rows = connection.execute(f"SELECT {columns} FROM {table} WHERE run_id = ? ORDER BY {order}", (run,))
            result[table] = {
                "columns": [name.strip() for name in columns.split(",")],
                "rows": [[{"blob_hex": cell.hex()} if isinstance(cell, bytes) else cell for cell in row] for row in rows],
            }
        return result


def _summary_differences(before, after, path=""):
    if isinstance(before, dict) and isinstance(after, dict):
        for key in sorted(before.keys() | after.keys()):
            yield from _summary_differences(before.get(key), after.get(key), f"{path}.{key}" if path else key)
    elif before != after:
        yield {"field": path, "before": before, "after": after}


def compare_raw_tables(name, before, after):
    exclusions = {".".join(field): 0 for field in CLOCK_FIELDS}
    summaries = []
    old_summary = before.get("stream_summary", {}).get("rows", [])
    new_summary = after.get("stream_summary", {}).get("rows", [])
    for old, new in itertools.zip_longest(old_summary, new_summary):
        try:
            a = json.loads(_raw_bytes(old[-1])) if old else None
            b = json.loads(_raw_bytes(new[-1])) if new else None
            summaries.extend(_summary_differences(a, b, "stream_summary"))
        except (ValueError, TypeError):
            if old != new:
                summaries.append({"field": "stream_summary", "before": old, "after": new})
    for item in summaries:
        print(json.dumps({"fixture": name, "non_gating": item}, default=str))
    old_calls = before.get("stream_calls", {}).get("rows", [])
    new_calls = after.get("stream_calls", {}).get("rows", [])
    for old, new in itertools.zip_longest(old_calls, new_calls):
        if not old or not new or old[:2] != new[:2]:
            continue
        try:
            left, right = (json.loads(_raw_bytes(row[-1])) for row in (old, new))
            for field in sorted(CLOCK_FIELDS):
                if field[:2] != ("stream_calls", "payload"):
                    continue
                a, b = left, right
                for part in field[2:]:
                    a = a.get(part) if isinstance(a, dict) else None
                    b = b.get(part) if isinstance(b, dict) else None
                if a != b:
                    print(json.dumps({"fixture": name, "non_gating": {"field": ".".join(field),
                        "key": old[:2], "before": a, "after": b}}))
        except (ValueError, TypeError):
            pass
    for table in sorted(before.keys() | after.keys()):
        if table == "stream_summary":
            continue
        old, new = before.get(table, {}), after.get(table, {})
        difference = first_differing_row(table, old.get("rows", []), new.get("rows", []),
                                          old.get("columns", new.get("columns", [])), exclusions)
        if difference:
            print(json.dumps({"fixture": name, "excluded_clock_values": exclusions}))
            print(json.dumps({"fixture": name, **difference}))
            return difference
    print(json.dumps({"fixture": name, "excluded_clock_values": exclusions}))
    return None


def compare(name, before, after):
    valid = True
    for key in ("before", "after"):
        side = before if key == "before" else after
        counts = Counter(row[2] for row in side["verdicts"])
        print(json.dumps({"fixture": name, "checkout": key, "verdicts": {v: counts[v] for v in VERDICTS}}))
        valid &= all(counts[v] for v in VERDICTS)
    if "result.json" in before and "result.json" in after:
        left = before["result.json"].get("records", {}).get("status", {})
        right = after["result.json"].get("records", {}).get("status", {})
        for item in _summary_differences(left, right, "result.json.status"):
            print(json.dumps({"fixture": name, "non_gating": item}, default=str))
    if "raw_tables" in before or "raw_tables" in after:
        if compare_raw_tables(name, before.get("raw_tables", {}), after.get("raw_tables", {})):
            return False
    for section in sorted(before.keys() | after.keys()):
        if section == "raw_tables" or ("raw_tables" in before and (section in before["raw_tables"] or section == "result.json")):
            continue
        old, new = before.get(section), after.get(section)
        if old == new:
            continue
        if section == "result.json" and old is not None and new is not None:
            old, new = result_body(name, old, new)
        elif isinstance(old, dict) and isinstance(new, dict):
            old, new = old.get("records", old), new.get("records", new)
        if old == new:
            continue
        if isinstance(old, list) and isinstance(new, list):
            for index, (left, right) in enumerate(itertools.zip_longest(old, new)):
                if left != right:
                    print(json.dumps({"fixture": name, "table": section, "row": index,
                                      "key": (left or right)[:2],
                                      "before_hex": _raw_bytes(left).hex(),
                                      "after_hex": _raw_bytes(right).hex()}))
                    return False
        else:
            valid = False
            print(json.dumps({"fixture": name, "section": section, "before": old, "after": new}))
            return False
    return valid


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--a", required=True, type=Path)
    parser.add_argument("--b", type=Path)
    parser.add_argument("--work", default=os.path.join(tempfile.gettempdir(), "ldr-overhead"))
    parser.add_argument("--only", nargs="+", choices=("orders", "toolz", "attrs"), default=("orders", "toolz"))
    args = parser.parse_args()
    saved = json.loads(args.a.read_text(encoding="utf-8-sig")) if args.a.is_file() else {}
    results = {}
    valid = True
    for name in args.only:
        fixture = overhead.build(Path(args.work), name)
        before = saved[name] if saved else run_and_dump(name, fixture, args.a, Path(args.work))
        if args.b:
            after = run_and_dump(name, fixture, args.b, Path(args.work))
            valid &= compare(name, before, after)
        else:
            results[name] = before
            valid &= all(any(row[2] == verdict for row in before["verdicts"]) for verdict in VERDICTS)
    if not args.b:
        print(json.dumps(results, separators=(",", ":")))
    return 0 if valid else 1


if __name__ == "__main__":
    sys.exit(main())
