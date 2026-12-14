# Source-only post-stop E2E port

Thin port of `project-notes/measurements/visitweave-full-wait-20261212/postprocess/{check_stopped_owners,verify_capture,extract,extract_remote,analyze}.py`. This directory was authored while isolated Atlas capture ran; no module import, execution, test, compiler, DB, remote read, active-outcome read or render was performed. Existing top-level capture files and frozen sources were not edited.

After the controller has exited successfully:

```bash
python3 -B reproduction/visitweave-cyclic-full-20261213/postprocess/run.py \
  --plan <EXACT_CAPTURE_PLAN.json> \
  --output <NEW_POSTPROCESS_DIRECTORY>
```

Optional `--render` reuses the original horizontal `draw_http` function in `reproduction/ttg-complete-report-20261207/render.py`, with VisitWeave/wait label changes only. The default performs no rendering. The output must be fresh and outside both capture/native and this source directory.

The pipeline serially runs:

1. `check_stopped_owners.py --plan P --output owner-status.json`: requires completed passed suite, reads status only for exact plan-owned PG instances, verifies PG3/noPID. RPC uses `record=False`, so it does not append to capture lifecycle files.
2. `verify_capture.py --plan P --owner-status ... --index-output completed-cell-index.json --verification-output verification.json`: independently validates exact prepare/pilot/main rows; per-stage SHA/index/arm/repeat and phase/request counts; successful archive upload/full-member readback/independent download SHA; member map and journal; current source hashes; three lifecycle receipts per app, all owned child exit0, stopped PG and closed tunnels. Fresh owner status must name the same plan and follow suite finish.
3. `extract.py --plan P --index ... --verification ... --output extracted`: one read-only remote archive reader, no PG/app start and no local archive expansion. It checks full archive SHA and exact summary member SHA/bytes, business oracle/drain completion, generation2 metrics, and request-role SENT/Ready reconciliation before producing `cells.jsonl`.
4. `analyze.py --plan P --extracted extracted --output analysis [--render]`: same accepted CSV/JSON schemas and arithmetic. It requires the exact extraction plan ref and derives every expected process/phase/request count from that plan.

The standard short Atlas plan is12 cells:3pilot ×(1cold+1warm+2eval) and9main ×(1cold+2warm+3eval), totaling66 complete workflows/198HTTP for its3operations. Full17 plan is204 cells:51pilot+153main,1887WF/5550HTTP, with8 main evaluation workflows. Counts come from the actual supplied plan, not those explanatory literals. Short and full outputs remain in separate directories and retain exact plan provenance; no pooling.

Each workflow sums all declared operation HTTPs. Each process averages its plan-declared3 or8 main evaluation workflows; the main point equally averages its3 process means. All pilot/cold/warm/evaluation records, process vectors/ranges, relative ratios, SQL SENT/status/purpose/kind, Ready cycles, postresponse drain, role counters, wait rows and mechanism rows remain present. No CI/model estimate is introduced. `any_wait_requests` is a request-level union; overlapping scope wait counters/times are not summed into a request wait total. Enabled wait does not imply positive actual wait.

Outputs retain accepted names: `requests.csv`, `workflows.csv`, `process-phases.csv`, `phase-means.csv`, `performance.{csv,json}`, `request-role-counts.csv`, `request-sql-categories.csv`, `wait-scope-rows.csv`, `mechanism-scope-rows.csv`, and a manifest. The completed-cell-index retains the accepted `app/stage/cell/summary_archive/status/member_map/journal` schema so supplementary tools can consume it directly.

Optional raw SQL-shape reduction after stop uses the same exact-member protocol and the already authored accepted exchange reducer, restricted to main cells:

```bash
python3 -B reproduction/visitweave-cyclic-full-20261213/postprocess/extract.py \
  --plan <P> --index <POST>/completed-cell-index.json \
  --verification <POST>/verification.json --sql-shapes --output <NEW_SHAPES>
```

It emits `exchanges.jsonl` with9short or153full main cells, plus `completed.json`. Summary analysis deliberately refuses this different record type. Four-figure composition can consume a full-study shape directory through its existing `--jac` API; isolated short data is never accepted as full-study evidence. Run only one remote archive reader at a time.
