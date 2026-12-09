"""Suspended invocations release every recorder-owned per-frame entry."""
import json
import os
import pytest
from pathlib import Path

from test_child_process import launch as original_launch, environment

def launch(*args, **kwargs):
    result = original_launch(*args, **kwargs)
    status = json.loads((args[0] / ".ldr/last.json").read_text())["status"]
    for name in ("native_failures", "native_capture_failures", "callback_failures"):
        assert status[name]["total"] == 0, status[name]
    return result



def test_suspended_at_stop_leaves_no_per_frame_maps(tmp_path):
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    output = tmp_path / "maps.json"
    (hooks / "sitecustomize.py").write_text(
        "import os,json\n"
        "if os.environ.get('LDR_RUN_CHILD') == '1':\n"
        " from ldr.tracer import Recorder\n"
        " old=Recorder.stop\n"
        " def stop(self):\n"
        "  old(self)\n"
        "  from ldr import tracer\n"
        "  assert not any(owner() is self for owner,*_ in getattr(tracer._cleanup_local,'pending',()))\n"
        "  names=('_size_rows','_receivers','_immutable_inputs','_timings','_timing_frames','_mutable_evidence','_addresses','suspended','_suspended_receivers','_generator_refs','_pending_generator_cleanup')\n"
        f"  with open({str(output)!r},'w') as handle: json.dump({{name:len(getattr(self,name)) for name in names}},handle)\n"
        " stop.__code__=stop.__code__.replace(co_filename='<c1-frame-probe>')\n"
        " Recorder.stop=stop\n")
    (tmp_path / "app.py").write_text(
        "def values(arg):\n yield arg\ngenerator=values([1,2])\nnext(generator)\n")
    repo = Path(__file__).resolve().parents[1]
    env = environment()
    env["PYTHONPATH"] = os.pathsep.join((str(hooks), str(repo)))
    launch(tmp_path, "run", "app.py", "--timeout=0", env=env)
    assert json.loads(output.read_text()) == dict.fromkeys(
        ("_size_rows", "_receivers", "_immutable_inputs", "_timings", "_timing_frames",
         "_mutable_evidence", "_addresses", "suspended", "_suspended_receivers", "_generator_refs", "_pending_generator_cleanup"), 0)


@pytest.mark.parametrize("slotted", (False, True))
def test_generator_receiver_cycle_is_not_kept_alive_by_the_recorder(tmp_path, slotted):
    (tmp_path / "app.py").write_text(
        "import gc,weakref\n"
        "class Owner:\n"
        + (" __slots__=('generator',)\n" if slotted else "")
        + " def values(self):\n  yield 1\n"
        "owner=Owner()\n"
        "generator=owner.values()\n"
        "owner.generator=generator\n"
        "reference=weakref.ref(generator)\n"
        "next(generator)\n"
        "del owner,generator\n"
        "gc.collect()\n"
        "assert reference() is None\n")
    launch(tmp_path, "run", "app.py", "--timeout=0")


@pytest.mark.parametrize("mode", ("close", "gc", "async_close", "async_gc", "reuse"))
def test_invocation_maps_are_released_before_another_frame_can_use_them(tmp_path, mode):
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "sitecustomize.py").write_text(
        "import os,sys,types\n"
        "if os.environ.get('LDR_RUN_CHILD') == '1':\n"
        " from ldr import tracer\n"
        " probe=types.ModuleType('c1_probe')\n"
        " def verify(fid):\n"
        "  for recorder in list(tracer._recorders):\n"
        "   if recorder._active:\n"
        "    for name in ('_size_rows','_receivers','_immutable_inputs','_timings','_timing_frames','_mutable_evidence','suspended','_suspended_receivers','_generator_refs','_pending_generator_cleanup'):\n"
        "     assert fid not in getattr(recorder,name),(name,getattr(recorder,name).get(fid),[(key,value[0].f_code.co_name) for key,value in recorder._receivers.items()])\n"
        "    assert fid not in tracer._suspended_roots.get(recorder,{})\n"
        "    assert not any(owner() is recorder and known==fid for owner,known,*_ in getattr(tracer._cleanup_local,'pending',()))\n"
        "    if recorder.call_stream is not None:\n"
        "     assert fid not in recorder.call_stream.active\n"
        "     assert fid not in recorder.call_stream.deep\n"
        " verify.__code__=verify.__code__.replace(co_filename='<c1-frame-probe>')\n"
        " probe.verify=verify\n sys.modules['c1_probe']=probe\n")
    source = (
        "import gc,asyncio,weakref\nfrom c1_probe import verify\n"
        "def values(arg):\n yield arg\n"
        "async def avalues(arg):\n yield arg\n")
    if mode.startswith("async"):
        source += (
            "async def main():\n"
            " generator=avalues([1,2])\n await generator.__anext__()\n"
            " fid=id(generator.ag_frame)\n")
        if mode == "async_close":
            source += " await generator.aclose()\n"
        else:
            source += " reference=weakref.ref(generator)\n del generator\n gc.collect()\n await asyncio.sleep(0)\n await asyncio.sleep(0)\n assert reference() is None\n"
        source += " verify(fid)\nasyncio.run(main())\n"
    elif mode == "reuse":
        source += (
            "seen=set()\nreused=False\n"
            "for _ in range(256):\n"
            " generator=values([1,2])\n next(generator)\n fid=id(generator.gi_frame)\n"
            " reused=reused or fid in seen\n seen.add(fid)\n generator.close()\n"
            " verify(fid)\n del generator\n"
            "assert reused\n")
    else:
        source += "generator=values([1,2])\nnext(generator)\nfid=id(generator.gi_frame)\n"
        if mode == "close":
            source += "generator.close()\n"
        else:
            source += "reference=weakref.ref(generator)\ndel generator\ngc.collect()\nassert reference() is None\n"
        source += "verify(fid)\n"
    (tmp_path / "app.py").write_text(source)
    repo = Path(__file__).resolve().parents[1]
    env = environment()
    env["PYTHONPATH"] = os.pathsep.join((str(hooks), str(repo)))
    launch(tmp_path, "run", "app.py", "--timeout=0", env=env)


def test_generator_owner_lookup_does_not_keep_an_extra_reference():
    import sys
    from ldr.tracer import _frame_generator
    def values():
        yield 1
    generator = values()
    frame = generator.gi_frame
    before = sys.getrefcount(generator)
    for _ in range(10):
        owner = _frame_generator(frame)
        assert owner is generator
        del owner
    assert sys.getrefcount(generator) == before


def test_close_observer_failure_uses_the_existing_callback_guard(monkeypatch):
    from ldr.tracer import Recorder
    recorder = Recorder([])
    def fail(*args):
        raise ValueError("close observer failed")
    monkeypatch.setattr(recorder, "_closed_c_call", fail)
    recorder._on_c_return(test_close_observer_failure_uses_the_existing_callback_guard.__code__, 0, None, None)
    failure = recorder.callback_failures()
    assert failure["total"] == 1
    assert failure["entries"][0]["event"] == "C_RETURN"
    assert failure["entries"][0]["message"] == "close observer failed"


def test_late_close_observer_cannot_remove_a_new_owner_of_the_frame_id():
    import concurrent.futures
    import threading
    import weakref
    from types import SimpleNamespace
    from ldr.tracer import Recorder
    def values():
        yield 1
    old = values()
    fid = id(old.gi_frame)
    old.close()
    new = values()
    recorder = Recorder([])
    recorder._generator_refs[fid] = weakref.ref(old)
    entered = threading.Event()
    mutex = threading.Lock()
    class PausedLock:
        def __enter__(self):
            entered.set()
            mutex.acquire()
        def __exit__(self, *args):
            mutex.release()
    stream = SimpleNamespace(lock=PausedLock(), active={fid: ("old",)}, deep={}, retired=[])
    recorder.call_stream = stream
    mutex.acquire()
    with concurrent.futures.ThreadPoolExecutor(1) as pool:
        future = pool.submit(recorder._closed_c_call, old.close, None)
        entered.wait()
        reference = weakref.ref(new)
        recorder._generator_refs[fid] = reference
        recorder._size_rows[fid] = ("new",)
        stream.active[fid] = ("new",)
        mutex.release()
        future.result()
    assert recorder._generator_refs[fid] is reference
    assert recorder._size_rows[fid] == ("new",)
    assert stream.active[fid] == ("new",)


@pytest.mark.parametrize("cyclic", (False, True))
def test_weak_owner_cleanup_preserves_observed_generator_finalization(tmp_path, cyclic):
    import sqlite3
    (tmp_path / "app.py").write_text(
        "import gc\nclosed=[]\n"
        "def values(arg):\n"
        " try:\n  yield arg\n"
        " finally:\n  closed.append(True)\n"
        "generator=values([1,2])\nnext(generator)\n"
        + ("cycle=[generator]\ncycle.append(cycle)\ndel cycle\n" if cyclic else "")
        + "del generator\ngc.collect()\nassert closed==[True]\n")
    launch(tmp_path, "run", "app.py", "--timeout=0")
    with sqlite3.connect(tmp_path / ".ldr/traces.sqlite3") as connection:
        rows = connection.execute(
            "SELECT error FROM call_records WHERE function LIKE '%:values'"
        ).fetchall()
        assert rows == [("GeneratorExit",)]
        sizes = connection.execute("SELECT COUNT(*) FROM value_sizes").fetchone()[0]
        assert sizes > 0


def test_gc_cleanup_error_is_disclosed_by_the_callback_guard(monkeypatch):
    from ldr import tracer
    recorder = tracer.Recorder([])
    recorder._active = True
    tracer._recorders.add(recorder)
    def fail(**kwargs):
        raise ValueError("GC cleanup failed")
    monkeypatch.setattr(recorder, "_drain_generator_cleanup", fail)
    try:
        tracer._generator_collection("stop", {})
        failures = recorder.callback_failures()
        assert failures["total"] == 1
        assert failures["entries"][0]["event"] == "GC_STOP"
        assert failures["entries"][0]["message"] == "GC cleanup failed"
    finally:
        recorder._active = False


@pytest.mark.parametrize("callback", ("c_call", "gc", "thread"))
def test_user_weakref_callback_cannot_retire_a_generator_before_its_finalizer(tmp_path, callback):
    import sqlite3
    action = {
        "c_call": " sum([1,2])\n",
        "gc": " gc.collect()\n",
        "thread": " thread=threading.Thread(target=work)\n thread.start()\n thread.join()\n",
    }[callback]
    (tmp_path / "app.py").write_text(
        "import gc,weakref,threading\nclosed=[]\n"
        "def work():\n sum([1,2])\n"
        "def notified(reference):\n" + action +
        "def values(arg):\n try:\n  yield arg\n finally:\n  closed.append(True)\n"
        "generator=values([1,2])\nreference=weakref.ref(generator,notified)\n"
        "next(generator)\ndel generator\ngc.collect()\nassert closed==[True]\n")
    launch(tmp_path, "run", "app.py", "--timeout=0")
    with sqlite3.connect(tmp_path / ".ldr/traces.sqlite3") as connection:
        assert connection.execute("SELECT error FROM call_records WHERE function LIKE '%:values'").fetchall() == [("GeneratorExit",)]


def test_gc_cleanup_does_not_mutate_a_dictionary_the_signature_walk_is_reading(monkeypatch):
    from ldr import fingerprint as fp, tracer
    recorder = tracer.Recorder([])
    recorder._active = True
    tracer._recorders.add(recorder)
    def values():
        yield 1
    generator = values()
    next(generator)
    frame = generator.gi_frame
    fid = id(frame)
    recorder._track_generator(frame)
    reference = recorder._generator_refs[fid]
    recorder._size_rows.update({fid: [1, 2], fid + 1: [3, 4]})
    monkeypatch.setattr(fp, "_native_reader", None)
    expected = fp.fingerprint_details(recorder._size_rows)
    original = fp._integer
    triggered = False
    def integer(value):
        nonlocal triggered
        if value == fid and not triggered:
            triggered = True
            tracer._generator_collection("start", {})
            reference.__callback__(reference)
            tracer._generator_collection("stop", {})
        return original(value)
    monkeypatch.setattr(fp, "_integer", integer)
    try:
        actual = fp.fingerprint_details(recorder._size_rows)
        assert triggered
        assert actual == expected
        assert actual.visited == expected.visited
        assert fid in recorder._size_rows
        recorder._drain_generator_cleanup()
        assert fid not in recorder._size_rows
    finally:
        recorder._active = False
        recorder._release_frame(fid)
        generator.close()


def test_gc_cleanup_never_takes_stream_lock_under_the_stats_lock():
    from types import SimpleNamespace
    from ldr import fingerprint as fp, tracer
    recorder = tracer.Recorder([])
    recorder._active = True
    tracer._recorders.add(recorder)
    forbidden = []
    class StreamLock:
        def __enter__(self):
            if fp._stats_lock._is_owned():
                forbidden.append(True)
                raise AssertionError('stats-to-stream lock inversion')
        def __exit__(self, *args):
            pass
    recorder.call_stream = SimpleNamespace(lock=StreamLock(), active={}, deep={}, retired=[])
    def values():
        yield 1
    generator = values()
    next(generator)
    fid = id(generator.gi_frame)
    recorder._track_generator(generator.gi_frame)
    reference = recorder._generator_refs[fid]
    recorder._size_rows[fid] = [1, 2]
    try:
        with fp._stats_lock:
            tracer._generator_collection('start', {})
            reference.__callback__(reference)
            tracer._generator_collection('stop', {})
        assert forbidden == []
        assert recorder.callback_failures()['total'] == 0
        recorder._drain_generator_cleanup()
        assert fid not in recorder._size_rows
    finally:
        recorder._active = False
        recorder._release_frame(fid)
        generator.close()
