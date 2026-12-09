"""Run one Rich fixture with the experimental hot-path probe.

Usage: python evaluation/hotpath_probe/run_probe.py F|P native|python OUTPUT
Validate gating records with the probe enabled and disabled before measurement.
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path[:0] = [str(REPO / 'evaluation'), str(REPO)]
import overhead
from ldr.store import read_result
from ldr import processes

FIXTURE, READER, output = sys.argv[1:]
if FIXTURE not in ('F', 'P') or READER not in ('native', 'python'):
    raise SystemExit('expected F|P native|python OUTPUT')
out = Path(output).resolve(); out.mkdir(parents=True, exist_ok=True)
root, _, traced = overhead.build(Path(tempfile.gettempdir()) / 'ldr-c2b', 'rich')
failures = ['tests/test_card.py::test_card_render', 'tests/test_markdown.py::test_inline_code_in_table_cells',
 'tests/test_syntax.py::test_python_render', 'tests/test_syntax.py::test_python_render_simple',
 'tests/test_syntax.py::test_python_render_simple_passing_lexer_instance',
 'tests/test_syntax.py::test_python_render_indent_guides', 'tests/test_syntax.py::test_option_no_wrap',
 'tests/test_syntax.py::test_syntax_highlight_ranges']
if FIXTURE == 'F':
    traced = traced[:4] + failures + traced[traced.index('--'):]
i = traced.index('--'); traced = traced[:i] + ['--timeout=0'] + traced[i:]
env = overhead.environment(REPO, root); env['PYTHONHASHSEED'] = '0'
if os.environ.get('LDR_HOTPATH_OUT'): env['LDR_HOTPATH_OUT'] = str(out)
else: env.pop('LDR_HOTPATH_OUT', None)
with tempfile.TemporaryDirectory(prefix='ldr-hotpath-hook-') as tmp:
    hook = Path(tmp)
    source = "import runpy\n" + ("import sys\nsys.modules['ldr._native']=None\n" if READER == 'python' else '')
    source += 'runpy.run_path(' + repr(str(HERE / 'sitecustomize.py')) + ')\n'
    (hook / 'sitecustomize.py').write_text(source)
    env['PYTHONPATH'] = str(hook) + os.pathsep + str(HERE) + os.pathsep + env['PYTHONPATH']
    overhead.clean(root)
    with (out / 'machine.log').open('w') as machine:
        processes.run([sys.executable, '-m', 'ldr', 'check_machine'], cwd=out, env=env,
                      stdout=machine, stderr=machine)
    with (out / 'run.log').open('w') as log:
        start = time.perf_counter(); result = processes.run(traced, cwd=root, env=env, stdout=log, stderr=log)
        wall = time.perf_counter() - start
status = read_result(root / '.ldr' / 'last.json')
program_wall = status['status']['timing']['execution_seconds']
rows = []
for path in sorted(out.glob('*.json')):
    if path.name == 'result.json': continue
    data = json.loads(path.read_text()); rows.append((path.name, data))
plain = 0.59 if FIXTURE == 'F' else 0.944
calls = status['status'].get('recorded_nodes', 0)
print('recorded_calls', calls)
print('Proxy boundaries: set ordering includes immediate set rendering; backrefs include leaf rendering; writer wait includes recv; SQLite context exit includes commit or rollback.')
print(f'fixture={FIXTURE} reader={READER} hashseed=0 exit={result.returncode} traced_wall={wall:.3f} program_wall={program_wall:.3f} plain_wall={plain:.3f} added={program_wall-plain:.3f}')
print('process bucket count exclusive_s share_program ns_per_event')
sum_program=0
for process, data in rows:
    for name, (count, ns) in sorted(data['rows'].items()):
        if name != '_empty_timer' and not name.endswith('hold_inclusive'):
            if process.startswith('program-') and name.startswith('recording.'): sum_program += ns
        print(f'{process} {name} {count} {ns/1e9:.6f} {ns/1e9/program_wall:.6f} {ns/count if count else 0:.0f}')
    print('calibration',process,'empty_timer_ns',data['empty_timer_ns'],'dispatch_pair_ns',data['dispatch_pair_ns'],'dispatch_estimate_s', (data['dispatch_pair_ns'] or 0)*calls/1e9)
    for value in data['largest_values']: print('largest',process,json.dumps(value))
dispatch = next(((data['dispatch_pair_ns'] or 0) * calls / 1e9 for process, data in rows if process.startswith('program-')), 0)
print('program_exclusive_sum',sum_program/1e9,'estimated_dispatch',dispatch,'remainder',program_wall-sum_program/1e9-dispatch)
print('timer_count', sum(row[0] for _, data in rows for name, row in data['rows'].items() if name != '_empty_timer'))
for process, data in rows:
    for batch in data.get('batch_bytes', []): print('batch_bytes', process, json.dumps(batch))
