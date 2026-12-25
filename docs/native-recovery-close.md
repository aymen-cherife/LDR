# Native recovery closing measurements

Runtime measured: 2f5c87f. Linux, CPython 3.12.14 GIL, SQLite 3.53.1, Rich 15.0.0, pytest 8.4.2, Pygments 2.21.0, PYTHONHASHSEED=0, the old launcher alarm disabled; program randomness unseeded. Baselines, fixtures and stores were outside the repository. Standalone check_machine ran before each series, never during recordings. No concurrent local tests, builds or profiling.

Two completed A/B/A/B series contain 80 observations: each block ran native and Python P once, F once and three fresh-store trivial failing tests (T). P/F entries below are means of two runs per source; T means of six. Memory is the maximum per-run process peak RSS, separately for program and launcher. Every raw observation is retained outside the repository; no new timing series was run for closure.

| Baseline | Reader | Fixture | CPU s A → HEAD | Wall s A → HEAD | Program MiB A → HEAD | Launcher MiB A → HEAD |
|---|---|---|---:|---:|---:|---:|
| 3c2742b | native | P | 12.288 → 17.468 | 24.263 → 30.026 | 338.9 → 339.8 | 17.8 → 21.1 |
| 3c2742b | native | F | 11.323 → 12.176 | 20.068 → 20.697 | 357.4 → 358.8 | 17.8 → 21.3 |
| 3c2742b | native | T | 0.141 → 0.139 | 1.109 → 0.817 | 36.4 → 36.8 | 17.7 → 21.1 |
| 3c2742b | python | P | 44.434 → 56.397 | 55.459 → 67.451 | 336.4 → 337.2 | 15.8 → 19.4 |
| 3c2742b | python | F | 161.226 → 171.221 | 170.713 → 181.882 | 353.4 → 354.1 | 15.7 → 19.4 |
| 3c2742b | python | T | 0.135 → 0.216 | 1.113 → 0.839 | 34.5 → 35.0 | 15.8 → 19.4 |
| f1d6bcc | native | P | 16.766 → 17.158 | 28.634 → 30.103 | 339.9 → 340.1 | 303.0 → 21.1 |
| f1d6bcc | native | F | 13.557 → 13.025 | 23.328 → 22.051 | 360.5 → 359.5 | 294.4 → 21.1 |
| f1d6bcc | native | T | 0.138 → 0.145 | 0.932 → 0.832 | 37.0 → 36.8 | 22.1 → 21.1 |
| f1d6bcc | python | P | 57.144 → 57.492 | 69.143 → 68.271 | 337.7 → 337.3 | 301.3 → 19.4 |
| f1d6bcc | python | F | 171.524 → 169.918 | 182.496 → 179.477 | 355.7 → 355.7 | 292.8 → 19.4 |
| f1d6bcc | python | T | 0.150 → 0.141 | 0.899 → 0.787 | 35.0 → 35.0 | 20.2 → 19.4 |

Native P against f1d6bcc averages 30.103 s versus 28.634 s wall: +1.469 s. This is inside the measured spread (about 3 s) and is **not distinguishable**; it is not evidence of a native P speed win. Recording CPU is 17.158 versus 16.766 s (+0.392 s). Python P/F changes are also within the observed spread. Native F averages 22.051 versus 23.328 s wall. These are directional measurements, not a promise for every program.

The pre-C1 target was not reached: native P averages 17.468 versus 12.288 s recording CPU against 3c2742b; F 12.176 versus 11.323 s. Retained guarantees include safe type/namespace inspection, invocation ownership, atomic accounting and failure rollback; the remaining cost is not a proven irreducible lower bound.

Remaining scopes, measured with the separate minimal walk-entry probe (raw CPU seconds, probe overhead included):

| Scope | P | F | Guarantee/work |
|---|---:|---:|---|
| Native capture boundary, inclusive | 4.259 | 5.154 | Complete structural traversal/hash, safe fallback and Python redaction/normalization decisions |
| Owned-walk wrapper, exclusive | 2.765 | 1.433 | Per-value metadata, exact counters, transactional isolation and rollback |
| Signature entry/cache, exclusive | 1.282 | 0.614 | Budget, policy and cache metadata handling |

That probe measured about 829/873 ns per timer event (P/F), with about 1.19M/0.517M events; its values are not unprobed phase costs. The broader deterministic profile also identifies frame close, argument fingerprinting, start capture and checked namespaces as remaining Python work preserving entry/exit evidence, cleanup and the no-user-code walk rule. It charges uninstrumented C/stdlib work to its caller and cannot isolate pure Rust traversal from all bridge costs.

The native rollback ledger is now confined to native-selected walks. PyFrame_GetVar snapshots arguments without f_locals on the fingerprint path; recording control and detail/state operations remain Python. Weak watched layouts are reused within each walk; no user value facts were newly cached across calls.

SQLite references remove the full-result duplicate while retaining canonical content: the real P result reconstructed 84,430,277 bytes from an 8,891-byte owning reference file, F 87,128,821 from 25,217 bytes. Exact bytes and SHA-256 matched the previous writer before and after machine merge. Section writes are acknowledged after commit; failures retain complete JSON and disclose fallback. Readback, missing/pruned errors and format details are documented in inspection-ranking.md.
