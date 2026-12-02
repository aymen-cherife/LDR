"""Thread-local exclusive-time accounting for the developer probe."""
from contextlib import contextmanager
from threading import local, Lock
from time import perf_counter_ns


class Exclusive:
    def __init__(self, clock=perf_counter_ns):
        self.clock = clock
        self.local = local()
        self.rows = {}
        self.lock = Lock()

    @contextmanager
    def measure(self, name):
        stack = getattr(self.local, 'stack', None)
        if stack is None:
            stack = self.local.stack = []
        frame = [self.clock(), 0, name]
        stack.append(frame)
        try:
            yield
        finally:
            elapsed = self.clock() - frame[0]
            stack.pop()
            if stack:
                stack[-1][1] += elapsed
            with self.lock:
                row = self.rows.setdefault(name, [0, 0])
                row[0] += 1
                row[1] += elapsed - frame[1]
