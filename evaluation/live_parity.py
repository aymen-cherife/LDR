"""Evaluation-only, same-live-value reader probe during a real recording.

Run: python evaluation/live_parity.py --fixture rich --reader native --output DIR
Extra walks restore statistics, reader selection and sketch metadata; no replay
references survive a callback. The hook is enabled only in the harness child.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / 'evaluation')]


def install(output):
    from ldr import fingerprint as fp, tracer
    from ldr.native_bridge import Reader
    import ldr._native as native
    engine = Reader(native)
    original = fp.fingerprint_details
    direct = fp._fingerprint_details
    stream = open(output, 'w', buffering=1)
    busy = False
    counts = {'values': 0, 'mismatches': 0}

    def capture(value, budget=None, *, partial_ok=False):
        nonlocal busy
        if busy:
            return original(value, budget, partial_ok=partial_ok)
        mark = fp.STATS.walks
        before = fp.STATS.tmp_normalized
        actual = original(value, budget, partial_ok=partial_ok)
        delta = fp.STATS.tmp_normalized - before
        source = 'walk' if fp.STATS.walks != mark else 'cache'
        stats = {key: getattr(fp.STATS, key) for key in fp.STATS.__slots__}
        selected = fp._native_reader
        sketches = dict(fp.SKETCH_TYPES)
        busy = True
        try:
            fp._native_reader = engine if selected is None else None
            other = direct(value, budget or fp._effective(), partial_ok,
                           sketch=budget is None and fp._effective() is not fp.DEFAULT_BUDGET)
            other_count = fp.STATS.tmp_normalized - stats['tmp_normalized']
        finally:
            fp._native_reader = selected
            for key, val in stats.items(): setattr(fp.STATS, key, val)
            fp.SKETCH_TYPES.clear(); fp.SKETCH_TYPES.update(sketches)
            busy = False
        counts['values'] += 1
        frame = sys._getframe(1)
        context = {}
        while frame:
            target = frame.f_locals.get('frame')
            if frame.f_code.co_filename.endswith('/ldr/tracer.py') and hasattr(target, 'f_code'):
                context = {'function': target.f_code.co_qualname,
                           'name': frame.f_locals.get('name'),
                           'role': 'return' if 'return_value' in frame.f_locals else 'argument'}
                break
            frame = frame.f_back
        mismatch = actual != other or (source == 'walk' and delta != other_count)
        if mismatch:
            counts['mismatches'] += 1
            stream.write(json.dumps({'mismatch': True, **context, 'type': type(value).__module__+'.'+type(value).__qualname__,
                'actual': actual, 'other': other, 'source': source,
                'normalized': delta, 'other_normalized': other_count,
                'temp_prefixes': fp._TMP_PREFIXES})+'\n')
        if type(value).__module__ == 'rich.text' and type(value).__name__ == 'Text' and context.get('function') == 'Text.assemble' and context.get('role') == 'return':
            fields=[]
            for i, span in enumerate(value._spans):
                style=span.style
                if type(style).__module__ == 'rich.style':
                    meta=style._meta
                    for field in type(style).__slots__:
                        item=object.__getattribute__(style,field)
                        fields.append({'path':f'$._spans[{i}].style.{field}', 'value':item.hex() if isinstance(item,bytes) else item if isinstance(item,(str,int,float,bool,type(None))) else repr(item)})
            stream.write(json.dumps({'program_value':fields, **context, 'digest':actual, 'source':source})+'\n')
        return actual
    fp.fingerprint_details = capture
    tracer.fingerprint_details = capture
    import atexit
    atexit.register(lambda: stream.write(json.dumps({'summary':counts})+'\n'))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fixture',choices=('rich','attrs'),required=True)
    parser.add_argument('--reader',choices=('python','native'),required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args(); args.output.mkdir(parents=True,exist_ok=True)
    import overhead
    from ldr import processes
    from same_records import source
    root,_,command=overhead.build(Path('/tmp/ldr-c2b'),args.fixture)
    test=root/'tests/test_ldr_c3_records.py'; old=test.read_bytes() if test.exists() else None
    if args.fixture=='attrs':
        test.write_text(source('first',pytest=True,library='attrs'))
        command=command[:4]+['tests/test_ldr_c3_records.py']+command[command.index('--'):]
    marker=command.index('--');command=command[:marker]+['--timeout=0']+command[marker:]
    try:
        with tempfile.TemporaryDirectory(prefix='ldr-live-parity-') as tmp:
            hook=Path(tmp)
            (hook/'sitecustomize.py').write_text('import os,sys\nif os.environ.get("LDR_RUN_CHILD")=="1":\n'+
                (' sys.modules["ldr._native"]=None\n' if args.reader=='python' else '')+
                ' from live_parity import install\n install('+repr(str(args.output/'events.jsonl'))+')\n')
            # Import native for the isolated oracle even when selection is blocked.
            if args.reader=='python':
                text=(hook/'sitecustomize.py').read_text().replace(' from live_parity import install',' sys.modules.pop("ldr._native",None)\n from live_parity import install')
                # Force Python selection after fingerprint's normal import.
                text=text.replace(' install(', ' from ldr import fingerprint\n fingerprint._native_reader=None\n install(')
                (hook/'sitecustomize.py').write_text(text)
            overhead.clean(root)
            env=overhead.environment(REPO,root);env['PYTHONHASHSEED']='0'
            env['PYTHONPATH']=str(hook)+os.pathsep+env['PYTHONPATH']
            with (args.output/'run.log').open('w') as out:
                result=processes.run(command,cwd=root,env=env,stdout=out,stderr=out)
            print(json.dumps({'fixture':args.fixture,'reader':args.reader,'exit':result.returncode,'events':str(args.output/'events.jsonl')}))
    finally:
        if args.fixture=='attrs':
            if old is None:test.unlink(missing_ok=True)
            else:test.write_bytes(old)

if __name__=='__main__':main()
