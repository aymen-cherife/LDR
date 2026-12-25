# Changelog

## 0.6.0 (unreleased)

- Every run is recorded and compared with the previous run of the same target, through SQLite. A pytest run is matched by test node id; other runs by exact command. The last 2 runs of each target are kept.
- Added a size counter: every value the fingerprint walk reads leaves its type, role, call address and node count in the `value_sizes` table.
- `run` detects scripts, modules and pytest targets; ambiguous targets are reported explicitly.
- `status` shows runs in progress followed by the latest saved result, without an argument.
- Run-owned results are published before `.ldr/latest/result.json` and `result.txt`.
- Storage uses schema 7. Older database layouts are rejected without conversion or deletion: preserve the existing evidence and re-record in a fresh `.ldr` directory.
