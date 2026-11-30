"""Focused state expands child-bearing objects once, preserving all their fields."""

import array
import collections
import json
from pathlib import Path

import pytest

from ldr.node import Node, _state_value, capture_state


def test_deep_state_paths_store_each_segment_once(monkeypatch):
    from ldr import node

    depth = 2000
    value = 0
    for _ in range(depth):
        value = [value]
    original = node._state_parts
    path_characters = []

    def parts(value, pieces, path, active):
        # Count the text owned by each path, not references to its parent.
        path_characters.append(len(path) if isinstance(path, str) else len(path[1]))
        return original(value, pieces, path, active)

    monkeypatch.setattr(node, "_state_parts", parts)
    assert node._state_value(value) == "[" * depth + "0" + "]" * depth
    assert sum(path_characters) == 1 + 3 * depth


def test_deep_back_reference_joins_the_original_access_path():
    depth = 2000
    shared = [1]
    nested = shared
    for _ in range(depth):
        nested = [nested]
    assert _state_value([nested, shared]) == (
        "[" + "[" * depth + "[1]" + "]" * depth
        + ", <same object as $[0]" + "[0]" * depth + ">]"
    )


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


def test_shared_set_elements_have_deterministic_paths_across_processes():
    import os
    import sys
    from ldr import processes

    script = '''
from ldr.node import _state_value
class Item:
    def __init__(self, name, shared):
        self.name = name
        self.shared = shared
    def __hash__(self):
        return hash(self.name)
shared = ["shared"]
items = {Item(name, shared) for name in ("alpha", "bravo", "charlie", "delta")}
print(_state_value([items, shared]))
print(_state_value([frozenset(items), shared]))
'''
    outputs = []
    for seed in ('0', '1', 'random'):
        for _ in range(2):
            outputs.append(processes.check_output([sys.executable, '-c', script],
                env=dict(os.environ, PYTHONHASHSEED=seed), text=True))
    assert len(set(outputs)) == 1


def test_equal_digest_asymmetric_sharing_is_labelled():
    class Item:
        def __init__(self):
            self.child = [1]
    a, b = Item(), Item()
    text = _state_value([{a, b}, a.child])
    assert '<id-order group 0..1>' in text
    assert '<id-order positions 0..1>' in text


def test_nested_sets_and_cycle_through_set():
    class Item:
        pass
    shared = [1]
    a, b = Item(), Item()
    a.name, b.name = 'a', 'b'
    a.child = b.child = shared
    outer = {frozenset((a, b))}
    a.parent = outer
    text = _state_value(outer)
    assert '<cycle>' in text
    assert '<same object as ' in text


def test_neighbour_set_diamond_depth_twenty_is_linear():
    class Vertex:
        def __init__(self, name, neighbours):
            self.name = name
            self.neighbours = neighbours
    layer = {Vertex('leaf', frozenset())}
    for index in range(20):
        layer = {Vertex(f'{index}a', layer), Vertex(f'{index}b', layer)}
    text = _state_value(layer)
    assert text.count('Vertex(') == 41
    assert text.count('<same object as ') >= 20


def test_partial_and_complete_digest_order_by_status_then_digest(monkeypatch):
    from ldr import fingerprint
    class Item:
        def __init__(self, name, shared):
            self.name, self.shared = name, shared
    shared = [1]
    partial, complete = Item('partial', shared), Item('complete', shared)
    monkeypatch.setattr(fingerprint, 'fingerprint_details', lambda obj, **kw: (('a+' if obj is partial else 'b'), False))
    text = _state_value({partial, complete})
    assert text.index("name='complete'") < text.index("name='partial'")


def test_equal_partial_digests_with_shared_state_are_labelled(monkeypatch):
    from ldr import fingerprint
    class Item:
        def __init__(self, shared):
            self.shared = shared
    shared = [1]
    a, b = Item(shared), Item(shared)
    monkeypatch.setattr(fingerprint, 'fingerprint_details', lambda obj, **kw: ('abcd+', False))
    assert '<id-order group 0..1>' in _state_value({a, b})


def test_code_namespaces_and_ldr_instances_are_named_leaves():
    import types
    from ldr.node import Node
    class Meta(type):
        pass
    class Example(metaclass=Meta):
        def method(self):
            pass
    module = types.ModuleType('fixture.module')
    module.secret_namespace = {'never-expand': [1]}
    text = _state_value([Example, Example.method, module, Example().method, Node('private')])
    assert '<module fixture.module>' in text
    assert '<ldr internal Node>' in text
    assert 'never-expand' not in text
    assert '0x' not in text
    assert text.count('Example') >= 3
