"""A batch in transit shares the existing loss allowance with pending calls."""
import threading
from types import SimpleNamespace

from ldr.call_stream import CallStream


def test_partial_batch_ack_does_not_hold_the_recording_lock():
    entered, release, continued = threading.Event(), threading.Event(), threading.Event()
    received = []

    def append(worker, rows, fingerprints, sizes):
        entered.set()
        assert release.wait(10)
        received.extend(fingerprints)
        return len(rows)

    store = SimpleNamespace(remote=True, capture_boundaries=False, reference_run=None,
                            batch_size=4, capture_deep=False, first_calls=8, last_calls=2, append_stream=append,
                            finish_stream=lambda *args: None)
    stream = CallStream(store, 'main')
    row = (1, 'f#1', None, 'f', None, [], None, b'sig', None)
    with stream.lock:
        stream.pending_fp.append(row)
    assert entered.wait(10)

    def record():
        stream.add_sizes('f#2', [('entry', 'argument', 'x', 'int', 1)])
        continued.set()

    thread = threading.Thread(target=record)
    thread.start()
    try:
        assert continued.wait(2), 'recording waited for a partial batch acknowledgement'
    finally:
        release.set()
        thread.join(10)
        stream.finish()
    assert received == [row]


def test_pending_and_inflight_share_one_batch_allowance():
    entered, release, blocked = threading.Event(), threading.Event(), threading.Event()
    received = []

    def append(worker, rows, fingerprints, sizes):
        entered.set()
        assert release.wait(10)
        received.extend(fingerprints)
        return len(rows)

    store = SimpleNamespace(remote=True, capture_boundaries=False, reference_run=None,
                            batch_size=4, capture_deep=False, capture_lines=False,
                            first_calls=8, last_calls=2, append_stream=append,
                            finish_stream=lambda *args: None)
    stream = CallStream(store, 'main')
    first = (1, 'f#1', None, 'f', None, [], None, b'sig', None)
    with stream.lock:
        stream.pending_fp.append(first)
    assert entered.wait(10)
    frames = [SimpleNamespace(f_back=None) for _ in range(4)]
    original_wait = stream._batch_ready.wait

    def wait(timeout=None):
        if threading.current_thread() is producer:
            blocked.set()
        return original_wait(timeout)

    stream._batch_ready.wait = wait

    def record():
        for index, frame in enumerate(frames, 2):
            stream.start(frame, f'f#{index}', 'f', {}, None, detail=False)
            stream.close(frame, f'f#{index}', {}, 'a' * 32, None, None, None)

    producer = threading.Thread(target=record)
    producer.start()
    try:
        assert blocked.wait(10)
        with stream.lock:
            assert stream._inflight + len(stream.pending_fp) == store.batch_size
    finally:
        release.set()
        producer.join(10)
        stream.finish()
    assert not producer.is_alive()
    assert [row[1] for row in received] == ['f#1', 'f#2', 'f#3', 'f#4', 'f#5']


def test_failed_stream_finishes_with_unacknowledged_pending_rows():
    store = SimpleNamespace(remote=True, capture_boundaries=False, reference_run=None,
                            batch_size=4, capture_deep=False, first_calls=8, last_calls=2,
                            append_stream=lambda *args: 0, finish_stream=lambda *args: None)
    stream = CallStream(store, 'main')
    with stream.lock:
        stream.write_failed = True
        stream.pending_fp.append((1, 'f#1', None, 'f', None, [], None, b'sig', None))
    done = threading.Event()
    def finish():
        stream.finish()
        done.set()
    thread = threading.Thread(target=finish)
    thread.start()
    try:
        assert done.wait(2), 'failed stream could not finish with pending evidence'
    finally:
        with stream.lock:
            stream.write_failed = False
            stream._batch_ready.notify_all()
        thread.join(10)


def test_supervisor_loss_keeps_the_last_acknowledged_position(tmp_path):
    received = []
    def append(worker, rows, fingerprints, sizes):
        if received:
            raise BrokenPipeError('fixture supervisor disappeared')
        received.extend(fingerprints)
        return len(rows)
    store = SimpleNamespace(remote=True, capture_boundaries=False, reference_run=None,
                            batch_size=4, capture_deep=False, first_calls=8, last_calls=2,
                            path=str(tmp_path / 'traces.sqlite3'), append_stream=append,
                            finish_stream=lambda *args: None)
    stream = CallStream(store, 'main')
    def row(n):
        return (n, f'f#{n}', None, 'f', None, [], None, b'sig', None)
    with stream._batch_ready:
        stream.pending_fp.append(row(1))
        stream.flush()
        assert stream._batch_ready.wait_for(lambda: stream.fingerprinted == 1, timeout=10)
        stream.pending_fp.append(row(2))
    summary = stream.finish()
    assert received == [row(1)]
    assert summary['fingerprinted'] == 1
    assert summary['incomplete']['calls_recorded'] == 1
    assert summary['incomplete']['last_address'] == 'f#1'
    assert 'fixture supervisor disappeared' in summary['incomplete']['error']


def test_one_way_messages_do_not_wait_for_a_batch_reply(monkeypatch):
    import marshal
    from ldr import sink
    entered, release, sent = threading.Event(), threading.Event(), threading.Event()
    messages = []
    class Connection:
        def send_bytes(self, data):
            messages.append(marshal.loads(data))
        def recv_bytes(self):
            entered.set()
            assert release.wait(10)
            return marshal.dumps(('ok',))
    monkeypatch.setattr(sink, 'Client', lambda *args, **kwargs: Connection())
    client = sink._Client('fixture|00')
    request = threading.Thread(target=lambda: client.request(('request',)))
    request.start()
    assert entered.wait(10)
    def send():
        client.send(('message',))
        sent.set()
    sender = threading.Thread(target=send)
    sender.start()
    try:
        assert sent.wait(2), 'one-way send waited for an unrelated reply'
    finally:
        release.set()
        request.join(10)
        sender.join(10)
    assert messages == [('request',), ('message',)]


def test_full_allowance_waits_before_the_completed_call_returns():
    entered, release, waiting = threading.Event(), threading.Event(), threading.Event()
    def append(*args):
        entered.set()
        assert release.wait(10)
        return 0
    store = SimpleNamespace(remote=True, capture_boundaries=False, reference_run=None,
                            batch_size=1, capture_deep=False, capture_lines=False,
                            first_calls=8, last_calls=2, append_stream=append,
                            finish_stream=lambda *args: None)
    stream = CallStream(store, 'main')
    original = stream._batch_ready.wait
    def wait(timeout=None):
        if threading.current_thread() is producer:
            waiting.set()
        return original(timeout)
    stream._batch_ready.wait = wait
    frame = SimpleNamespace(f_back=None)
    def record():
        stream.start(frame, 'f#1', 'f', {}, None, detail=False)
        stream.close(frame, 'f#1', {}, 'a' * 32, None, None, None)
    producer = threading.Thread(target=record)
    producer.start()
    try:
        assert entered.wait(10)
        assert waiting.wait(2), 'full allowance returned without waiting for acknowledgement'
    finally:
        release.set()
        producer.join(10)
        stream.finish()
