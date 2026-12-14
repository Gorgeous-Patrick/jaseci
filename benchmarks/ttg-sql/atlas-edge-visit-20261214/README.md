# Atlas typed-edge visit: suitability and short native validation

Atlas lineage is explicitly classified as a suitable VisitWeave workload.
Scope: the pinned Apache Atlas OUTPUT/unbounded/read-only semantic subset,
including cyclic lineage, shared relations and an isolated root. This does not
claim support for the entire Atlas service or every edge callback.

Application registration and unchanged workload/oracle/fixture sources:
`Gorgeous-Patrick/jaseci_external_tools`, commit **5c36fcd5**.
Runtime base commit: **508c0c6ef**; the commit containing this bundle adds the
tested passive typed-edge fusion, exact native wait-key handling and tests.

54 focused tests passed. 12/12 native cells, 66 workflows / 198 business HTTP
requests passed correctness and full state checks, with local runtime and
clarity1 PostgreSQL. Off / Base-wait / Adaptive-wait main means are
719.020 / 217.970 / 218.347 ms per three-request workflow. SQL statements
611→65; protocol Ready cycles 611→45. The isolated request still regresses.
One static collector SQLBlock / zero SQLRegions; three submitted fused jobs
per workflow. No conditional-model benefit is inferred from this workload.

See [Chinese report](evidence/REPORT-zh.md) and the machine-readable CSVs in
`evidence/analysis/`. The report's statement that the new patch was not yet
committed records its original delivery state; this bundle commits it.
Historical failed test invocation/resource preflight and previous unfused
results are retained; no timing pool crosses runtime revisions.

`bundle-manifest.json` binds copied bytes to original workspace paths.
Frozen source manifests retain external sibling dependencies, exact paths and
hashes. Harness files are archival copies, not a self-contained relocatable
installation: reproduce from the original workspace structure or restore the
bound dependencies, and create a new plan/owner/output namespace. Full native
raw archives remain on the owned clarity1 namespace; their hashes and restore
references are in `evidence/completed-cell-index.json`. This git bundle keeps
compact measurements, public configuration, sources and provenance only;
private connection/credential files are excluded.

This is an Atlas short experiment, not a rerun of the full application matrix.
No existing full-study results or paper-repository data were overwritten.
