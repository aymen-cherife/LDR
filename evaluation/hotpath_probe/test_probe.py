import os
from ldr import processes
import sys
from pathlib import Path


def test_exclusive_nested_timers(monkeypatch):
    sys.path.insert(0, str(Path(__file__).parent))
    import timers
    ticks = iter([0, 10, 30, 50])
    clock = timers.Exclusive(lambda: next(ticks))
    with clock.measure('parent'):
        with clock.measure('child'):
            pass
    assert clock.rows['child'] == [1, 20]
    assert clock.rows['parent'] == [1, 30]


def test_off_does_not_import_or_patch_ldr():
    root = Path(__file__).resolve().parent
    env = dict(os.environ, PYTHONPATH=str(root))
    env.pop('LDR_HOTPATH_OUT', None)
    result = processes.run([sys.executable, '-c', 'import sys; print("ldr.tracer" in sys.modules)'],
                            env=env, capture_output=True, text=True, check=True)
    assert result.stdout.strip() == 'False'
