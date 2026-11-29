"""Development-only hot path timings; inactive without LDR_HOTPATH_OUT."""
import os
import sys

OUT = os.environ.get('LDR_HOTPATH_OUT')
PROGRAM = os.environ.get('LDR_RUN_CHILD') == '1'
SUPERVISOR = 'ldr.supervisor' in sys.orig_argv and '--run' in sys.orig_argv

if OUT and (PROGRAM or SUPERVISOR):
    import atexit
    import functools
    import json
    import threading
    from pathlib import Path
    from time import perf_counter_ns
    from timers import Exclusive

    clock = Exclusive()
    timer_start = perf_counter_ns()
    with clock.measure('_empty_timer'):
        pass
    empty_ns = perf_counter_ns() - timer_start

    def role():
        return 'flusher' if threading.current_thread().name == 'ldr-flush' else 'recording'

    def wrap(owner, name, label=None):
        original = getattr(owner, name, None)
        if original is None:
            return
        @functools.wraps(original)
        def measured(*args, **kwargs):
            with clock.measure(role() + '.' + (label or name)):
                return original(*args, **kwargs)
        setattr(owner, name, measured)

    dispatch_pair_ns = None
    if PROGRAM and hasattr(sys, 'monitoring'):
        monitoring = sys.monitoring
        tool_id = next((i for i in range(6) if monitoring.get_tool(i) is None), None)
        if tool_id is not None:
            def empty_event(*args): pass
            def sample(): return None
            monitoring.use_tool_id(tool_id, 'ldr-hotpath-calibration')
            try:
                monitoring.register_callback(tool_id, monitoring.events.PY_START, empty_event)
                monitoring.register_callback(tool_id, monitoring.events.PY_RETURN, empty_event)
                t = perf_counter_ns()
                for _ in range(10000): sample()
                baseline = perf_counter_ns() - t
                monitoring.set_events(tool_id, monitoring.events.PY_START | monitoring.events.PY_RETURN)
                t = perf_counter_ns()
                for _ in range(10000): sample()
                measured = perf_counter_ns() - t
                monitoring.set_events(tool_id, 0)
                dispatch_pair_ns = (measured - baseline) / 10000
            finally:
                monitoring.set_events(tool_id, 0)
                monitoring.free_tool_id(tool_id)
    largest = []
    if PROGRAM:
        from ldr import tracer, fingerprint, node, call_stream, native_bridge, value_capture
        from ldr.sink import RemoteStore, _Client
        for name in ('_metadata', '_address_key', '_next_address', '_new_node', '_new_shadow',
                     '_attach', '_start_capture', '_arguments', '_mutable_argument_evidence',
                     '_caller_receiver', '_matching_stack', '_close', '_send_sizes',
                     '_timing_parent', '_finish_timing'):
            wrap(tracer.Recorder, name, 'Recorder.' + name)
        for name in ('start', 'close', 'add_sizes', 'note_call', 'frame_address', '_compare', 'flush'):
            wrap(call_stream.CallStream, name, 'CallStream.' + name)
        wrap(native_bridge.Readers, 'capture', 'signature.native')
        wrap(native_bridge.Fallback, 'start', 'signature.delegated_start')
        wrap(native_bridge.Fallback, 'advance', 'signature.delegated_advance')
        wrap(fingerprint._Walk, 'encode', 'signature.python_walk')
        wrap(fingerprint, '_fingerprint_details', 'signature.walk')
        wrap(node._StateObjects, '__init__', 'state.prepass')
        wrap(node, '_state_value', 'state.render')
        import heapq
        original_capture = call_stream.capture_value
        def measured_value(value, fingerprint_token):
            start = perf_counter_ns()
            with clock.measure(role() + '.detail.capture'):
                result = original_capture(value, fingerprint_token)
            elapsed = perf_counter_ns() - start
            encoded = result[1]
            if encoded is not None:
                frame = sys._getframe(1)
                function = None
                reasons = None
                while frame:
                    loc = frame.f_locals
                    if 'reasons' in loc:
                        reasons = list(loc['reasons'])
                    candidate = loc.get('frame')
                    if hasattr(candidate, 'f_code'):
                        function = candidate.f_code.co_qualname
                    frame = frame.f_back
                record = (len(encoded), elapsed, type(value).__module__ + '.' + type(value).__qualname__, function or '', repr(reasons))
                if len(largest) < 10: heapq.heappush(largest, record)
                elif record > largest[0]: heapq.heapreplace(largest, record)
            return result
        call_stream.capture_value = measured_value
        wrap(RemoteStore, 'append_stream', 'RemoteStore.append_stream')
        wrap(_Client, 'send', 'writer.send')
        wrap(_Client, 'request', 'writer.request_send_and_wait')
        original_lock = call_stream.RLock
        class TimedLock:
            def __init__(self):
                self.lock = original_lock()
                self.local = threading.local()
            def acquire(self, *args, **kwargs):
                with clock.measure(role() + '.lock.wait'):
                    ok = self.lock.acquire(*args, **kwargs)
                if ok:
                    stack = getattr(self.local, 'stack', [])
                    stack.append(perf_counter_ns()); self.local.stack = stack
                return ok
            def release(self):
                start = self.local.stack.pop()
                elapsed = perf_counter_ns() - start
                with clock.lock:
                    row = clock.rows.setdefault(role() + '.lock.hold_inclusive', [0, 0])
                    row[0] += 1; row[1] += elapsed
                return self.lock.release()
            def __enter__(self): self.acquire(); return self
            def __exit__(self, *args): self.release()
            def __getattr__(self, name): return getattr(self.lock, name)
        call_stream.RLock = TimedLock
    else:
        import sqlite3
        from ldr.sqlite_store import TraceStore
        wrap(TraceStore, 'append_stream', 'supervisor.append_stream')
        connect = sqlite3.connect
        class MeasuredConnection(sqlite3.Connection):
            def execute(self, *args, **kwargs):
                with clock.measure('supervisor.execute'):
                    return super().execute(*args, **kwargs)
            def executemany(self, *args, **kwargs):
                with clock.measure('supervisor.executemany'):
                    return super().executemany(*args, **kwargs)
            def __exit__(self, *args):
                with clock.measure('supervisor.commit_or_rollback'):
                    return super().__exit__(*args)
        def measured_connect(*args, **kwargs):
            kwargs['factory'] = MeasuredConnection
            with clock.measure('supervisor.connect'):
                return connect(*args, **kwargs)
        sqlite3.connect = measured_connect

    def save():
        Path(OUT).mkdir(parents=True, exist_ok=True)
        target = Path(OUT) / (('program' if PROGRAM else 'supervisor') + '-' + str(os.getpid()) + '.json')
        target.write_text(json.dumps({'rows': clock.rows, 'empty_timer_ns': empty_ns, 'dispatch_pair_ns': dispatch_pair_ns, 'largest_values': sorted(largest, reverse=True)}), encoding='utf8')
    atexit.register(save)
