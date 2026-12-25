"""Run ownership survives publication errors and overlapping runs."""
import json
from pathlib import Path
from unittest.mock import patch

from ldr.cli import _write_result
from ldr.sink import _write_died_result
from ldr import machine


def test_normal_publication_keeps_authoritative_result_on_latest_replace_failure(tmp_path, capsys):
    original = __import__("os").replace
    def replace(source, destination):
        if Path(destination) == tmp_path / "latest/result.json":
            raise PermissionError("held result")
        return original(source, destination)
    payload = {"status": {"run_id": "new"}, "findings": []}
    with patch("os.replace", replace):
        _write_result("new run", payload, str(tmp_path))
    assert json.loads((tmp_path / "runs/new/result.json").read_text())["status"]["run_id"] == "new"
    error = capsys.readouterr().err
    assert "new" in error and "result.json" in error and "held result" in error


def test_abnormal_publication_keeps_authoritative_result_on_latest_replace_failure(tmp_path, capsys):
    original = __import__("os").replace
    def replace(source, destination):
        if Path(destination) == tmp_path / "latest/result.json":
            raise PermissionError("held result")
        return original(source, destination)
    with patch("os.replace", replace):
        _write_died_result(str(tmp_path), {"run_id": "dead"}, "died")
    assert json.loads((tmp_path / "runs/dead/result.json").read_text())["status"]["run_id"] == "dead"
    error = capsys.readouterr().err
    assert "dead" in error and "result.json" in error and "held result" in error


def test_machine_facts_are_attached_by_run_id(tmp_path):
    for run in ("first", "second"):
        _write_result(run, {"status": {"run_id": run}}, str(tmp_path))
    report = machine.Report()
    report.facts.update(owner="first", python={"version": "test", "venv": None})
    machine.save(str(tmp_path), report, run_id="first")
    first = json.loads((tmp_path / "runs/first/result.json").read_text())
    second = json.loads((tmp_path / "runs/second/result.json").read_text())
    latest = json.loads((tmp_path / "latest/result.json").read_text())
    assert first["status"]["machine"]["facts"]["owner"] == "first"
    assert "machine" not in second["status"]
    assert latest["status"]["run_id"] == "second"
    assert "machine" not in latest["status"]


def test_older_run_cannot_replace_newer_result(tmp_path):
    import sqlite3
    with sqlite3.connect(tmp_path / "traces.sqlite3") as connection:
        connection.execute("CREATE TABLE runs (id TEXT, started_ns INTEGER)")
        connection.executemany("INSERT INTO runs VALUES (?,?)", [("older", 1), ("newer", 2)])
    for run in ("newer", "older"):
        _write_result(run, {"status": {"run_id": run}}, str(tmp_path))
    assert json.loads((tmp_path / "latest/result.json").read_text())["status"]["run_id"] == "newer"
    assert json.loads((tmp_path / "latest/result.json").read_text())["status"]["run_id"] == "newer"
    assert json.loads((tmp_path / "runs/older/result.json").read_text())["status"]["run_id"] == "older"


def test_overlapping_runs_keep_their_own_machine_facts(tmp_path):
    import concurrent.futures
    import threading
    first_written, second_written = threading.Event(), threading.Event()
    def first():
        _write_result("first", {"status": {"run_id": "first"}}, str(tmp_path))
        first_written.set()
        second_written.wait()
        report = machine.Report()
        report.facts.update(owner="first", python={"version": "test", "venv": None})
        machine.save(str(tmp_path), report, run_id="first")
    def second():
        first_written.wait()
        _write_result("second", {"status": {"run_id": "second"}}, str(tmp_path))
        report = machine.Report()
        report.facts.update(owner="second", python={"version": "test", "venv": None})
        machine.save(str(tmp_path), report, run_id="second")
        second_written.set()
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        a, b = pool.submit(first), pool.submit(second)
        a.result()
        b.result()
    for run in ("first", "second"):
        payload = json.loads((tmp_path / "runs" / run / "result.json").read_text())
        assert payload["status"]["machine"]["facts"]["owner"] == run
    assert json.loads((tmp_path / "latest/result.json").read_text())["status"]["run_id"] == "second"
