"""The record parity fixture must exercise real attrs code as well as toolz."""
import importlib.util
from pathlib import Path


def test_attrs_record_fixture_uses_attrs_and_has_both_edits():
    path=Path(__file__).parents[1]/'evaluation/same_records.py'
    import sys
    sys.path.insert(0,str(path.parent))
    spec=importlib.util.spec_from_file_location('same_records',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    for version in ('first','second'):
        text=module.source(version,pytest=True,library='attrs')
        assert 'from attrs import' in text
        assert 'from toolz import' not in text
        import ast
        tree=ast.parse(text)
        operation=next(node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name=='test_c1_attrs_operations')
        assert {'define','evolve'} <= {node.id for node in ast.walk(operation) if isinstance(node,ast.Name)}
        # Test the edit protocol without requiring the downloaded fixture's deps.
        tree.body=[node for node in tree.body if not isinstance(node,ast.ImportFrom) and node is not operation]
        scope={};exec(compile(tree,'fixture','exec'),scope)
        for name,function in scope.items():
            if name.startswith('test_'): function()


def test_record_gate_disables_the_existing_timeout(tmp_path,monkeypatch):
    import sys
    sys.path.insert(0,str(Path(__file__).parents[1]/'evaluation'))
    import same_records
    (tmp_path/'tests').mkdir()
    calls=[]
    monkeypatch.setattr(same_records.overhead,'environment',lambda *args:{})
    monkeypatch.setattr(same_records.overhead,'clean',lambda *args:None)
    monkeypatch.setattr(same_records.overhead,'timed',lambda command,*args:calls.append(command))
    monkeypatch.setattr(same_records,'dump',lambda *args,**kw:{})
    monkeypatch.setattr(same_records,'raw_tables',lambda *args:{})
    traced=[sys.executable,'-m','ldr','run','tests/upstream.py','--','-p','no:cacheprovider']
    same_records.run_and_dump('attrs',(tmp_path,None,traced),tmp_path)
    assert len(calls)==2
    assert all('--timeout=0' not in command[:command.index('--')] for command in calls)


def test_raw_comparison_rejects_marshal_reference_flag_differences():
    import marshal
    import same_records

    encoded = marshal.dumps('identical text')
    alternate = bytes([encoded[0] ^ 0x80]) + encoded[1:]
    assert marshal.loads(encoded) == marshal.loads(alternate)
    difference = same_records.first_differing_row(
        'call_records', [(1, 4, encoded)], [(1, 4, alternate)], ('worker', 'ordinal', 'parts'))
    assert difference is None


def test_raw_comparison_reports_first_difference_only():
    import same_records

    difference = same_records.first_differing_row(
        'stream_values', [(1, 2, b'first'), (1, 3, b'later')],
        [(1, 2, b'FIRST'), (1, 3, b'LATER')], ('worker', 'ordinal', 'payload'))
    assert difference['key'] == {'worker': 1, 'ordinal': 2}
    assert difference['before_hex'] == b'first'.hex()
    assert difference['after_hex'] == b'FIRST'.hex()


def test_raw_comparison_includes_missing_rows():
    import same_records

    difference = same_records.first_differing_row(
        'value_sizes', [(1, 'f', 8)], [], ('worker', 'address', 'nodes'))
    assert difference['key'] == {'worker': 1, 'address': 'f'}
    assert difference['after_hex'] is None



def test_raw_snapshot_does_not_reserialize_json(tmp_path, monkeypatch):
    import sqlite3
    import same_records

    (tmp_path / ".ldr").mkdir()
    payload = b'{ "b":2, "a":1, "ms":3 }'
    with sqlite3.connect(tmp_path / ".ldr" / "traces.sqlite3") as connection:
        connection.execute("create table runs (id text, started_ns integer)")
        connection.execute("insert into runs values ('run', 1)")
        connection.execute("create table stream_values (run_id text, worker integer, ordinal integer, payload blob)")
        connection.execute("insert into stream_values values ('run', 1, 2, ?)", (payload,))
    monkeypatch.setattr(same_records, "TABLES", {"stream_values": ("worker, ordinal, payload", "worker, ordinal")})
    saved = same_records.raw_tables(tmp_path)["stream_values"]
    assert saved["columns"] == ["worker", "ordinal", "payload"]
    assert saved["rows"] == [[1, 2, {"blob_hex": payload.hex()}]]


def test_clock_values_are_excluded_but_other_bytes_stay_raw(capsys):
    import same_records
    a = b'{"elapsed_ms":1, "timing":{"elapsed_ms":2,"children_ms":3,"own_ms":4,"suspended_ms":5},"evidence":"x"}'
    b = b'{"elapsed_ms":10, "timing":{"elapsed_ms":20,"children_ms":30,"own_ms":40,"suspended_ms":50},"evidence":"x"}'
    fields = ('worker', 'ordinal', 'payload')
    counts = {}
    assert same_records.first_differing_row('stream_calls', [('main', 1, a)], [('main', 1, b)], fields, counts) is None
    assert counts == {'stream_calls.payload.elapsed_ms': 2, 'stream_calls.payload.timing.elapsed_ms': 2,
                      'stream_calls.payload.timing.children_ms': 2, 'stream_calls.payload.timing.own_ms': 2,
                      'stream_calls.payload.timing.suspended_ms': 2}
    changed = b.replace(b'"evidence":"x"', b'"evidence": "x"')
    assert same_records.first_differing_row('stream_calls', [('main', 1, a)], [('main', 1, changed)], fields, {})['column'] == 'payload'


def test_compare_prints_each_clock_exclusion(capsys):
    import json

    import same_records

    payloads = [b'{"elapsed_ms":1,"timing":{"elapsed_ms":2,"children_ms":3,"own_ms":4,"suspended_ms":5}}',
                b'{"elapsed_ms":6,"timing":{"elapsed_ms":7,"children_ms":8,"own_ms":9,"suspended_ms":10}}']
    verdicts = [[str(i), 'f', verdict] for i, verdict in enumerate(same_records.VERDICTS)]
    def snapshot(payload):
        return {'verdicts': verdicts, 'raw_tables': {'stream_calls': {
            'columns': ['worker', 'ordinal', 'payload'],
            'rows': [['main', 1, {'blob_hex': payload.hex()}]]}}}
    assert same_records.compare('fixture', snapshot(payloads[0]), snapshot(payloads[1]))
    output = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    counts = next(item['excluded_clock_values'] for item in output if 'excluded_clock_values' in item)
    assert set(counts) == {'.'.join(field) for field in same_records.CLOCK_FIELDS}
    assert {value for key, value in counts.items() if key.startswith('stream_calls.')} == {2}
    assert counts['stream_summary.summary.previous_load_s'] == 0


def test_previous_load_time_is_counted_without_reserializing_summary():
    import same_records
    counts = {}
    columns = ('worker', 'summary')
    a = [('main', '{"previous_load_s": 1.25, "count":3}')]
    b = [('main', '{"previous_load_s": 4.75, "count":3}')]
    assert same_records.first_differing_row('stream_summary', a, b, columns, counts) is None
    assert counts == {'stream_summary.summary.previous_load_s': 2}
    assert same_records.first_differing_row('stream_summary', a, [('main', b[0][1].replace('"count":3', '"count": 3'))], columns, {})


def test_strict_decoded_marshal_and_flag_count():
    import marshal, struct, same_records
    a = marshal.dumps('flag')
    b = bytes([a[0] ^ 0x80]) + a[1:]
    counts = {}
    assert same_records.first_differing_row('call_records', [(1, a)], [(1, b)], ('worker', 'parts'), counts) is None
    assert counts['marshal_equal.call_records.parts']['count'] == 1
    pairs = [(1, True), (1, 1.0), (0.0, -0.0), ((1,), [1]),
             (struct.unpack('<d', bytes.fromhex('010000000000f87f'))[0], struct.unpack('<d', bytes.fromhex('020000000000f87f'))[0])]
    for left, right in pairs:
        assert same_records.first_differing_row('call_records', [(1, marshal.dumps(left))], [(1, marshal.dumps(right))], ('worker','parts'), {})


def test_labelled_span_exclusion_is_counted():
    import same_records
    label = b'<id-order group 0..1>'
    a = b'prefix {' + label + b'A, B</id-order group>, C} suffix'
    b = b'prefix {' + label + b'B, A</id-order group>, C} suffix'
    counts = {}
    assert same_records.first_differing_row('stream_values', [(1, a)], [(1, b)], ('worker','payload'), counts) is None
    assert counts['labelled_id_order_spans'] == 2
    assert same_records.first_differing_row('stream_values', [(1, a)], [(1, b.replace(b', C}', b', D}'))], ('worker','payload'), {})


def test_summary_differences_are_reported_without_failing_gate(capsys):
    import json, same_records
    def side(number, signature):
        verdicts = [[str(i),'f',v] for i,v in enumerate(same_records.VERDICTS)]
        return {'verdicts':verdicts, 'raw_tables': {
            'stream_summary': {'columns':['worker','summary'], 'rows':[['main', json.dumps({'fingerprint':{'tmp_normalized':number},'previous_load_s':number})]]},
            'call_records': {'columns':['worker','ordinal','signature'], 'rows':[['main',1,signature]]}}}
    assert same_records.compare('attrs',side(10,'digest'),side(11,'digest'))
    output=capsys.readouterr().out
    assert 'tmp_normalized' in output and '10' in output and '11' in output
    assert 'previous_load_s' in output
    assert not same_records.compare('attrs',side(10,'digest'),side(11,'other'))


def test_call_timing_differences_printed_without_gating(capsys):
    import json, same_records
    columns = ['worker','ordinal','payload']
    def side(elapsed):
        return {'stream_calls': {'columns':columns,'rows':[['main',1,json.dumps({'elapsed_ms':elapsed,'timing':{'elapsed_ms':elapsed,'own_ms':elapsed,'children_ms':0,'suspended_ms':0}})]]}}
    assert same_records.compare_raw_tables('fixture',side(1),side(2)) is None
    text=capsys.readouterr().out
    assert 'stream_calls.payload.elapsed_ms' in text and '"before": 1' in text and '"after": 2' in text


def test_legacy_call_clock_values_are_counted_without_masking_evidence():
    import sys
    sys.path.insert(0, str(Path(__file__).parents[1] / "evaluation"))
    import same_records
    before = b'{"ms":1,"timing":{"elapsed_ms":1,"own_ms":1,"children_ms":0,"suspended_ms":0},"error":"x"}'
    after = b'{"ms":2,"timing":{"elapsed_ms":2,"own_ms":2,"children_ms":0,"suspended_ms":0},"error":"x"}'
    counts = {}
    left = same_records._without_clocks('calls', 'payload', before, counts)
    right = same_records._without_clocks('calls', 'payload', after, counts)
    assert left == right
    assert counts['calls.payload.ms'] == 2
    assert left != same_records._without_clocks('calls', 'payload', after.replace(b'"x"', b'"y"'), {})


def test_reference_capture_uses_the_reference_checkout_tool(tmp_path):
    import sys
    sys.path.insert(0,str(Path(__file__).parents[1]/"evaluation"))
    import same_records
    import json
    checkout = tmp_path/'reference'
    (checkout/'evaluation').mkdir(parents=True)
    (checkout/'evaluation/same_records.py').write_text(
        'import json,sys\n'
        'assert sys.argv[1] == "--a"\n'
        'name=sys.argv[sys.argv.index("--only")+1]\n'
        'print(json.dumps({name:{"owner":"reference tool"}}))\n')
    assert same_records.capture_other_checkout(checkout, tmp_path, 'orders', tmp_path) == {'owner':'reference tool'}
