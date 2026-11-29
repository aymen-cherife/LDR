from types import SimpleNamespace


def test_inventory_records_only_named_native_skip(tmp_path, monkeypatch):
    from evaluation import ci_native_inventory as inventory
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(inventory, 'native_skips', set())
    monkeypatch.setattr(inventory, 'skipped', [])
    inventory.pytest_runtest_logreport(SimpleNamespace(skipped=True,nodeid='tests/a.py::test_a',longrepr=('a',1,'Skipped: native module not built')))
    inventory.pytest_runtest_logreport(SimpleNamespace(skipped=True,nodeid='tests/b.py::test_b',longrepr=('b',2,'Skipped: other reason')))
    inventory.pytest_sessionfinish(None,0)
    import json
    assert json.loads((tmp_path/'native-skips.json').read_text()) == ['tests/a.py::test_a']


def test_native_gate_rejects_all_skips():
    from evaluation.ci_native_gate import NativeGuard
    guard=NativeGuard()
    guard.pytest_runtest_logreport(SimpleNamespace(skipped=True,nodeid='tests/a.py::test_a',longrepr='skip'))
    session=SimpleNamespace(exitstatus=0)
    guard.pytest_sessionfinish(session,0)
    assert session.exitstatus != 0
