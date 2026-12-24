"""The run target is resolved before recording, without importing user code."""
import pytest
from ldr.project import detect_runner


def test_files_directories_nodes_and_modules(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'tests').mkdir()
    (tmp_path / 'tests/test_app.py').write_text('def test_ok(): pass\n')
    (tmp_path / 'tests/helper.py').write_text('print(42)\n')
    (tmp_path / 'app.py').write_text('print(42)\n')
    for target, rest, expected in [
        ('tests', [], 'pytest'),
        ('tests/test_app.py::test_ok', [], 'pytest'),
        ('tests/test_app.py', ['tests/test_app.py'], 'pytest'),
        ('tests/test_app.py', [], 'pytest'),
        ('tests/helper.py', [], 'run'),
        ('app.py', ['--timeout=3'], 'run'),
        ('json.tool', [], 'module'),
    ]:
        assert detect_runner(target, rest) == expected


@pytest.mark.parametrize('target', ['missing.py', 'missing/test_app.py', 'missing::test_ok', 'no_such_ldr_module_9876'])
def test_missing_target_is_explicit(target, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match='does not exist|not found'):
        detect_runner(target, [])


def test_mixed_script_and_test_paths_are_ambiguous(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'app.py').write_text('print(42)\n')
    (tmp_path / 'test_app.py').write_text('def test_ok(): pass\n')
    with pytest.raises(ValueError, match='ambiguous'):
        detect_runner('app.py', ['test_app.py'])


def test_module_detection_does_not_import_the_package(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    (tmp_path / 'pkg').mkdir()
    (tmp_path / 'pkg/__init__.py').write_text('raise AssertionError("must not import")\n')
    (tmp_path / 'pkg/app.py').write_text('print(42)\n')
    assert detect_runner('pkg.app', []) == 'module'
