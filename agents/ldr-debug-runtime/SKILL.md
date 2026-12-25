---
name: ldr-debug-runtime
description: Diagnose reproducible Python test failures and behavioral regressions with LDR runtime evidence. Use when a coding agent can run the failing code but the traceback, assertion, or static reading does not reveal the responsible runtime value or function. Do not use for syntax, import, dependency-installation, or build failures that prevent Python execution.
---

# LDR runtime debugging

Reproduce the failure normally before using LDR. Keep the target to one failing test or minimal script.

Record the failing target:

```bash
ldr run tests/test_feature.py::test_case
```

Read `.ldr/latest/result.json`. It is a short summary: if it has a `summary` block, some lists
are cut to their first entries and `summary.cut` gives each part's shown and total
counts (the whole parts are in `.ldr/traces.sqlite3`, table `run_sections`). Prioritize `failures`, `recent_calls`, and
`suggestions`; treat a test assertion as the symptom unless application state
proves otherwise. A suggestion is an inspection target, not a claimed defect.
Check its `evidence` fields and form a runtime hypothesis before editing source.
If `mutated_inputs` is present, compare its bounded before/after evidence in
the failed path before spending a rerun on an adjacent read-only helper.

If automatic scope detection warns that no production package was captured,
fix the scope before interpreting the rankings. Do not accept test-only
evidence as production localization.

Use `--deep=FUNCTION` when a concrete hypothesis needs the recorded local state
of a function. Stored call details, deep steps and boundaries remain accessible
through LDR's storage readers.

For a behavioral regression, run the same command before and after the patch. Every run is compared with the previous run of the same target, and the output names what changed:

```bash
ldr run tests/test_feature.py::test_case --only src tests
# edit
ldr run tests/test_feature.py::test_case --only src tests
```

Preserve LDR's exit code: a failing target still exits nonzero even when evidence was written successfully. Do not repeatedly trace the whole suite, enable `--full` by default, or enable deep capture without a concrete hypothesis. Verify the final patch with the project's normal tests, not LDR alone.
