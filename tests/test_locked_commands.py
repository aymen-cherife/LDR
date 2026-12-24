"""Only the implemented locked commands are public."""
import os
import sys
from pathlib import Path
import pytest
from ldr import processes

REPO = Path(__file__).resolve().parents[1]

def command(path, *args):
    return processes.run([sys.executable, '-B', '-m', 'ldr', *args], cwd=path,
        env=dict(os.environ, PYTHONPATH=str(REPO)), capture_output=True, text=True)

@pytest.mark.parametrize('name', ['pytest', 'module', 'show', 'inspect', 'diff'])
def test_removed_or_future_command_is_unknown(tmp_path, name):
    result = command(tmp_path, name, 'app.py')
    assert result.returncode == 2
    assert 'invalid choice' in result.stderr


def test_removed_flags_reach_the_script_in_order(tmp_path):
    (tmp_path/'app.py').write_text('import sys\nprint(repr(sys.argv[1:]))\n')
    flags = ['--timeout', '3', '--frame=x', '--frame-id=1', '--detail=x', '--runner=x', '--project-root=x', '--fail-on-change', '--color', '--no-prune', '--max-lines=10']
    result = command(tmp_path, 'run', 'app.py', *flags)
    assert result.returncode == 0, result.stderr
    assert repr(flags) in result.stdout


def test_run_detects_pytest(tmp_path):
    (tmp_path/'test_app.py').write_text('def test_ok():\n    assert True\n')
    result = command(tmp_path, 'run', 'test_app.py')
    assert result.returncode == 0, result.stderr
    assert '1 passed' in result.stdout
