"""The final published JSON stays bounded after every producer writes."""
import json
from ldr import machine
from ldr.cli import _write_result


def test_large_status_is_kept_whole_under_its_run(tmp_path):
    payload = {"status": {"run_id": "large", "ok": True, "exit_code": 0,
                          "native_failures": {"total": 400, "entries": [
                              {"exception": "RuntimeError", "message": "message" * 30, "count": 1}
                              for _ in range(400)]}},
               "findings": []}
    _write_result("large", payload, str(tmp_path))
    text = (tmp_path / "last.json").read_text()
    assert len(text) < 30_000
    short = json.loads(text)
    reference = short["summary"]["full_result"]
    full = json.loads((tmp_path / reference["path"]).read_text())
    assert full["status"] == payload["status"]
    assert reference["characters"] >= 30_000


def test_machine_merge_cannot_break_the_size_contract(tmp_path):
    _write_result("small", {"status": {"run_id": "merged", "ok": True, "exit_code": 0}},
                  str(tmp_path))
    report = machine.Report()
    report.facts.update(python={"version": "test", "venv": None},
                        processes_detail=[{"name": "worker" * 30, "pid": n} for n in range(400)])
    machine.save(str(tmp_path), report, run_id="merged")
    text = (tmp_path / "last.json").read_text()
    assert len(text) < 30_000
    reference = json.loads(text)["summary"]["full_result"]
    full = json.loads((tmp_path / reference["path"]).read_text())
    assert full["status"]["machine"]["facts"]["processes_detail"] == report.facts["processes_detail"]


def test_result_reader_expands_references_and_rejects_wrong_owner(tmp_path):
    import pytest
    from ldr.store import read_result
    payload = {"status": {"run_id": "owner", "message": "x" * 40_000}}
    _write_result("owner", payload, str(tmp_path))
    assert read_result(tmp_path / "last.json")["status"] == payload["status"]
    full = tmp_path / "runs/owner/last.json"
    changed = json.loads(full.read_text())
    changed["status"]["run_id"] = "another"
    full.write_text(json.dumps(changed))
    with pytest.raises(ValueError, match="another run"):
        read_result(tmp_path / "last.json")


def test_legacy_result_without_a_summary_reference_remains_readable(tmp_path):
    from ldr.store import read_result
    payload = {"status": {"run_id": "old"}, "summary": None}
    path = tmp_path / "last.json"
    path.write_text(json.dumps(payload))
    assert read_result(path) == payload
