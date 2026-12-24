"""Recording does not install or replace the user's alarm."""
from unittest.mock import patch
from ldr.cli import _record


def test_record_does_not_install_an_alarm(tmp_path):
    with patch('signal.setitimer', create=True, side_effect=AssertionError('LDR installed a timer')), patch('signal.signal', side_effect=AssertionError('LDR replaced a handler')):
        recorder = _record(lambda recorder: None, [str(tmp_path)])
    assert recorder.exit_code == 0
