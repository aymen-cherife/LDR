"""Run the Python-only job's native-skip inventory with the extension built."""
import json
from pathlib import Path
import pytest


class NativeGuard:
    def __init__(self):
        self.skips = []

    def pytest_runtest_logreport(self, report):
        if report.skipped:
            self.skips.append((report.nodeid, str(report.longrepr)))

    def pytest_sessionfinish(self, session, exitstatus):
        if self.skips:
            session.exitstatus = 1

    def pytest_terminal_summary(self, terminalreporter):
        for nodeid, reason in self.skips:
            terminalreporter.write_line(f'ERROR: selected native test skipped: {nodeid}: {reason}')


def main():
    inventories = sorted(Path('native-inventories').glob('*/native-skips.json'))
    nodes = sorted({node for path in inventories for node in json.loads(path.read_text(encoding='utf8'))})
    if not nodes:
        raise SystemExit('Native-skip inventory is empty; refusing to pass an empty gate')
    print(f'Running {len(nodes)} tests from {len(inventories)} native-skip inventories', flush=True)
    return pytest.main(['-q', '-ra', *nodes], plugins=[NativeGuard()])


if __name__ == '__main__':
    raise SystemExit(main())
