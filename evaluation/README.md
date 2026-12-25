# LDR agent evaluation

This harness compares the same coding-agent configuration with and without LDR. It measures the complete agent configuration—not the model name alone.

`tasks.json` contains eight recent SWE-bench-Live Python tasks selected for runtime-diagnostic value. Prepare two clean checkouts of the same task, including the benchmark test patch and dependencies. Install the current LDR checkout only in the assisted environment.

```bash
python evaluation/prepare_swebench_live.py HypothesisWorks__hypothesis-4532 \
  --workspace /tmp/hypothesis-ldr \
  --task-json /tmp/hypothesis-4532.json
```

The preparation command never overwrites a path. It checks out the benchmark base commit, applies and locally commits the public test patch, and leaves dependency installation to the repository or benchmark environment.

Run the same headless agent command and budget in each checkout:

```bash
python evaluation/run_agent.py \
  --workspace /tmp/task-baseline \
  --task-json /tmp/task.json \
  --condition baseline \
  --command 'claude -p --output-format stream-json'

python evaluation/run_agent.py \
  --workspace /tmp/task-ldr \
  --task-json /tmp/task.json \
  --condition ldr \
  --command 'claude -p --output-format stream-json'
```

Use clean sessions and randomize condition order. Do not share trajectories, patches, or LDR output across conditions. Run each task at least twice when cost allows.

Primary metric: gold evaluation tests resolved. Secondary metrics: wall time, observed tokens, changed files, patch size, test reruns, LDR call rate, and whether LDR identified the gold-patch function before the first application-source edit.

Internal continuation threshold: at least two additional tasks solved out of eight, or at least 25% less investigation cost without a lower solve rate. This is a development gate, not a publishable statistical claim.

## August result

The August 24, 2026 hard random sample awarded credit only when LDR caught or
materially helped catch the known defect; a traceback stating the fix earned
no credit. Of three sampled cases, Matplotlib 30467 was caught after fixing
LDR; OctoDNS 1298 and A2A Python 443 were missed and outside the diagnostic
wedge. This small development sample establishes no general solve rate.

## Scaled rich fixture, lookup cost and repeated walks

These tools measure what the fingerprint walk and the previous-run lookup cost. They are for LDR's developers.

- `overhead.py --only rich-scaled` runs a fixture that has the object types, sizes, roles and call counts of the rich run at 1/100 (`rich_scaled.py`, `rich_scaled_spec.json`). The spec comes from one recorded rich run and the rows of the walk probe; `python evaluation/rich_scaled.py extract ...` rewrites it. The fixture does not copy the work rich does between calls or who calls whom; see the docstring of `rich_scaled.py`.
- `walk_probe/run_probe.py NAME PREFIX` records one run with a probe on the fingerprint walk (the walked object's identity, digest, node count and time, and what its nodes were made of). `repeated_walks.py PREFIX` counts the walks that read an object an earlier walk had already read, unchanged, and what share of the nodes and time they are.

The hot-path probe excludes `Condition.wait` from lock ownership, including
reentrant release/restore. It records bound/idle/final-drain waits and batch
boundary events, without retaining program values. SQLite bulk inserts have
per-table timers so a representation change can be judged on its own insert
work. Native call-part preparation has its own containing timer. These are
developer measurements; callback guards are never wrapped or rewritten.

The recorder reuses immutable per-code argument names and the first receiver
name, alongside its existing function/address and source metadata caches. Cost
accounting uses the same cached function identity. Frame argument values, module
globals, test partitions and redaction decisions are still read for each call.

Timing still accounts for every observed call, but its output dictionary is
built only after the call keeps detail (including a late failure or changed
call). Deferred snapshots retain the original return timestamp.
The hotpath probe times `CallTiming.snapshot` separately on both comparison
commits, so moving it out of `_finish_timing` cannot manufacture a phase saving.

`stack.push` times the stack-update helper without wrapping any monitoring
callback. Before that helper existed, its inline push cannot be isolated by
this probe; report that absence rather than treating it as zero.

The hot-path probe partitions CallStream.start lock wait/hold into
`start.lock.wait` and `start.lock.hold`. Parent lookup inside the lock belongs
to that hold bucket, not to the exclusive CallStream.start row. Include the
start hold and recorder-side proof/argument/timing work in parent comparisons.
This partitions existing timers; it does not add a timer per lock.

Cost and size publication lock bodies are partitioned as `cost.lock.*` and
`sizes.lock.*`; flush collection locks use `rows.lock.*`. The probe times
`_charge`, `add_cost`, `_collect_rows` and row setup/registration. Report
recording-thread publication and all exposed waits alongside flusher merging;
never count the same wait and background work twice in program wall.

Lock attribution reads the existing named timer stack and a cached label map;
it neither materializes Python frames nor allocates a label dictionary per
acquisition. Pair comparisons use the same probe revision on both commits.
