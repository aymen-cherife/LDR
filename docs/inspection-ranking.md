# Inspection ranking in LDR 0.5.2

LDR's broad trace should answer a narrow agent question: **which observed
invocation is worth one function-level deep recording?** It must not pretend that one failing
execution proves where the defect is.

## Signals used

Each completed frame receives a deterministic score from evidence in the
current execution. When production frames exist, test-source candidates are
removed from the final shortlist:

1. whether the frame is structurally on the failed execution branch;
2. how recently it completed relative to the observed failure;
3. whether an unhandled exception was recorded in the frame;
4. whether a mutable argument kept its identity but changed representation
   during the call;
5. a penalty for highly repetitive functions;
6. a penalty for common diagnostic noise such as display/serialization helpers
   and tracing/logging setup.

Words shared between a function's name (or its captured values) and the error
text are **not** a signal. On a real probe that overlap ranked the actual
culprit last, so the signals were removed. The replacement ranking method waits
for Bench 0.

Calls of the same function are collapsed to their strongest invocation. LDR
returns at most three suggestions and omits candidates more than 30 points
behind the strongest one instead of filling the list with weak guesses. Every
JSON suggestion contains the component evidence, score, portable frame id, and
short id included with the saved evidence address.

The weights are product heuristics, not learned probabilities. They are kept
small, explicit, deterministic, and covered by behavioral tests so benchmark
cases cannot silently become special rules.

The mutable-input signal is intentionally narrow. LDR records it only for
common built-in mutable containers whose object identity is unchanged from
entry to exit. This avoids calling a local parameter rebind a caller-visible
mutation. The evidence remains a bounded representation change, not a formal
alias analysis or proof of defect.

## Research basis and limits

- [Dynamic program slicing](https://doi.org/10.1145/93548.93576) motivates
  prioritizing statements and calls that actually executed for this input over
  every location that could theoretically matter. LDR 0.5.2 records call-tree
  and selected local-state evidence; it does **not** compute a formal dynamic
  dependence graph or claim to return a dynamic slice.
- [Cause transitions](https://doi.org/10.1145/1062455.1062522) motivates the
  function-level deep recording's ordered local-state transitions. The paper compares failing
  and passing states; LDR's single-run ranking is deliberately weaker and does
  not call its transitions causal.
- [Fault localization using textual similarities](https://arxiv.org/abs/1211.2858)
  motivated an earlier identifier-overlap signal. It is removed (see
  above); the reference is kept as history.
- [The Whyline](https://doi.org/10.1145/1368088.1368130) motivates grounding
  explanations in observed behavior instead of asking the agent to invent a
  source-level cause before inspecting runtime evidence.
- [Holmes](https://www.microsoft.com/en-us/research/publication/holmes-effective-statistical-debugging-via-efficient-path-profiling/)
  demonstrates the value of path correlations across several runs. LDR does
  not expose Ochiai-like or statistical suspiciousness because one failing run
  has no passing population from which such a score could honestly be derived.

## What the agent may conclude

The agent may say that a frame is a strong next inspection because LDR observed
it on the failed branch, near the failure, or mutating an input in place.
It may not say that LDR proved that frame contains the bug. A retained deep state
transition is direct evidence of a value change at a statement; the causal
interpretation still requires program semantics, source reading, and a normal
regression test.

## Next evidence upgrade

The next principled ranking upgrade is paired passing/failing evidence. Once
LDR can align multiple comparable runs, it can add path/value contrasts and
statistical signals without disguising a single execution heuristic as fault
localization science.


## Stored state text and shared objects

Mutable-argument before/after evidence uses the complete structural text renderer. Deep snapshots use the typed local-value storage format. Within one rendered value,
a container or object with children is expanded at its first occurrence. A later
occurrence is written as `<same object as PATH>`; it refers to the full expansion,
not to a shortened preview. Leaves and empty containers retain their old text.
An ancestor cycle still renders as `<cycle>`, exactly as before.

Paths start at `$`. Sequence and set positions append `[index]`; dictionary
keys append `.keys[index]` and values append `.values[index]`, using insertion
order. Named object fields append `.field`; positional fields append `[index]`.
Each rendering starts a new reference scope. Objects are retained until that
rendering finishes so an address cannot be reused for an unrelated object.
Named-secret and value redaction remain unchanged; redacted values are never
expanded to produce a reference.

Stored state remains text, not executable Python. Inspection, tree rendering,
behavioral diffs, and JSON reports preserve the back-reference text verbatim;
they do not expand references or evaluate their paths. Existing state without
repeated child-bearing objects retains its previous bytes. No signature encoding,
transport, database schema, or storage representation changes.


Set state first makes an explicit-stack graph pre-pass, holding strong references,
counting incoming edges by identity and propagating shared-object reachability
backwards. Sets whose elements reach no shared object retain sorted element text.
Otherwise elements use (status, v2 digest) order from fingerprint_details with
its standard comparison ceiling and active reader. Complete digests sort before
partial (`+`) digests, then by digest bytes.
Each element is rendered once. Nested sets use the same rule. Equal keys that
reach shared state keep iteration order and carry
`<id-order group FIRST..LAST>` and `</id-order group>` around exactly the
group, using zero-based element positions; paths entering such a group
carry that mark too. Equal-key trees need no label. Cycles remain `<cycle>`.
Redaction and the signature encoding are unchanged.


State namespace leaves: classes (including custom metaclasses) use module and
qualname; functions and methods use their callable module and qualname; modules
use their name. Their dictionaries, globals, closures and namespaces are not
expanded. Instances defined by `ldr` or `ldr.*` render as
`<ldr internal QUALNAME>` and are never expanded. These rules apply both to
the graph pre-pass and rendering. Other data, redaction and reference rules
remain unchanged.

The native load self-check also verifies its child audit filter; an older extension missing that API falls back to the Python reader with the existing load/self-check reason.

When the native reader is selected, the child audit observer filters unrelated events in native code before entering Python. Launch events and the registration probe retain their original hook order, arguments, and Python caller; the Python reader uses the same observer directly.

Child-process coverage is disclosed in status.child_processes. `fork_calls` counts parent os.register_at_fork callbacks, including failed forks; a failed fork raises in your program. `launch_attempts_seen` counts observed launch attempts, including failures; nested platform launch events within subprocess.Popen count once. An earlier audit hook can block a launch before LDR sees it. Fork children disable inherited monitoring and transport before user code resumes. Audit registration or counting failure makes the attempt count unavailable with its reason. Multiprocessing spawn children on Linux and macOS on Python 3.12/3.13 raise no audit event and may be missing.

One invocation-owned structure holds its size rows, receiver proofs, immutable inputs, timing, live-frame proof, mutable evidence, weak suspension ownership and entry root. The frame-ID dictionary is its only metadata owner; pending-cleanup and generator ID sets are indices only. Cleanup clears the structure after transferring retained evidence, without clearing transferred size-row lists.

Suspended invocations release strong receiver/frame references. Receiver sharing after a resume requires a surviving weak reference proving the original receiver; when that proof is unavailable the value is read in full. One invocation cleanup path releases size rows, receiver and immutable-input bookkeeping, timings, mutable evidence, suspended receiver metadata and roots after close, unwind, callback failure, or recorder stop. Suspended-at-stop timings are finalized before cleanup.

CPython 3.13+ can close a suspended generator without a Python return/unwind event. A C-return observer and weak generator ownership release its invocation owner. Such records remain explicitly unfinished when no return event was observed; their retained entry evidence stays separate from live frame IDs. Cleanup never invents a return value.

Atomic JSON publication encodes each payload once and counts the actual ASCII bytes written. Machine facts replace the top-level status bytes in the owning canonical JSON file, preserving every other byte. Both writes use a temporary file, fsync and atomic replacement under the publication lock. The owning run ID is checked before a machine merge.

Final JSON size is checked again after every result producer, including machine-fact merge. Publication mirrors below 30,000 characters carry summary.full_result (relative path and character count) plus counts for relocated parts. The owning runs/<id>/result.json retains inline fields and explicit section references. Result readers verify the run ID and reconstruct complete canonical content from one read-only SQLite snapshot; no old reference format is supported.

Completed `ldr status` output includes the retained stdout and stderr logs in full.
LDR result and disclosure lines cannot displace the program's own output from a fixed tail.

Weak generator callbacks schedule cleanup after finalization: observed throw/unwind
events keep their invocation state until recording completes. A C-return observer or
GC-stop drains invocations that produced no terminal event; cleanup errors use the
existing callback-failure disclosure. Frame-ID ownership is rechecked under the locks.

Status resolves supervisor state directories, including lookup by stored run ID;
result-only owning directories do not replace the latest supervisor state.

Deferred cleanup belongs to the thread and caller opcode that triggered destruction.
A nested user weakref callback or another thread cannot retire it. Cleanup waits for
that caller to advance, its C operation to return, or its own GC epoch to finish;
a nested collection cannot retire a generator whose weak callback preceded it.

Weak callbacks enqueue only weak ownership tokens in thread-local storage. GC
cleanup cannot mutate recorder dictionaries while a signature walk is reading them.
Completed GC epochs are drained at the next safe boundary, with ownership rechecked;
this changes cleanup scheduling, not the signature encoder or its bytes.

The owning result file is written from the complete payload before any preview
trimming. A trimmed mirror points to that file even when SQLite section copies
are unavailable. Machine facts update the full file and bound the existing preview
again; reported full-file character counts include that final merge.

Streaming and timing parents require the recorder's live frame-identity proof.
An unfinished entry keyed by a reused frame ID is not a parent; physical-caller
lookup continues until a currently owned frame is found. The proof map is shared
with the invocation owner, not a second strong-reference cache.

Ready GC cleanup is also deferred while the current thread owns the stats lock,
so cleanup cannot invert the recording path's stream-to-stats lock order.

Comparison signatures use format v3: custom tzinfo fields are read without
calling timezone methods, and LDR instances/modules are named leaves. This
changes comparison bytes, not the existing rendered detail-state format.
Old-format recordings are disclosed as not compared. See signature-v2.md,
section “Format v3 (C2)”, for the complete encoding changes.

## Previous-run capture coverage

The immediately previous matching run remains n-1 after capture loss.
Callback disclosures include their captured address when available. A lost
callback can shift later invocation addresses: the affected test root is
therefore marked not compared, rather than turning a later invocation into
a false new/changed/missing verdict. If the address or test root was never
captured, the entire previous recording's scope is explicitly uncertain.
`status.reference.not_compared_reasons` gives each reason and its call count;
the stored call's reference field carries its coverage reason. Recorded
calls outside a known affected test root are still compared. Successful
native fallback is not loss. No evidence row is removed by this policy.

## Dead recording coverage

A dead supervisor's committed staging rows are promoted to their normal
reader tables before its stored status is marked `died`, with its last
recorded address. `check_machine` does not delete the evidence. An ownerless
unfinished recording is treated the same way once no live or starting run
can own it. The immediately preceding matching died/incomplete recording
remains n-1: retained addresses are comparable, absent addresses carry a
not-compared reason and count. Ordinary keep_runs retention still applies;
rerun selection rules are unchanged.

Write-error diagnostics do not depend on writing another file on the same
disk. The waiting command opens an authenticated loopback channel before
supervisor launch; its token travels only in the existing private launch
pipe. Log/state errors reach the waiting command on that channel. Unwritten
log bytes are forwarded after their persisted prefix; final run state can
travel in memory when its file cannot be saved. Stopping the waiter does
not stop the recording. No new command, setting, result field or deadline
is introduced by this channel.

The end-to-end provenance test overlaps two recordings, injects callback
loss and an interrupted publication/death in one, then records the next
run. Run-owned result IDs, the latest pointer, per-run CPU identity, n-1,
and loss/death not-compared counts are asserted together. Died-result
publication retains callback failures from committed worker summaries;
a coverage read error is disclosed in `status.coverage_error` and makes
the affected reference unavailable for verdicts. Multiple simultaneous
coverage reasons are retained on the affected call rather than erasing
one behind another.

`status.fingerprint.tmp_normalized_note` labels tmp_normalized as a
run-dependent work counter: it counts normalization occurrences in signature
work, not distinct paths or evidence changes, and varies between runs of the
same program. The numeric counter and the normalization policy are unchanged.

The v3 signature reader distinguishes physical dictionaries from extension
virtual `__dict__` getters. It does not invoke the latter, retains other
readable fields and marks the comparison partial. This safety rule is for
the signature walk; the legacy detail/preview reader's descriptor policy
has not been changed in this batch.

Signature layout metadata never compares arbitrary class-dictionary keys.
Non-exact-string namespace keys make that layout partial; known readable
physical fields remain present. Metadata strings use their builtin payload,
and native implementation classes carry their actual `ldr._native` module
identity so they are covered by the LDR named-leaf rule.

At completed-run or supervisor-exit handoff, the waiter drains the diagnostic
channel to EOF. A momentarily empty socket poll is not proof that the final
status has arrived, particularly on Windows. The supervisor explicitly
closes that channel after sending its last status. This adds no deadline or
fixed delay and preserves the program exit code when its state file failed.

A dead run's last address is taken from committed staging receipt order
before promotion. Entry ordinals do not establish completion order: an
outer call can enter first and complete last. If staging is already gone,
only an explicitly recorded last address is reused; otherwise it is unknown,
rather than guessed from the highest ordinal. Committed rows remain intact.

During a signature walk, safe class namespaces and validated layouts are shared
by objects of the same type. Nested walks own separate inspection state. The
Python inspection cache is discarded when that walk ends, including errors.
The next walk validates class edits again. Another thread can mutate a class or
value during a walk, so the result observes a live structure rather than an
atomic snapshot of the program. Inspection does not execute program hooks.
Native type layouts retain their existing type-watcher invalidation.

Native fallback type identity strings use the reader's existing type watcher.
Each entry owns a weak class reference, which is checked before reuse. Class
edits invalidate the cache through that watcher, and class collection removes
its entry. No instance values are cached. A cross-walk identity is inspected
fresh even when the caller holds an older per-walk snapshot. Purely native
values allocate no Python inspection cache. Fallback structural reads activate
one lazily and discard it when the native call returns, including errors.

Native captured-value accounting remains private until its owning invocation
returns or unwinds. The Python-only reader keeps its locked additive counters
and invocation-owned result metadata without entering the native rollback ledger.
Work already performed by Python remains counted on interruption or allocation failure.
A nested native attempt owns separate counter deltas and cache undo records;
failed native work is discarded before the Python retry. Successful nested
accounting merges into its owner, which commits shared counters under one lock.
Size rows still use the returned value's own metadata. Raw native diagnostic
calls outside captured-value accounting retain their neutral shared counters.

Failure disclosures read exception and value class labels through the same
C-level type descriptors as structural inspection, without dispatching a
program metaclass's attribute lookup. Exception message rendering and
redaction retain their existing behavior.

Native frame argument collection uses CPython PyFrame_GetVar on supported builds,
without materializing f_locals for fingerprint-only collection. It owns an
argument-only reference snapshot before any walk, unwraps closure cells through
the interpreter API, and omits unbound names as the Python path does. Detail and
state capture retain their existing operations and order. Unsupported readers
and test frame stand-ins keep the Python collection path. The load self-check
requires the native frame API before selecting it.

Machine-result merging releases the binary input before decoding any large JSON
member tree. It reconstructs the original ASCII byte buffer only after those
trees have been released. Content, canonical serialization, ownership checks,
atomic replacement and fsync are unchanged.

On supported native builds, LDR's internal graph/ownership keys use the same
raw pointer identity as its native walk. This avoids incidental builtins.id
audit events from those internal lookups. The built-in function is never
replaced: the program's own id calls and all launch audit events retain their
normal auditing. The Python-only path keeps builtins.id.

Within a native walk, repeated instances reuse their validated positive type
layout. The existing type-watcher epoch invalidates that local snapshot, and
each hit checks its weak type identity; no class is kept alive by the snapshot.
The snapshot ends with the walk. Mutable slot declarations are inspected again
on the next walk, as with the Python reader’s per-walk inspection.

## Full result sections

The bounded preview and its selection of entries are unchanged. Large sections
selected by `summarize` have one full copy in SQLite `run_sections`, keyed by run
ID and section name. The supervisor acknowledges each committed section write. Only after every section write succeeds does the owning
`runs/<id>/result.json` replace those sections with `{"sqlite_section":"NAME"}`
and a `section_references` object. It names the run, the database relative to
the owning file, each section's serialized character count, and the reader
`ldr.store.read_result`. If any write fails, the owning file contains the
complete JSON instead, and the preview states that fallback. There is no
migration or reader for previous reference formats.

`ldr.store.read_result(path)` accepts the bounded preview or owning file and
returns the complete content. Canonical serialization uses
`json.dumps(result, sort_keys=True, separators=(",", ":"))`, ASCII encoded; its
bytes equal the previous complete writer's output for that run. Machine facts
replace only the owning status. Incomplete-run publication preserves section
references and never writes stub dictionaries back as section contents.

Each read uses one read-only SQLite transaction and closes it after resolving
all sections. A missing database, run, or section raises an explicit error
naming the run ID; a preview is never returned as complete evidence. Retention
deletes sections with their run. `summary.full_result.characters` measures
the physical owning JSON file; referenced section counts are separate.
