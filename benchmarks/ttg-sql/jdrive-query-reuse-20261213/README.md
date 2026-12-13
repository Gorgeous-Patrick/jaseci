# JDrive local-query reuse: compiler fix and short native check

The compiler follows a single-definition graph-query local through an output loop and trailing visit. Native effects remain in the foreground; unsafe mutations/escapes still decline. Cyclic-result rejection is unchanged.

- `compiler-fix/REPORT-zh.md`: compiler changes, 62 passing regression tests, and real JDrive catalog checks.
- `short-test/REPORT-zh.md`: independently repeated Off/Base-wait/Adaptive-wait comparison against a fresh owned PostgreSQL instance on clarity1. All 12 cells accepted; Base 111.350 ms, Adaptive 111.764 ms, Off 403.293 ms. Three process repeats per measured mode.
- `short-test/analysis/`: full nine main process summaries and primary results; `evaluation-requests.csv` contains all 27 measured requests.
- `short-test/archive-receipts/`: exact remote lossless raw-data references and hashes. No credentials included.
- `app/`: the measured application source; original fixture/oracle/protocol references are retained in the study metadata.
- `wait-tests.txt`: 11 optional-wait regressions passed before commit.

This directory is an evidence copy, not a relocated standalone harness. Reproduction commands in the Chinese report use the original workspace harness and immutable parent snapshot. Machine-local paths in source manifests preserve provenance. The post-capture metadata-reader error and its repair are explicitly retained. Raw archives remain at the recorded task-owned clarity1 paths; old study and paper data were not overwritten.
