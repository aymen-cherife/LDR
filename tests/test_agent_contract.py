from __future__ import annotations

import json
import os
import subprocess
import sys

from ldr.node import Node, capture, capture_state
from ldr.tracer import Recorder
from ldr import processes


ROOT = os.path.dirname(os.path.dirname(__file__))


def invoke(tmp_path, *arguments):
    environment = dict(os.environ, PYTHONPATH=ROOT, PYTHONDONTWRITEBYTECODE="1")
    return processes.run(
        [sys.executable, "-m", "ldr.cli", *arguments],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
    )


def test_expected_exception_is_not_a_failed_path(tmp_path):
    (tmp_path / "test_expected.py").write_text(
        "import pytest\n"
        "def reject():\n    raise ValueError('no')\n"
        "def test_reject():\n    with pytest.raises(ValueError):\n        reject()\n"
    )
    result = invoke(tmp_path, "run", "test_expected.py")
    assert result.returncode == 0
    output = (tmp_path / ".ldr" / "latest/result.txt").read_text()
    assert "FAILED PATH" not in output
    assert "handled ValueError" in output


def test_failed_test_preserves_exit_and_writes_machine_result(tmp_path):
    (tmp_path / "test_bad.py").write_text(
        "def calculate(x):\n    return x * 2\n"
        "def test_bad():\n    assert calculate(4) == 9\n"
    )
    result = invoke(tmp_path, "run", "test_bad.py")
    assert result.returncode == 1
    payload = json.loads((tmp_path / ".ldr" / "latest/result.json").read_text())
    assert payload["status"]["exit_code"] == 1
    assert payload["failures"][0]["location"].startswith("test_bad.py:")
    assert "calculate(x=4) -> 8" in (tmp_path / ".ldr" / "latest/result.txt").read_text()


def test_late_exception_is_recorded(tmp_path):
    (tmp_path / "late.py").write_text(
        "def leaf(x):\n    return x\n"
        "def fail():\n"
        "    for x in range(200):\n        leaf(x)\n"
        "    raise RuntimeError('late')\n"
        "fail()\n"
    )
    result = invoke(tmp_path, "run", "late.py")
    assert result.returncode == 1
    output = (tmp_path / ".ldr" / "latest/result.txt").read_text()
    assert "fail() ! RuntimeError: late" in output
    # Still compact. The bound grew from 30 when COMMIT and SCOPE header lines were added,
    # to 34 for the REPRODUCIBILITY and shared-receiver lines, and to 37 for SLOWDOWN
    # and HOT FUNCTIONS (rules 16 and 17: each one states a fact or a gap).
    assert len(output.splitlines()) < 37
    # A default run is not sampled or capped: every call is in SQLite, so no limits to state.
    assert "CAPTURE LIMITS" not in output


def test_caught_overflow_exception_does_not_outrank_later_failure(tmp_path):
    (tmp_path / "mixed.py").write_text(
        "def hot(x):\n"
        "    if x == 150:\n        raise ValueError('expected')\n"
        "    return x\n"
        "def fail():\n"
        "    for x in range(200):\n"
        "        try:\n            hot(x)\n"
        "        except ValueError:\n            pass\n"
        "    raise RuntimeError('actual')\n"
        "fail()\n"
    )
    result = invoke(tmp_path, "run", "mixed.py")
    assert result.returncode == 1
    payload = json.loads((tmp_path / ".ldr" / "latest/result.json").read_text())
    errors = [failure["error"] for failure in payload["failures"]]
    # The failure that ended the run comes first and is ranked first; the exception that was
    # caught earlier in the same function is still listed, after it.
    assert "RuntimeError: actual" in errors[0]
    assert payload["suggestions"][0]["function"] == "fail"


def test_varargs_kwargs_locations_and_secret_redaction(tmp_path):
    (tmp_path / "values.py").write_text(
        "def combine(prefix, *values, **options):\n"
        "    return prefix, values, options\n"
        "combine('x', 1, 2, mode='strict', api_key='very-secret-value')\n"
    )
    result = invoke(tmp_path, "run", "values.py")
    assert result.returncode == 0
    output = (tmp_path / ".ldr" / "latest/result.txt").read_text()
    assert "values=(1, 2)" in output
    assert "options={'api_key': '<secret: by name, 17 chars>', 'mode': 'strict'}" in output
    assert "very-secret-value" not in output
    assert "@ values.py:1" in output


def test_volatile_parent_does_not_hide_child_regression(tmp_path):
    script = tmp_path/'app.py'
    text = 'import random\ndef child(): return VALUE\ndef parent(): return random.random(),child()\nparent()\n'
    script.write_text(text.replace('VALUE', '10'))
    assert invoke(tmp_path, 'run', 'app.py').returncode == 0
    repeated = invoke(tmp_path, 'run', 'app.py')
    assert repeated.returncode == 0
    from ldr.previous import VARIED_NOTE
    assert VARIED_NOTE.format(runs=2) in repeated.stdout
    script.write_text(text.replace('VALUE', '99'))
    result = invoke(tmp_path, 'run', 'app.py')
    assert result.returncode == 0
    payload = json.loads((tmp_path/'.ldr/latest/result.json').read_text())
    changed = payload['status']['reference']['changed']
    assert any('child' in name for name in changed)
    assert any('parent' in name for name in changed)


def test_source_identity_ignores_checkout_display_path(tmp_path):
    a = Recorder(scope=[], project_root=str(tmp_path/'a'))
    b = Recorder(scope=[], project_root=str(tmp_path/'b'))
    assert a._source_id(str(tmp_path/'a/src/calc.py')) == b._source_id(str(tmp_path/'b/src/calc.py'))


def test_project_relative_ids_keep_same_basenames_distinct(tmp_path):
    recorder = Recorder(scope=[str(tmp_path)], project_root=str(tmp_path))
    assert recorder._source_id(str(tmp_path / "src" / "common.py")) == "src/common.py"
    assert recorder._source_id(str(tmp_path / "tests" / "common.py")) == "tests/common.py"


def test_capture_redacts_named_and_nested_secrets():
    assert capture("hello", "password") == "<secret: by name, 5 chars>"
    rendered = capture({"token": "not-secret-name", "access_token": "hidden", "safe": "shown"})
    assert "hidden" not in rendered
    assert "shown" in rendered


def test_focused_capture_surfaces_nested_boolean_state_without_getters():
    class Label:
        def __init__(self):
            self._visible = True
            self._in_layout = False

    class Tick:
        def __init__(self):
            self.label1 = Label()
            self._visible = True
            self.api_key = "never-render-this"

    rendered = capture_state(Tick(), "tick")
    assert "label1._visible=True" in rendered
    assert "label1._in_layout=False" in rendered
    assert "never-render-this" not in rendered


def test_agent_can_select_a_frame_and_inspect_local_state(tmp_path):
    (tmp_path / "test_state.py").write_text(
        "def calculate(x):\n"
        "    total = x + 1\n"
        "    api_key = 'very-secret-value'\n"
        "    total *= 2\n"
        "    return total\n"
        "\n"
        "def test_calculate():\n"
        "    assert calculate(3) == 9\n"
    )

    result = invoke(tmp_path, 'run', 'test_state.py', '--deep=calculate')
    assert result.returncode == 1
    from evidence_readers import read_saved
    frames = json.loads(read_saved(tmp_path).stdout)['frames']
    frame = next(f for f in frames if 'calculate#' in f['frame_id'])
    saved = json.loads(read_saved(tmp_path, frame['frame_id'], limit=frame['observed']).stdout)['frame']
    locals_ = [dict(step['locals']) for step in saved['steps']]
    assert any(values.get('total', {}).get('value') == 4 for values in locals_)
    assert any(values.get('total', {}).get('value') == 8 for values in locals_)
    assert any(values.get('api_key') == {'status':'redacted'} for values in locals_)
    assert saved['observed'] == saved['retained'] == len(saved['steps'])


def test_pytest_collection_does_not_consume_runtime_budget(tmp_path):
    (tmp_path / "helper.py").write_text(
        "def identity(value):\n"
        "    return value\n"
        "for value in range(200):\n"
        "    identity(value)\n"
    )
    (tmp_path / "test_late.py").write_text(
        "import helper\n"
        "def fail_at_runtime():\n"
        "    raise RuntimeError('runtime evidence')\n"
        "def test_late():\n"
        "    fail_at_runtime()\n"
    )

    result = invoke(
        tmp_path,
        "run",
        "test_late.py::test_late",
        "--only",
        str(tmp_path),
    )
    assert result.returncode == 1
    payload = json.loads((tmp_path / ".ldr" / "latest/result.json").read_text())
    assert payload["status"]["trace_truncated"] is False
    assert any(failure["function"] == "fail_at_runtime" for failure in payload["failures"])
    assert "identity" not in (tmp_path / ".ldr" / "latest/result.txt").read_text()


def test_pytest_report_selects_late_failure_over_runtime_attribute_probes(tmp_path):
    (tmp_path / "test_overflow_report.py").write_text(
        "def __getattr__(name):\n"
        "    raise AttributeError(f'expected probe: {name}')\n"
        "def hot(value):\n"
        "    return value + 1\n"
        "def actual_failure():\n"
        "    raise RuntimeError('decisive late failure')\n"
        "def test_overflow_report():\n"
        "    for value in range(100):\n"
        "        hot(value)\n"
        "    actual_failure()\n"
    )

    result = invoke(
        tmp_path,
        "run",
        "test_overflow_report.py::test_overflow_report",
        "--only",
        str(tmp_path),
    )
    assert result.returncode == 1
    payload = json.loads((tmp_path / ".ldr" / "latest/result.json").read_text())
    unhandled = payload["failures"]
    assert any(
        failure["function"] == "actual_failure"
        and "decisive late failure" in failure["error"]
        for failure in unhandled
    )
    assert not any("expected probe" in failure["error"] for failure in unhandled)
    output = (tmp_path / ".ldr" / "latest/result.txt").read_text()
    assert "actual_failure() ! RuntimeError: decisive late failure" in output


def test_every_repeated_call_is_recorded_and_the_late_causal_call_is_in_the_failing_path(tmp_path):
    (tmp_path / "test_hot_then_cause.py").write_text(
        "def hot(value):\n"
        "    return value + 1\n"
        "def calculate(value):\n"
        "    return value * 2\n"
        "def test_hot_then_cause():\n"
        "    for value in range(1000):\n"
        "        hot(value)\n"
        "    assert calculate(3) == 7\n"
    )

    result = invoke(
        tmp_path,
        "run",
        "test_hot_then_cause.py::test_hot_then_cause",
        "--only",
        str(tmp_path),
    )
    assert result.returncode == 1
    payload = json.loads((tmp_path / ".ldr" / "latest/result.json").read_text())
    assert payload["status"]["trace_truncated"] is False
    assert payload["status"]["overflow_transitions"] == 0
    assert payload["status"]["sampled_repetitions"] == 0
    assert payload["frame_index"]["total"] == 1002  # the test, 1000 hot calls, calculate
    hot = next(f for f in payload["frame_index"]["functions"] if f["function"] == "hot")
    assert hot["recorded_calls"] == 1000
    calculate = next(
        function
        for function in payload["frame_index"]["functions"]
        if function["function"] == "calculate"
    )
    assert calculate["sample_frame_ids"] == [
        "test_hot_then_cause.py::test_hot_then_cause/test_hot_then_cause.py:calculate#1"
    ]
    assert "calculate(value=3) -> 6" in (tmp_path / ".ldr" / "latest/result.txt").read_text()


def test_sampled_hot_parent_does_not_discard_novel_causal_child(tmp_path):
    (tmp_path / "test_sampled_parent.py").write_text(
        "def noise(value):\n"
        "    return value\n"
        "def calculate(value):\n"
        "    return value * 2\n"
        "def wrapper(value, causal=False):\n"
        "    if causal:\n"
        "        return calculate(value)\n"
        "    return noise(value)\n"
        "def test_sampled_parent():\n"
        "    for value in range(1000):\n"
        "        wrapper(value)\n"
        "    assert wrapper(3, causal=True) == 7\n"
    )

    result = invoke(
        tmp_path,
        "run",
        "test_sampled_parent.py::test_sampled_parent",
        "--only",
        str(tmp_path),
    )
    assert result.returncode == 1
    payload = json.loads((tmp_path / ".ldr" / "latest/result.json").read_text())
    calculate = next(
        function
        for function in payload["frame_index"]["functions"]
        if function["function"] == "calculate"
    )
    assert calculate["sample_frame_ids"] == [
        "test_sampled_parent.py::test_sampled_parent"
        "/test_sampled_parent.py:wrapper#1001/test_sampled_parent.py:calculate#1"
    ]
    assert "calculate(value=3) -> 6" in (tmp_path / ".ldr" / "latest/result.txt").read_text()


def test_focused_state_history_records_every_step(tmp_path):
    (tmp_path / "state_loop.py").write_text(
        "def accumulate():\n"
        "    total = 0\n"
        "    for value in range(20):\n"
        "        total += value\n"
        "    return total\n"
        "accumulate()\n"
    )
    result = invoke(tmp_path, 'run', 'state_loop.py', '--deep=accumulate')
    assert result.returncode == 0
    from evidence_readers import read_saved
    listing = json.loads(read_saved(tmp_path).stdout)['frames']
    assert len(listing) == 1
    frame = json.loads(read_saved(tmp_path, listing[0]['frame_id'], limit=listing[0]['observed']).stdout)['frame']
    assert frame['observed'] == frame['retained'] == len(frame['steps']) == 43


def test_focused_state_preserves_distinguishing_long_value_suffix(tmp_path):
    prefix = "x" * 120
    (tmp_path / "state_value.py").write_text(
        "def choose():\n"
        f"    value = '{prefix}FIRST'\n"
        f"    value = '{prefix}SECOND'\n"
        "    return value\n"
        "choose()\n"
    )
    result = invoke(tmp_path, 'run', 'state_value.py', '--deep=choose')
    assert result.returncode == 0
    from evidence_readers import read_saved
    frame = json.loads(read_saved(tmp_path, 'state_value.py:choose#1').stdout)['frame']
    rendered = json.dumps(frame['steps'])
    assert prefix + 'FIRST' in rendered and prefix + 'SECOND' in rendered


def test_wildcard_inspection_exposes_late_stateful_invocation(tmp_path):
    (tmp_path / "stateful.py").write_text(
        "class Item:\n"
        "    def __init__(self, enabled):\n"
        "        self.enabled = enabled\n"
        "def evaluate(item):\n"
        "    return item.enabled\n"
        "for _ in range(12):\n"
        "    evaluate(Item(True))\n"
        "evaluate(Item(False))\n"
    )
    result = invoke(tmp_path, 'run', 'stateful.py', '--full')
    assert result.returncode == 0
    import sqlite3
    with sqlite3.connect(tmp_path/'.ldr/traces.sqlite3') as connection:
        frames = [json.loads(row[0]) for row in connection.execute("SELECT payload FROM stream_calls WHERE frame_id LIKE '%:evaluate#%'")]
    assert len(frames) == 13
    assert any('enabled=False' in frame['input_preview']['item'] for frame in frames)
