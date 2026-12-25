"""Rendered cuts disclose the omitted count and the evidence location."""
from ldr.render import _bounded, _compact_value, _sig
from ldr.node import Node


def test_line_cut_has_a_count_and_storage_location():
    output = '\n'.join(_bounded([str(i) for i in range(30)], 10))
    assert '21 rendered lines omitted' in output
    assert '.ldr/traces.sqlite3' in output


def test_value_cut_has_a_count_and_storage_location():
    output = _compact_value('x'*1000)
    assert '763 characters omitted' in output
    assert '.ldr/traces.sqlite3' in output


def test_argument_cut_has_a_count_and_storage_location():
    output = _sig(Node('f', in_={str(i): str(i) for i in range(8)}), False)
    assert '+2 more' in output and '.ldr/traces.sqlite3' in output


def test_trace_preview_names_calls_not_rendered_from_storage():
    from ldr.render import render_run
    text = render_run([Node('f', out='1')], total_calls=10)
    assert '9 recorded call(s) omitted from this view' in text
    assert '.ldr/traces.sqlite3' in text
