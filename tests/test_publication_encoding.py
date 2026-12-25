"""Publication preserves canonical bytes while encoding each payload once."""
import hashlib
import json
from unittest.mock import patch

from ldr import store


def test_atomic_json_encodes_once_and_returns_actual_byte_count(tmp_path):
    payload = {"status": {"run_id": "r", "label": "\udcffé"}, "frames": [dict(i=i) for i in range(100)]}
    expected = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    path = tmp_path / "document.json"
    original = json.dumps
    with patch.object(store.json, "dumps", wraps=original) as encode:
        count = store.atomic_json(path, payload)
    assert count == len(expected)
    assert encode.call_count == 1
    assert hashlib.sha256(path.read_bytes()).digest() == hashlib.sha256(expected).digest()


def test_atomic_json_interrupted_replace_keeps_previous_bytes(tmp_path):
    path = tmp_path / "document.json"
    path.write_bytes(b'old')
    import pytest
    with patch.object(store.os, "replace", side_effect=OSError("disk error")):
        with pytest.raises(OSError, match="disk error"):
            store.atomic_json(path, {"status": {"run_id": "r"}})
    assert path.read_bytes() == b'old'
    assert list(tmp_path.iterdir()) == [path]


def test_machine_merge_encodes_only_status_and_preserves_exact_bytes(tmp_path):
    from ldr import machine
    payload = {"status": {"run_id": "r"}, "frames": [{"status": {"run_id": "nested"}, "label": "é"}] * 2000}
    store.publish_result(str(tmp_path), "result", "result", payload)
    report = machine.Report()
    report.facts["python"] = {"version": "test", "venv": None}
    expected = dict(payload, status=dict(payload["status"], machine=report.data()))
    encoded = json.dumps(expected, sort_keys=True, separators=(",", ":")).encode()
    original = json.dumps
    seen = []
    def record(value, *args, **kwargs):
        seen.append(value)
        return original(value, *args, **kwargs)
    with patch.object(store.json, "dumps", side_effect=record):
        machine.save(str(tmp_path), report, run_id="r")
    assert (tmp_path / "runs/r/result.json").read_bytes() == encoded
    assert not any(isinstance(value, dict) and "frames" in value and len(value["frames"]) == 2000 for value in seen)


def test_merge_rejects_wrong_owner_before_replacing(tmp_path):
    import pytest
    path = tmp_path / "document.json"
    original = b'{"status":{"run_id":"other"}}'
    path.write_bytes(original)
    with pytest.raises(ValueError, match="another run"):
        store.merge_machine(path, "r", {})
    assert path.read_bytes() == original


def test_atomic_json_fsync_error_keeps_previous_bytes(tmp_path):
    import pytest
    path = tmp_path / "document.json"
    path.write_bytes(b'old')
    with patch.object(store.os, "fsync", side_effect=OSError("full disk")):
        with pytest.raises(OSError, match="full disk"):
            store.atomic_json(path, {"status": {"run_id": "r"}})
    assert path.read_bytes() == b'old'
    assert list(tmp_path.iterdir()) == [path]


def test_merge_does_not_retain_binary_input_during_json_tree_decoding(tmp_path, monkeypatch):
    path = tmp_path / 'latest/result.json'
    payload = {'frames': [{'value': 'payload'}] * 200, 'status': {'run_id': 'r'}}
    store.atomic_json(path, payload)
    class InputBytes(bytes):
        alive = 0
        def __new__(cls, value):
            cls.alive += 1
            return super().__new__(cls, value)
        def __del__(self): type(self).alive -= 1
    original_open = open
    class Input:
        def __init__(self, handle): self.handle = handle
        def __enter__(self): return self
        def __exit__(self, *args): return self.handle.__exit__(*args)
        def read(self): return InputBytes(self.handle.read())
    def observe_open(name, mode='r', **kwargs):
        handle = original_open(name, mode, **kwargs)
        return Input(handle) if name == path and mode == 'rb' else handle
    original_decoder = store.json.JSONDecoder
    class Decoder(original_decoder):
        def raw_decode(self, *args, **kwargs):
            assert InputBytes.alive == 0, 'binary copy remains live while decoding the tree'
            return super().raw_decode(*args, **kwargs)
    monkeypatch.setattr(store, 'open', observe_open, raising=False)
    monkeypatch.setattr(store.json, 'JSONDecoder', Decoder)
    store.merge_machine(path, 'r', {'cpu': 1})
    expected = dict(payload, status={'run_id': 'r', 'machine': {'cpu': 1}})
    assert path.read_bytes() == json.dumps(expected, sort_keys=True, separators=(',', ':')).encode('ascii')
