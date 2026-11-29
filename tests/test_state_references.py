"""Focused state expands child-bearing objects once, preserving all their fields."""

import array
import collections
import json
from pathlib import Path

import pytest

from ldr.node import Node, _state_value, capture_state


def test_diamond_renders_repeated_children_as_reference():
    value = [1]
    assert _state_value([value, value]) == "[[1], <same object as $[0]>]"


def test_diamond_chain_thirty_levels_is_linear():
    value = [0]
    for _ in range(30):
        value = [value, value]
    text = _state_value(value)
    assert text.count("<same object as ") == 30
    assert len(text) < 5000


def test_cycle_text_unchanged():
    value = []
    value.append(value)
    assert _state_value(value) == "[<cycle>]"
    child = {"parent": value}
    value[:] = [child, child]
    assert _state_value(value) == "[{'parent': <cycle>}, <same object as $[0]>]"


@pytest.mark.parametrize("value", [[], {}, set(), frozenset(), (), b"x", bytearray(b"x"), 1, None, "x"])
def test_values_without_children_are_not_references(value):
    assert "<same object as " not in _state_value([value, value])


@pytest.mark.parametrize("value", [[1], {"a": 1}, (1,), {1}, frozenset({1}), collections.deque([1]), array.array("i", [1])])
def test_container_repeats_reference_the_first_access_path(value):
    text = _state_value({"a": value, "b": value})
    assert text.endswith(", 'b': <same object as $.values[0]>}")


def test_object_repeats_and_redaction_are_preserved():
    class State:
        def __init__(self):
            self.value = [42]
            self.password = "not-for-output"
    value = State()
    text = capture_state([value, value])
    assert "value=[42]" in text
    assert "<same object as $[0]>" in text
    assert "not-for-output" not in text


def test_all_state_readers_preserve_references():
    from ldr.diff import diff_tree
    from ldr.render import tree, render_diff, render_inspection

    shared = [42]
    text = capture_state([shared, shared])
    old = Node("f", out="[]", file="example.py", frame_id="f:1")
    new = Node("f", out=text, file="example.py", frame_id="f:1")
    new.state_steps = [{"line": 1, "statement": "value = changed", "changes": [
        {"name": "value", "before": "[]", "after": text}]}]
    changes = diff_tree(old, new)
    for output in ("\n".join(tree(new)), render_diff(changes), render_inspection([new], "f:1"), json.dumps(new.to_dict())):
        assert "<same object as $[0]>" in output


def _stored_value(value):
    if isinstance(value, list):
        return [_stored_value(item) for item in value]
    if not isinstance(value, dict):
        return value
    kind = value["type"]
    if kind == "dict":
        return {_stored_value(key): _stored_value(item) for key, item in value["items"]}
    if kind in ("tuple", "set", "frozenset"):
        return {"tuple": tuple, "set": set, "frozenset": frozenset}[kind](_stored_value(item) for item in value["items"])
    if kind in ("bytes", "bytearray"):
        return {"bytes": bytes, "bytearray": bytearray}[kind](bytes.fromhex(value["hex"]))
    if kind == "int":
        return int(value["hex"], 16)
    if kind == "float":
        return float.fromhex(value["hex"])
    if kind == "complex":
        return complex(float.fromhex(value["real"]), float.fromhex(value["imag"]))
    raise AssertionError(f"Unrecognized stored value: {kind}")


def test_stored_rich_and_toolz_no_repeat_corpus_matches_9ed999d():
    corpus = json.loads((Path(__file__).parent / "fixtures" / "state_reference_corpus.json").read_text())
    for row in corpus:
        value = _stored_value(row["value"])
        assert _state_value(value).encode() == row["text"].encode(), row["source"]
