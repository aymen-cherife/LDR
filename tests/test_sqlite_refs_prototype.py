"""Unmerged proposal: reconstruct the identical canonical result from SQLite."""
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from ldr import cli, store
from ldr.native_bridge import reader_metadata
from ldr.call_capture import capture_metadata

MARKER = '_experimental_sqlite_sections'


class Sections:
    def __init__(self): self.values = {}
    def save_section(self, name, text): self.values[name] = json.loads(text)


def payload():
    return {'status': {'run_id': 'prototype'}, 'scope': {'label': '\ud800é', 'ratio': -0.0},
            'failures': [{'error': 'complete evidence ' * 10000, 'ordinal': 1}]}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()


def test_sqlite_references_reconstruct_original_bytes(tmp_path):
    source = payload(); sections = Sections()
    cli._write_result('result', source, str(tmp_path), store=sections)
    owned = json.loads((tmp_path/'runs/prototype/last.json').read_text())
    assert owned[MARKER] == {'run_id': 'prototype', 'names': ['failures']}
    assert owned['failures'] == {'sqlite_section': 'failures'}
    with patch.object(cli.TraceStore, 'read_section', side_effect=lambda directory, run, name: sections.values.get(name)):
        expanded = store.read_result(tmp_path/'last.json')
    expected = {**source, **reader_metadata(), **capture_metadata()}
    assert canonical(expanded) == canonical(expected)
    assert source == payload()
    assert (tmp_path/'runs/prototype/last.json').stat().st_size < len(canonical(source))


def test_sqlite_failure_preserves_complete_file(tmp_path):
    sections = Sections()
    with patch.object(sections, 'save_section', side_effect=OSError('disk error')):
        cli._write_result('result', payload(), str(tmp_path), store=sections)
    owned = json.loads((tmp_path/'runs/prototype/last.json').read_text())
    assert MARKER not in owned
    assert owned['failures'] == payload()['failures']


def test_missing_section_is_disclosed(tmp_path):
    value = {'status': {'run_id': 'r'}, MARKER: {'run_id': 'r', 'names': ['failures']},
             'failures': {'sqlite_section': 'failures'}}
    with patch.object(cli.TraceStore, 'read_section', return_value=None):
        with pytest.raises(ValueError, match='referenced result section.*unavailable'):
            store.expand_result(value, str(tmp_path))


def test_reference_cannot_load_another_run(tmp_path):
    value = {'status': {'run_id': 'r'}, MARKER: {'run_id': 'other', 'names': ['failures']}}
    with patch.object(cli.TraceStore, 'read_section') as read:
        with pytest.raises(ValueError, match='another run'):
            store.expand_result(value, str(tmp_path))
        read.assert_not_called()
