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
    from time import perf_counter_ns, thread_time_ns
    from timers import Exclusive

    clock = Exclusive()
    events = []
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
                     '_attach', '_start_capture', '_arguments', '_argument_fingerprints', '_mutable_argument_evidence',
                     '_caller_receiver', '_matching_stack', '_close',
                     '_timing_parent', '_finish_timing', '_charge'):
            wrap(tracer.Recorder, name, 'Recorder.' + name)
        from ldr.previous import Previous
        wrap(Previous, 'covers', 'Previous.covers')
        wrap(tracer.Recorder, '_resumed', 'Recorder._resumed')
        wrap(tracer.CallTiming, 'snapshot', 'timing.snapshot')
        wrap(tracer, '_push_stack', 'stack.push')
        sizes = '_take_sizes' if hasattr(tracer.Recorder, '_take_sizes') else '_send_sizes'
        wrap(tracer.Recorder, sizes, 'Recorder._send_sizes')
        for name in ('start', 'close', 'add_sizes', 'add_cost', '_collect_rows', 'note_call', 'frame_address', '_compare', 'flush'):
            wrap(call_stream.CallStream, name, 'CallStream.' + name)
        wrap(call_stream, '_open_rows', 'rows.setup')
        wrap(call_stream, '_own_rows', 'rows.register_thread')
        wrap(native_bridge.Readers, 'capture', 'signature.native')
        wrap(native_bridge.Fallback, 'start', 'signature.delegated_start')
        wrap(native_bridge.Fallback, 'advance', 'signature.delegated_advance')
        wrap(fingerprint._Walk, 'encode', 'signature.python_walk')
        wrap(fingerprint, '_fingerprint_details', 'signature.walk')
        if hasattr(call_stream, 'call_capture'):
            wrap(call_stream.call_capture, 'prepare', 'capture.call_parts')
        wrap(call_stream.CallStream, '_flush_periodically', 'lifecycle')
        wrap(node._StateObjects, '__init__', 'state.prepass')
        wrap(node, '_state_value', 'state.render')
        original_parts = node._state_parts
        def state_parts(value, pieces, path, active):
            branch = 'set_ordering_and_immediate_set_render' if type(value) in (set, frozenset) else 'backrefs_and_leaf_render' if id(value) in active or id(value) in active.first else 'immediate_render'
            iterator = original_parts(value, pieces, path, active)
            while True:
                with clock.measure(role() + '.state.' + branch):
                    try: child = next(iterator)
                    except StopIteration: return
                yield child
        node._state_parts = state_parts
        original_details = fingerprint.fingerprint_details
        def details(*args, **kwargs):
            result = None
            name = role() + '.signature.cache_dispatch'
            prior = list(clock.rows.get(name, (0, 0)))
            try:
                with clock.measure(name):
                    result = original_details(*args, **kwargs)
                    return result
            finally:
                after = clock.rows[name]
                delta = [after[0] - prior[0], after[1] - prior[1]]
                after[0] -= delta[0]; after[1] -= delta[1]
                label = role() + ('.signature.cache_hit' if result is not None and not result.visited else '.signature.cache_miss')
                row = clock.rows.setdefault(label, [0, 0])
                row[0] += delta[0]; row[1] += delta[1]
        fingerprint.fingerprint_details = tracer.fingerprint_details = details
        import heapq
        original_capture = call_stream.capture_value
        def measured_value(value, fingerprint_token):
            frame = sys._getframe(1)
            reason = 'unknown'
            while frame:
                loc = frame.f_locals
                if loc.get('reasons'):
                    reason = '+'.join(loc['reasons']); break
                if isinstance(loc.get('detail'), str):
                    reason = loc['detail']
                frame = frame.f_back
            start = perf_counter_ns()
            with clock.measure(role() + '.detail.' + reason):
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
        append = RemoteStore.append_stream
        def append_stream(self, worker, rows, fingerprints=(), sizes=()):
            start, cpu = perf_counter_ns(), thread_time_ns()
            events.append({'event':'append_begin', 'at_ns':start, 'role':role(), 'calls':len(fingerprints)})
            try:
                with clock.measure(role()+'.RemoteStore.append_stream'):
                    return append(self, worker, rows, fingerprints, sizes)
            finally:
                events.append({'event':'append_end', 'at_ns':perf_counter_ns(), 'role':role(),
                               'cpu_ns':thread_time_ns()-cpu, 'calls':len(fingerprints)})
        RemoteStore.append_stream = append_stream
        wrap(_Client, 'send', 'writer.send')
        wrap(_Client, 'request', 'writer.request_overhead')
        batch_bytes = []
        original_client_init = _Client.__init__
        class ConnectionProbe:
            def __init__(self, connection): self.connection = connection
            def send_bytes(self, buffer, *args, **kwargs):
                batch_bytes.append({'role': role(), 'bytes': len(buffer)})
                with clock.measure(role() + '.writer.send_bytes'):
                    return self.connection.send_bytes(buffer, *args, **kwargs)
            def recv_bytes(self, *args, **kwargs):
                with clock.measure(role() + '.writer.wait_ack'):
                    return self.connection.recv_bytes(*args, **kwargs)
            def __getattr__(self, name): return getattr(self.connection, name)
        def client_init(client, *args, **kwargs):
            original_client_init(client, *args, **kwargs)
            client.connection = ConnectionProbe(client.connection)
        _Client.__init__ = client_init
        original_lock = call_stream.RLock
        lock_labels = {
            who + '.CallStream.' + method: label
            for who in ('recording', 'flusher')
            for method, label in (('start', '.start.lock'), ('add_cost', '.cost.lock'),
                                  ('add_sizes', '.sizes.lock'), ('flush', '.rows.lock'))
        }
        class TimedLock:
            def __init__(self):
                self.lock = original_lock()
                self.local = threading.local()
            def acquire(self, *args, **kwargs):
                timers = getattr(clock.local, 'stack', ())
                owner = timers[-1][2] if timers else None
                label = lock_labels.get(owner, '.lock')
                with clock.measure(role() + label + '.wait'):
                    ok = self.lock.acquire(*args, **kwargs)
                if ok:
                    stack = getattr(self.local, 'stack', [])
                    timer = clock.measure(role() + label + '.hold'); timer.__enter__()
                    stack.append(timer); self.local.stack = stack
                return ok
            def release(self):
                timer = self.local.stack.pop()
                timer.__exit__(None, None, None)
                return self.lock.release()
            def __enter__(self): self.acquire(); return self
            def __exit__(self, *args): self.release()
            def _release_save(self):
                site = sys._getframe(1).f_back
                name = site.f_code.co_name if site is not None else ''
                kind = 'bound' if name in ('close','flush') else 'idle' if name == '_flush_periodically' else 'finish' if name == 'finish' else 'other'
                owner = site.f_locals.get('self') if site is not None else None
                if isinstance(owner, call_stream.CallStream):
                    events.append({'event':'wait_begin', 'at_ns':perf_counter_ns(), 'role':role(),
                                   'kind':kind, 'pending':len(owner.pending_fp),
                                   'inflight':getattr(owner,'_inflight',0), 'batch_size':owner.store.batch_size})
                timer = clock.measure(role()+'.condition.'+kind)
                timer.__enter__()
                try:
                    return self.lock._release_save(), timer
                except BaseException:
                    timer.__exit__(*sys.exc_info())
                    raise
            def _acquire_restore(self, state):
                saved, timer = state
                try:
                    return self.lock._acquire_restore(saved)
                finally:
                    timer.__exit__(*sys.exc_info())
                    events.append({'event':'wait_end', 'at_ns':perf_counter_ns(), 'role':role()})
            def __getattr__(self, name): return getattr(self.lock, name)
        call_stream.RLock = TimedLock
        original_time = call_stream.time
        class CallStreamTime:
            def sleep(self, seconds):
                with clock.measure(role()+'.condition.idle'):
                    return original_time.sleep(seconds)
            def __getattr__(self, name): return getattr(original_time, name)
        call_stream.time = CallStreamTime()
    else:
        import sqlite3
        from ldr.sqlite_store import TraceStore
        from ldr.previous import Comparison
        original_record = Comparison.record
        def comparison_record(self, fingerprints):
            with clock.measure("supervisor.Comparison.record"):
                return original_record(self, fingerprints)
        Comparison.record = comparison_record
        original_fingerprints = TraceStore._append_fingerprints
        def append_fingerprints(self, *args, **kwargs):
            with clock.measure("supervisor.fingerprint_rows"):
                return original_fingerprints(self, *args, **kwargs)
        TraceStore._append_fingerprints = append_fingerprints
        append = TraceStore.append_stream
        def append_stream(self, worker, rows, fingerprints=(), sizes=()):
            start, cpu = perf_counter_ns(), thread_time_ns()
            try:
                with clock.measure('supervisor.append_stream'):
                    return append(self, worker, rows, fingerprints, sizes)
            finally:
                events.append({'event':'append', 'start_ns':start, 'end_ns':perf_counter_ns(),
                               'cpu_ns':thread_time_ns()-cpu, 'calls':len(fingerprints)})
        TraceStore.append_stream = append_stream
        connect = sqlite3.connect
        class MeasuredConnection(sqlite3.Connection):
            def execute(self, *args, **kwargs):
                with clock.measure('supervisor.execute'):
                    return super().execute(*args, **kwargs)
            def executemany(self, *args, **kwargs):
                with clock.measure('supervisor.executemany'):
                    words = args[0].split(None, 3)
                    table = words[2] if len(words) > 2 and words[:2] == ['INSERT', 'INTO'] else 'other'
                    with clock.measure('supervisor.insert.'+table):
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
        target.write_text(json.dumps({'rows': clock.rows, 'empty_timer_ns': empty_ns, 'dispatch_pair_ns': dispatch_pair_ns, 'largest_values': sorted(largest, reverse=True), 'batch_bytes': batch_bytes if PROGRAM else [], 'events':events}), encoding='utf8')
    atexit.register(save)
