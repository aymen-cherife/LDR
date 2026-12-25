"""Read test assertions from real streamed evidence, never a recorder-owned run tree."""
import json
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from ldr.tracer import Recorder as StreamingRecorder
from ldr.sqlite_store import TraceStore, storage_settings
from ldr.call_stream import CallStream
from ldr.node import Node


class Recorder:
    def __init__(self, scope, **options):
        self._directory = tempfile.TemporaryDirectory(prefix='ldr-test-recorded-calls-')
        directory = Path(self._directory.name)
        self._store = TraceStore.start(directory, {'runner':'run','target':'test-fixture'}, *storage_settings(directory))
        self._store.full_tests = ('*',)
        self._stream = CallStream(self._store, 'test')
        self._recorder = StreamingRecorder(scope, **options)
        self._recorder.call_stream = self._stream

    def __getattr__(self, name):
        return getattr(self._recorder, name)

    def start(self):
        return self._recorder.start()

    def stop(self):
        self._recorder.stop()
        self._stream.flush()

    @property
    def roots(self):
        self._stream.flush()
        with closing(sqlite3.connect(self._store.path)) as c:
            rows = c.execute('SELECT ordinal, parent, frame_id, function, error FROM call_records_stage WHERE run_id=? ORDER BY ordinal', (self._store.run_id,)).fetchall()
            detail = dict(c.execute('SELECT frame_id,payload FROM stream_calls WHERE run_id=?', (self._store.run_id,)))
        nodes = {}
        roots = []
        by_address = {}
        for ordinal,parent,address,function,error in rows:
            data = json.loads(detail.get(address,'{}'))
            file,line = self._stream.locations.get(function, ('',0))
            node = Node(name=function.rsplit(':',1)[-1], in_=dict(data.get('input_preview') or {}),
                        in_fp=dict(data.get('entry') or {}), out=data.get('output_preview'),
                        out_fp=data.get('return'), error=data.get('error') or error,
                        frame_id=address, file=file, source_id=function.rsplit(':',1)[0], line=line,
                        ms=(data.get('timing') or {}).get('elapsed_ms', 0), timing=data.get('timing'), input_changes=data.get('input_changes') or {})
            nodes[ordinal] = node
            by_address[address] = node
            prefix = address.rsplit("/", 1)[0] if "/" in address else ""
            matches = [(text, value) for text,value in by_address.items() if address.startswith(text + "/")]
            owner = max(matches, key=lambda item: len(item[0]))[1] if matches else nodes.get(parent)
            if owner is None:roots.append(node)
            else:owner.children.append(node)
        def handled(node):
            for child in node.children:
                if child.error and not node.error:child.handled=True
                handled(child)
        for node in roots:handled(node)
        return roots

    def __del__(self):
        store = self.__dict__.get('_store')
        if store is not None:
            store.close()
        directory = self.__dict__.get('_directory')
        if directory is not None:
            directory.cleanup()
