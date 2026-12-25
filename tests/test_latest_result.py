"""The latest result is published after its authoritative run-owned result."""
import json
from ldr.cli import _write_result
from ldr.store import read_result
from ldr import status


def test_only_current_result_paths_are_written(tmp_path):
    payload = {'status': {'run_id': 'one'}, 'findings': []}
    paths = _write_result('done', payload, str(tmp_path))
    assert paths == (str(tmp_path/'latest/result.txt'), str(tmp_path/'latest/result.json'))
    assert (tmp_path/'runs/one/result.json').is_file()
    assert read_result(tmp_path/'latest/result.json')['status']['run_id'] == 'one'
    assert not (tmp_path/'last.json').exists()
    assert not (tmp_path/'last.txt').exists()


def test_status_has_no_argument(tmp_path, capsys):
    assert status.main(['one'], str(tmp_path)) == 2
    assert 'usage: ldr status' in capsys.readouterr().err


def test_status_shows_latest_result(tmp_path, capsys):
    _write_result('THE LATEST RESULT', {'status': {'run_id': 'one'}}, str(tmp_path))
    assert status.main([], str(tmp_path)) == 0
    assert 'THE LATEST RESULT' in capsys.readouterr().out


def test_status_discloses_a_run_directory_without_state(tmp_path, capsys):
    (tmp_path/'runs/starting').mkdir(parents=True)
    assert status.main([], str(tmp_path)) == 0
    output = capsys.readouterr().out
    assert 'starting' in output and 'unknown' in output
