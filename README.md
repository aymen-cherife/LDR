# LDR

[![Core tests](https://github.com/aymen-cherife/LDR/actions/workflows/ci.yml/badge.svg)](https://github.com/aymen-cherife/LDR/actions/workflows/ci.yml)

**Runtime evidence for Python coding agents.**

LDR records function-boundary execution without changing the target source, then produces a bounded failure trace, a focused local-state history, or a behavioral diff between runs. It is built on Python's `sys.monitoring` API.

Instead of asking an agent to guess where execution diverged, LDR gives it structured evidence: calls, returns, exceptions, failure paths, source locations, and ranked changes.

## Install

LDR requires Python 3.12+.

```bash
pip install -e .
```

## Agent workflow

Start with one failing test:

```bash
ldr pytest tests/test_orders.py::test_refund
```

Pytest collection is excluded from the trace, so imports do not enter the runtime trace. LDR detects common `src/` and flat-package layouts, ranks up to three observed frames for follow-up, and prints a short command for each. Inspect the strongest candidate with:

```bash
ldr inspect --frame-id 37
```

That command restores the test target, runner, source scope, project root, and
portable frame selector from the previous result, reruns the test, and captures
ordered local-state transitions only for that invocation.

LDR preserves the test runner's exit status and writes:

- `.ldr/last.json` — a short summary for agents and tooling, always under 30,000
  characters. When a part of the result is too long (many frames, findings or
  suggestions) it keeps the first entries and a `summary` block says which parts
  were cut and how many entries each had. `summary.full_result` points to the
  owning `.ldr/runs/<status.run_id>/last.json`. Large sections are stored once
  in SQLite; that file names their run, section, size, and LDR reader.
- `.ldr/last.txt` — a compact human-readable trace
- `.ldr/traces.sqlite3` — recorded call history keyed by `status.run_id` in the JSON result

LDR follows pytest's configured worker count. With local `pytest-xdist` workers,
each worker records the tests it executes and saves its trace when it finishes.
The result names workers whose traces are missing.

You can tune SQLite writes in the project's `pyproject.toml`.

```toml
[tool.ldr.storage]
batch_size = 1000
busy_timeout = 30 # seconds
```

`batch_size` is the number of captured calls per transaction. `busy_timeout`
is how long a writer can wait for a lock. The database uses WAL on SQLite
releases with the WAL-reset fix (3.51.3+, 3.50.7+ on the 3.50 branch,
and 3.44.6+ on the 3.44 branch), with synchronous=NORMAL. Other SQLite
versions use TRUNCATE journaling with the default synchronization. Each run
keeps one serialized writer connection until the sink finishes, then closes it.

Value-size evidence is keyed by (worker, ordinal) and resolves the call address
through its call record. Old address-based rows remain verbatim in a legacy
table; developer exports read both representations. Previous-run comparison
still reads call signatures, so an older size schema does not reset comparison.

The recording thread hands completed batches to its sending thread. Pending
and in-flight calls share one `batch_size` allowance; recording waits for an
acknowledgement only when that allowance is full, before the call that fills
it returns to the program. Finishing a run drains all
batches. One-way metadata messages can be sent while a batch reply is pending;
request replies remain ordered. A write failure retains the same
incomplete-recording disclosure.

LDR streams completed in-scope calls into SQLite. It keeps fingerprints for
each call and stores detail according to the keep rules. An actual write
failure marks the recording incomplete and reports the committed call count,
last recorded address, available disk space, and the next command.

Exceptions and native panics inside recording callbacks leave the program's
values and outcome unchanged. Recording resumes where possible; remaining
capture for the affected call is lost and disclosed. The result's
`status.callback_failures` lists every distinct exception, message, function,
event and loss with its count, plus the total. A nonzero total adds one line
to the short output pointing to that list. Program control-flow exceptions
(`KeyboardInterrupt` and `SystemExit`) still propagate.

On CPython 3.12/3.13 GIL builds, the optional native module also prepares call
parts, comparison/redaction metadata and the outer call signature. Argument
collection, value policies, detail/state capture and storage stay in Python.
A separate load-time self-check enables this path; other builds or a failed
check use Python capture. `capture_reader` and `capture_versions` in the run
result and `check_machine` disclose the selected capture implementation.
A native capture exception or panic discards its uncommitted local result and
uses Python for that call. `status.native_capture_failures` keeps the total
and every distinct exception, message and function with its count. A nonzero
total adds one short output line pointing to the full list.

CI builds the optional module from scratch in portable release mode for
CPython 3.12 and 3.13 on Linux and Windows. Both run native parity and the
full suite; Windows native jobs reject every skip. The Python-reader matrix
continues to cover 3.12, 3.13 and 3.14 on Linux, Windows and macOS. Windows
Rich fixture walls are directional measurements on shared CI runners, not
performance gates. This prototype does not publish native wheels.
Temporary-path hints follow Python's platform policy, including case-insensitive
Windows prefixes; Python decides redaction and normalization for those strings.

Set `capture_lines = true` in the same table to store an `executed_lines` list
in first-visit order for retained calls. A line appears once per call.
See the [line capture audit](evaluation/README.md#line-budget-audit) for
the workload and byte measurements.

LDR stores supported built-in scalars and containers at function entry and
exit and on return when the call keeps detail. Redacted and unsupported
values carry an explicit status. Run `ldr inspect --frame-id N` and open
`captured_values` in `.ldr/last.json` to read the values.

Use `--deep=FUNCTION` to see how locals evolve inside a function.

```sh
ldr run app.py --deep=calculate_total
ldr show
ldr show "app.py:calculate_total#1"
```

Repeat `--deep=NAME` to select more functions; a bare `--deep` means every function. The value always takes `=`, so `--deep app.py` is a target, not a function. `--full=path::test` keeps full detail for every call of one pytest test (bare `--full` means everything); `--no-prune` is the old "disable pruning of the printed report". Each run stores its mode, and comparing across modes compares fingerprints only. Use a qualified name such as
`Cart.total` or a project-relative selector such as `app.py:calculate_total`
to narrow a match. Each snapshot records locals at the next line, return,
yield, or exception unwind. Loop visits and generator continuations appear
in order. Supported values use the same typed JSON format as full value
retention. Redacted, unsupported, and partially captured values have explicit
statuses. The run and each listed frame report observed and retained counts.

A call's address is its path of `file:qualname#n` segments from the root, where
`n` counts calls of that function under the same parent, for example
`app.py:outer#2/app.py:inner#1`. Under pytest the root is the test node id.
The definition line is not part of an address, so an address survives an edit
that moves the function. Use `file:qualname#*` to select every call of a function.

`ldr show` reads SQLite without running the target. It defaults to the latest
run. Copy a frame address from its listing and use `--run-id` to pin a run,
`--offset` and `--limit` to page, and `--json` for structured output.

Use `--boundary` once per module or package to save direct calls from
project code into selected Python libraries.

```sh
ldr run app.py --boundary urllib.parse --boundary json
ldr show --boundaries
ldr show --boundaries --run-id RUN_ID --json
```

Each saved call includes the project call site, redacted bound arguments,
and the return value or exception type. A module-level site uses the file
and line as its address. Library internals and native calls such as
`sqlite3.Connection.execute` are outside this capture mode. The run reports
how many calls were observed, saved, and still unfinished.

Each run also saves its environment: the Python and platform versions, the
installed package versions, and the names of environment variables. Variable
values are never recorded. When you compare against a baseline, the output
states that the environment is the same or lists what changed, so a
dependency bump is not mistaken for a code change. An environment change
alone does not make `--fail-on-change` exit with code 3.

```sh
ldr show --environment
ldr show --environment --run-id RUN_ID --json
```

Frame inspection and the JSON frame index show elapsed, own, traced child,
and suspended wall time. Own time includes blocking or library work that
LDR did not trace. The measurements include tracing overhead. A frame still
suspended at recorder stop is marked incomplete. Timing stays outside
behaviour fingerprints.

The suggestions are evidence-ranked inspection targets, not claimed bug
locations. Their scores use only facts from the captured execution. The JSON
contains the component signals and exact LDR execution, post-processing, and
total wall times.

For a stateful function called many times, use the function's
`inspect_selector` from `.ldr/last.json` to inspect every invocation in one
rerun. This explicit form remains available for advanced use:

```bash
ldr inspect tests/test_orders.py::test_refund \
  --frame 'src/orders.py:calculate_refund#*' \
  --only src tests
```

## Compare behavior before and after a change

```bash
ldr pytest tests/test_orders.py::test_refund --only src tests

# Edit the code, then run the same command again
ldr pytest tests/test_orders.py::test_refund --only src tests
```

Every run is recorded, and each run is compared with the previous run of the same target. The output names the functions whose calls changed. A pytest run is compared with the latest earlier pytest run that shares test node ids; tests present in only one of the two runs are listed as not compared. Any other run is compared with the latest earlier run of exactly the same command (target, arguments and `--only`). When two runs of identical files differ, the difference carries the note "also varied across 2 runs with no edit". The last 2 runs of each target are kept (`keep_runs` in `[tool.ldr.storage]`).

## Useful controls

```text
--runner pytest|run|module   Select the runner explicitly
--timeout 300               Stop a hung in-process run
--max-lines 200             Bound the prose output
--frame-id N                Restore and inspect a ranked frame from the latest result
--frame FRAME_ID            Inspect one invocation or a function selector ending #*
--fail-on-change            Exit with code 3 when behavior changes
```

Printed output is compact, and result files are written atomically. On POSIX systems they are created with owner-only permissions (0600); on Windows LDR does not change file permissions.

## Secrets

LDR records the values your program computes and prints them where a model reads them. It treats all of its output as sent to a model provider, and redacts before anything is hashed, written to `.ldr/` or printed:

- values equal to (or containing) a secret-looking environment variable (`*_KEY`, `*_SECRET`, `*_TOKEN`, `PASSWORD`), labeled `<secret from env NAME>`;
- known shapes: AWS, GitHub, Stripe, Slack, OpenAI/Anthropic and Google keys, JWTs, PEM private keys, `user:password@` in URLs, secret URL query parameters, Bearer headers, labeled `<secret: github-token, 40 chars>`;
- variables, keys and attributes with compound secret names (`api_key`, `auth_token`, `password`, ...), labeled `<secret: by name, 24 chars>`. A bare `token` or `auth` is not treated as secret.

A redacted value keeps no value and no hash, so it is never compared. Each run reports how many values were redacted.

**Redaction is best effort.** It finds what it can recognize and will miss secrets with no known shape or name. Run LDR with development credentials, not production ones.

## Evidence and integrations

- [Agent skill](agents/ldr-debug-runtime/SKILL.md)
- [Paired evaluation harness](evaluation/README.md)
- [Latest SWE-bench-Live smoke test](evaluation/results/hypothesis-4532.md)
- [Haystack mutation-ranking before/after](evaluation/results/haystack-8940-mutation-ranking-052.md)
- [Hard random benchmark sample](evaluation/results/hard-random-sample-20260824.md)
- [Competitive analysis](docs/competitive-analysis.md)
- [Inspection ranking design](docs/inspection-ranking.md)

LDR 0.6.0 is still a prototype. The current goal is to measure whether structured runtime evidence helps coding agents resolve real failures with fewer investigation turns—not to maximize debugger features.

On Linux, an exited supervisor awaiting reaping counts as gone; a waiter does
not keep waiting merely because that zombie still has a process ID.

Dead-run cleanup and retention remove evidence from every managed table present
in the store, including legacy address-based size rows after a P2 migration.
Fresh stores need no empty legacy table.

The selected journal policy is installed on each writer connection before its
first write, including startup, maintenance and reopened writers. TRUNCATE is
connection-local; a new connection must select it again.
A still-empty store applies incremental auto-vacuum before its schema is
created; existing stores keep their retention-time conversion.

Tasks keep their inherited causal trace address after their creator returns,
including in streaming recording. Active call-address entries are still removed
at close; copied contexts retain the address text they need.

The task-local trace stack uses immutable linked pairs. Entry and the usual
matching return update one pair, independent of nesting depth; copied asyncio
contexts keep separate stacks and the same causal addresses.

Streaming entry can share one proof that its task-local head is the immediate
physical caller. Receiver, active timing and stream parent are still read at
their original capture points. Other contexts and unrecorded bridge frames
retain the physical caller walk; generator resume timing retains that walk.

Fingerprint work and completed size rows are published to per-thread lists,
without acquiring the stream lock. The existing consumer lock serializes drains
and merges every increment. A drain takes exactly the copied prefix; later
appends stay for the next drain. Size metadata is snapshotted on publication
and merged in call-completion order, together with its call's fingerprints.
The one-batch call allowance is unchanged.

Call comparison carries the entry test root through task-local ancestry and
generator suspension. Completed calls transport that private metadata to the
supervisor; stored records keep their existing representation. Legacy rows and
script addresses retain address-based root lookup.

Completed results are saved first under `.ldr/runs/<status.run_id>/last.json` and `last.txt`. The `.ldr/latest/last.json` pointer identifies the published run. The existing top-level result files mirror that run. Publication is serialized and ordered by the stored run start time. Machine facts attach to their owning run ID. Publication errors report the run ID, path and OS error through the waiting command, while preserving the program exit code.

The run CPU fact uses a monotonic window. Program CPU is retained when the process is reaped, using POSIX wait4 accounting or Windows GetProcessTimes before the handle closes. POSIX accounting includes descendant CPU incorporated by the operating system into child resource usage. Other host processes use identity-checked endpoint snapshots; exited or unreadable snapshots are explicitly unavailable. Host load is labelled separately. The background check takes no fixed CPU sampling sleep. Any wait for remaining machine facts is reported as check_finish_wait_s.

Fork children disable inherited recording before using locks or transport and never publish to the parent result. The result reports “N fork calls, M launch attempts seen: not recorded”. `fork_calls` includes failed forks; a failed fork raises in your program. `launch_attempts_seen` counts observed launch attempts, including failures, with nested subprocess launch events deduplicated on the launching thread; an earlier audit hook can block a launch before LDR sees it. These fields describe hook observations, not a census of successful children. Multiprocessing spawn children on Linux and macOS on Python 3.12/3.13 raise no audit event and may be missing.

Generator and coroutine bookkeeping is released after close, unwind, garbage collection and recorder stop. Suspended receivers are weakly held so recording cannot keep a receiver-generator cycle alive. Unfinished record counts also include generators closed by CPython without a Python return/unwind monitoring event; these records have no invented return value.

The final serialized last.json remains below 30,000 characters after machine facts merge. Its preview is unchanged; summary.full_result names the owning file and its physical character count. Large sections live once in SQLite run_sections; section_references in the owning file names the run, sections, serialized sizes, database, and reader. References are published only after all section writes succeed. If storage fails, the complete JSON is written instead and the preview states that fallback. Retention deletes sections with their run. Missing databases, pruned runs and missing sections produce an error naming the run ID, never an empty substitute. There is no migration or support for old reference formats.

LDR's inspection and result readers resolve full content. To read the full result as canonical JSON through LDR without a new command or flag:

```bash
python -c 'import json,sys; from ldr.store import read_result; sys.stdout.write(json.dumps(read_result(".ldr/last.json"),sort_keys=True,separators=(",",":")))'
```

Signature format v3 never calls custom timezone methods while comparing
values: nonstandard tzinfo is read as object state. LDR's own instances and
modules are named leaves, so an internal LDR change does not become user
state. Previous signature formats are explicitly not compared; see
[the signature specification](docs/signature-v2.md#format-v3-c2).

A partial previous recording remains the reference. Completed evidence is
compared; capture-loss gaps are reported as **not compared**, with their
count and reason. When the lost callback makes subsequent call addresses
uncertain, the affected test scope (or the whole script when no test scope
is known) cannot support a verdict. A successful native-to-Python fallback
that recovers the evidence is complete capture.

`check_machine` preserves committed evidence from dead recordings and marks
where they stopped. Those recordings remain eligible as the previous run:
the committed prefix is compared, and unavailable calls are labelled
**not compared (previous run died at ADDRESS)**. Normal `keep_runs` retention
removes them later, like other recordings.

Supervisor log/state write failures also go directly to the waiting command
over an authenticated memory-only channel. If a program-output log cannot
be written, its unwritten bytes are forwarded to that command after the
persisted prefix, with the failed path and OS error disclosed. A failed
final state-file write does not replace the program's exit code.

If a child dies before its final status request, callback-loss metadata
already committed in worker summaries remains in its died result. An
unreadable coverage summary is disclosed as unavailable coverage, never
silently treated as complete. Overlapping runs and interrupted result
publication do not change which stored run is n-1.

`status.fingerprint.tmp_normalized` is a run-dependent work counter of
normalization occurrences during signature work, not distinct paths or
changed evidence. It varies between runs of the same program; the result
labels it explicitly without hiding the measured value.

Signature reads also bypass C extension virtual `__dict__` getters: a C
getset descriptor can execute Python. Physical dictionary state is read
directly; an unreadable virtual region is disclosed by partial comparison,
with readable fields retained.

Class-namespace comparison hooks and string-subclass metadata methods are
also bypassed during signature walks. An untrusted class-layout region is
marked partial while its readable instance state remains captured.
