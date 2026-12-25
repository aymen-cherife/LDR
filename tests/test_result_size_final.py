"""The final published JSON stays bounded after every producer writes."""
import json
import os
from ldr import machine
from ldr.cli import _write_result


def test_large_status_is_kept_whole_under_its_run(tmp_path):
    payload = {"status": {"run_id": "large", "ok": True, "exit_code": 0,
                          "native_failures": {"total": 400, "entries": [
                              {"exception": "RuntimeError", "message": "message" * 30, "count": 1}
                              for _ in range(400)]}},
               "findings": []}
    _write_result("large", payload, str(tmp_path))
    text = (tmp_path / "latest/result.json").read_text()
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
    text = (tmp_path / "latest/result.json").read_text()
    assert len(text) < 30_000
    reference = json.loads(text)["summary"]["full_result"]
    full = json.loads((tmp_path / reference["path"]).read_text())
    assert full["status"]["machine"]["facts"]["processes_detail"] == report.facts["processes_detail"]


def test_result_reader_expands_references_and_rejects_wrong_owner(tmp_path):
    import pytest
    from ldr.store import read_result
    payload = {"status": {"run_id": "owner", "message": "x" * 40_000}}
    _write_result("owner", payload, str(tmp_path))
    assert read_result(tmp_path / "latest/result.json")["status"] == payload["status"]
    full = tmp_path / "runs/owner/result.json"
    changed = json.loads(full.read_text())
    changed["status"]["run_id"] = "another"
    full.write_text(json.dumps(changed))
    with pytest.raises(ValueError, match="another run"):
        read_result(tmp_path / "latest/result.json")


def test_current_result_without_a_summary_reference_is_readable(tmp_path):
    from ldr.store import read_result
    payload = {"status": {"run_id": "old"}, "summary": None}
    path = tmp_path / "latest/result.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload))
    assert read_result(path) == payload


def test_owning_file_preserves_sections_before_preview_trimming(tmp_path):
    from ldr.store import read_result
    index = {"frames": [{"id": number, "text": "x" * 900} for number in range(80)],
             "functions": [], "total": 80, "truncated": False}
    payload = {"status": {"run_id": "full-sections", "ok": True, "exit_code": 0},
               "frame_index": index}
    _write_result("whole sections", payload, str(tmp_path))
    short = json.loads((tmp_path / "latest/result.json").read_text())
    full = json.loads((tmp_path / "runs/full-sections/result.json").read_text())
    assert full["frame_index"] == index
    assert len((tmp_path / "latest/result.json").read_text()) < 30_000
    assert short["summary"]["full_result"]["path"] == os.path.join("runs", "full-sections", "result.json")
    assert read_result(tmp_path / "latest/result.json")["frame_index"] == index


def test_sections_without_a_stored_run_id_still_have_a_complete_file(tmp_path):
    from ldr.store import read_result
    findings = [{"text": "x" * 1000, "index": index} for index in range(80)]
    _write_result("without a store", {"status": {"ok": False}, "findings": findings}, str(tmp_path))
    short = json.loads((tmp_path / "latest/result.json").read_text())
    path = tmp_path / short["summary"]["full_result"]["path"]
    assert path.is_file()
    assert json.loads(path.read_text())["findings"] == findings
    assert read_result(tmp_path / "latest/result.json")["findings"] == findings
    assert len((tmp_path / "latest/result.json").read_text()) < 30_000


def test_machine_merge_preserves_full_sections_and_their_preview(tmp_path):
    from ldr.store import read_result
    index = {"frames": [{"id": number, "text": "x" * 900} for number in range(80)],
             "functions": [], "total": 80, "truncated": False}
    _write_result("whole sections", {"status": {"run_id": "merged-sections"}, "frame_index": index}, str(tmp_path))
    before = json.loads((tmp_path / "latest/result.json").read_text())["frame_index"]
    report = machine.Report(facts={"python": {"version": "test", "venv": None}})
    machine.save(str(tmp_path), report, run_id="merged-sections")
    short = json.loads((tmp_path / "latest/result.json").read_text())
    full = tmp_path / short["summary"]["full_result"]["path"]
    assert short["summary"]["full_result"]["characters"] == len(full.read_text())
    assert short["frame_index"] == before
    assert read_result(tmp_path / "latest/result.json")["frame_index"] == index
    assert len((tmp_path / "latest/result.json").read_text()) < 30_000
