"""Behavioral tests for agent-first follow-up ranking and scope recovery."""

import json
import os
import subprocess
import sys
from pathlib import Path

from ldr.cli import _detect_production_roots
from ldr import processes

ROOT = Path(__file__).resolve().parents[1]


def test_branch_membership_does_not_scan_unrelated_ancestor_ids():
    from ldr.node import Node
    from ldr.suggest import _observed_frames

    comparisons = []
    class Address(str):
        __hash__ = str.__hash__
        def __eq__(self, other):
            comparisons.append((self, other))
            return str.__eq__(self, other)

    root = Node(name='root', frame_id=Address('root'))
    root.children.append(Node(name='child', frame_id=Address('child')))
    observed = _observed_frames([root])
    comparisons.clear()
    assert Address('unrelated') not in observed[0].path
    assert comparisons == []


def invoke(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1")
    return processes.run(
        [sys.executable, "-m", "ldr.cli", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
    )


def load_result(cwd: Path) -> tuple[str, dict]:
    result_dir = cwd / ".ldr"
    return (
        (result_dir / "latest/result.txt").read_text(),
        json.loads((result_dir / "latest/result.json").read_text()),
    )


def make_flat_project(project: Path) -> None:
    (project / "app").mkdir()
    (project / "tests").mkdir()
    (project / "app" / "__init__.py").write_text("")
    (project / "pyproject.toml").write_text(
        "[project]\nname='ranking-fixture'\nversion='0'\n"
    )
    (project / "app" / "checkout.py").write_text(
        "def setup_trace_provider(value):\n"
        "    return {'observed': value}\n"
        "class Receipt:\n"
        "    def __init__(self, total):\n"
        "        self.total = total\n"
        "    def to_dict(self):\n"
        "        return {'total': self.total}\n"
        "def calculate_checkout(prices):\n"
        "    setup_trace_provider(len(prices))\n"
        "    subtotal = sum(prices)\n"
        "    discount = 2 if subtotal > 10 else 0\n"
        "    total = subtotal - discount\n"
        "    Receipt(total).to_dict()\n"
        "    return total\n"
    )
    (project / "tests" / "test_checkout.py").write_text(
        "from app.checkout import calculate_checkout\n"
        "def test_checkout_total():\n"
        "    assert calculate_checkout([6, 7]) == 12\n"
    )


def test_ranked_shortcut_finds_completed_production_frame_and_captures_state(tmp_path):
    make_flat_project(tmp_path)

    broad = invoke(tmp_path, "run", "tests/test_checkout.py::test_checkout_total")
    assert broad.returncode == 1
    text, payload = load_result(tmp_path)

    assert payload["scope"]["detected_production_roots"] == ["app"]
    assert len(payload["suggestions"]) <= 3
    first = payload["suggestions"][0]
    assert first["function"] == "calculate_checkout"
    assert first["evidence"]["on_failed_branch"] is True
    assert 'SUGGESTED PLACES TO LOOK' in text
    assert first['frame_id'] in text
    deep = invoke(tmp_path, 'run', 'tests/test_checkout.py::test_checkout_total', '--deep=calculate_checkout')
    assert deep.returncode == 1
    from evidence_readers import read_saved
    listing = json.loads(read_saved(tmp_path).stdout)['frames']
    assert len(listing) == 1
    frame = json.loads(read_saved(tmp_path, listing[0]['frame_id'], limit=listing[0]['observed']).stdout)['frame']
    names = {name for step in frame['steps'] for name,value in step['locals']}
    assert {'subtotal','discount','total'} <= names
    assert frame['observed'] == frame['retained'] == len(frame['steps'])


def test_ranking_is_deterministic_and_downranks_diagnostic_noise(tmp_path):
    make_flat_project(tmp_path)

    first_run = invoke(
        tmp_path, 'run', "tests/test_checkout.py::test_checkout_total"
    )
    assert first_run.returncode == 1
    _, first = load_result(tmp_path)
    second_run = invoke(
        tmp_path, 'run', "tests/test_checkout.py::test_checkout_total"
    )
    assert second_run.returncode == 1
    _, second = load_result(tmp_path)

    def projection(payload):
        return [
            (item["id"], item["function"], item["score"], item["reasons"])
            for item in payload["suggestions"]
        ]
    assert projection(first) == projection(second)
    assert first["suggestions"][0]["function"] == "calculate_checkout"
    assert [item["function"] for item in first["suggestions"]] == ["calculate_checkout"]


def test_ranking_does_not_reward_words_shared_with_the_error_text(tmp_path):
    """Defect 10: on the 13 Nov probe, word overlap ranked the real culprit last.

    The same program with every project identifier renamed must score the same:
    only observed facts may move a place to inspect up or down."""
    def scores(project: Path, function: str, text: str) -> list:
        (project / "m.py").write_text(
            f"def {function}(value):\n"
            "    return value + 1\n"
            "def test_it():\n"
            f"    assert {function}(1) == 3, 'wrong {text}'\n"
        )
        broad = invoke(project, "run", "m.py::test_it")
        assert broad.returncode == 1
        _, payload = load_result(project)
        return [(item["score"], item["reasons"]) for item in payload["suggestions"]]

    shared = tmp_path / "shared"
    unrelated = tmp_path / "unrelated"
    shared.mkdir()
    unrelated.mkdir()

    same_words = scores(shared, "build_total", "build total")
    other_words = scores(unrelated, "zq_frobnicate", "unrelated words")

    assert same_words and same_words == other_words
    for _, reasons in same_words:
        assert not any("overlap" in reason for reason in reasons)


def test_suggestion_evidence_lists_only_observed_facts(tmp_path):
    make_flat_project(tmp_path)

    invoke(tmp_path, "run", "tests/test_checkout.py::test_checkout_total")
    _, payload = load_result(tmp_path)

    evidence = payload["suggestions"][0]["evidence"]
    assert not [key for key in evidence if "overlap" in key], evidence
    assert evidence["on_failed_branch"] is True


def test_wrong_explicit_scope_warns_and_names_detected_root(tmp_path):
    make_flat_project(tmp_path)

    result = invoke(
        tmp_path,
        "run",
        "tests/test_checkout.py::test_checkout_total",
        "--only",
        "src",
        "tests",
    )
    assert result.returncode == 1
    text, payload = load_result(tmp_path)

    assert payload["scope"]["detected_production_roots"] == ["app"]
    assert any("do not exist" in warning for warning in payload["scope"]["warnings"])
    assert any("no frames" in warning for warning in payload["scope"]["warnings"])
    assert "SCOPE WARNING" in text
    assert "Detected production roots: app" in text


def test_detects_setuptools_src_layout_without_importing_target(tmp_path):
    (tmp_path / "src" / "widget").mkdir(parents=True)
    (tmp_path / "src" / "widget" / "__init__.py").write_text("")
    (tmp_path / "pyproject.toml").write_text(
        "[tool.setuptools.packages.find]\nwhere=['src']\n"
    )

    assert _detect_production_roots(str(tmp_path)) == [str(tmp_path / "src")]


def test_ranked_shortcut_inspects_all_calls_when_repetition_is_evidence(tmp_path):
    (tmp_path / "logic.py").write_text(
        "def transform(value):\n"
        "    adjusted = value * 2\n"
        "    return adjusted\n"
        "def test_transform_sequence():\n"
        "    transform(1)\n"
        "    assert transform(3) == 7\n"
    )

    broad = invoke(tmp_path, "run", "logic.py::test_transform_sequence")
    assert broad.returncode == 1
    _, payload = load_result(tmp_path)
    suggestion = next(
        item for item in payload["suggestions"]
        if item["function"] == "transform"
    )
    assert suggestion["match_strategy"] == "all_calls"
    assert suggestion["selector"].endswith("#*")

    from evidence_readers import read_saved
    frames = [frame for frame in payload['frame_index']['frames'] if frame['function']=='transform']
    assert len(frames) == 2
    for frame in frames:
        detail = json.loads(read_saved(tmp_path, frame['frame_id']).stdout)
        assert detail['state'] == 'kept'


def test_input_mutator_outranks_read_only_predicate_and_shows_evidence(tmp_path):
    (tmp_path / "pipeline.py").write_text(
        "SENTINEL = object()\n"
        "def is_lazy(socket):\n"
        "    return False\n"
        "def write_outputs(inputs, value, socket):\n"
        "    if not is_lazy(socket):\n"
        "        inputs['receiver'] = value\n"
        "def test_existing_value_survives_sentinel():\n"
        "    inputs = {'receiver': 'keep'}\n"
        "    write_outputs(inputs, SENTINEL, object())\n"
        "    assert inputs['receiver'] == 'keep'\n"
    )

    broad = invoke(
        tmp_path,
        "run",
        "pipeline.py::test_existing_value_survives_sentinel",
    )
    assert broad.returncode == 1
    text, payload = load_result(tmp_path)

    first = payload["suggestions"][0]
    assert first["function"] == "write_outputs"
    assert first["evidence"]["mutated_inputs"] == ["inputs"]
    assert first["reasons"][0] == (
        "caller-owned input changed in place during call: inputs"
    )
    assert "INPUT MUTATION inputs:" in text
    assert "'keep'" in text
    assert "<object object at 0x*>" in text
