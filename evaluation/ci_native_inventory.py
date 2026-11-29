"""Inventory native-dependent test cases while running the Python-only suite."""
import json
from pathlib import Path

native_skips = set()
skipped = []


def pytest_runtest_logreport(report):
    if report.skipped:
        reason = str(report.longrepr)
        skipped.append((report.nodeid, reason))
        if 'native module not built' in reason:
            native_skips.add(report.nodeid)


def pytest_sessionfinish(session, exitstatus):
    Path('native-skips.json').write_text(json.dumps(sorted(native_skips), indent=2), encoding='utf8')


def pytest_terminal_summary(terminalreporter):
    terminalreporter.write_sep('-', 'Individual skipped tests')
    for nodeid, reason in skipped:
        terminalreporter.write_line(f'{nodeid}: {reason}')
    terminalreporter.write_line(f'Native-dependent test inventory: {len(native_skips)}')
