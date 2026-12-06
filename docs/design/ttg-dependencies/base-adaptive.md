# TTG Base and TTG Adaptive

These modes ablate **conditional SQLRegion expansion**, not the legacy
`ProbabilityPrefetch` demand/service/cost admission policy. Both use
`AlwaysPrefetch` to admit supported, certified SQLBlock work.

| Mode | Prefetch | Deterministic SQLBlock fusion | Conditional SQLRegion expansion / online visit model |
| --- | --- | --- | --- |
| Off | disabled | disabled at runtime | disabled |
| TTG Base | enabled | enabled | disabled |
| TTG Adaptive | enabled | enabled | enabled where certified |

The shared compiler catalog is independent of the runtime mode. A region in
the catalog is a capability, not proof that it executed. Unsupported shapes
retain native execution in both TTG modes. Adaptive does not imply support
for arbitrary branching, visited-set conditions, or heterogeneous transitions.

## Configuration

```toml
[run]
prefetching = "ttg_dependency"
prefetch_limit = 2048
async_prefetch = "thread"
prefetch_workers = 1
ttg_background_sql = true
ttg_prefetch_model = "always"
ttg_sqlregion_prediction = false  # TTG Base (default)
```

Set only `ttg_sqlregion_prediction = true` for **TTG Adaptive**. For **Off**,
set `prefetching = ""` (and disable background SQL in benchmark configurations).
Do not select `ttg_prefetch_model = "probability"` as an alias for Adaptive;
that is a separate historical admission policy.

The direct `dependency_prefetch` API has the corresponding
`sqlregion_prediction=False` argument. Runtime metrics retain the compatible
`effective_mode="background_sql"` and additionally expose `ttg_mode` as
`base`/`adaptive` and `region_prediction_enabled` as a boolean.

## What changes

Base keeps the complete current-origin block's native query descriptor,
including its cache identity, ACL bindings and sentinel limit. It removes
conditional recursive execution descriptors from a per-run program projection.
In particular it cannot fall back to the old unprofiled linear CTE and silently
expand future conditional blocks. It installs no native visit-count observer
and performs no visit-model estimate or update for SQLRegion expansion.

Adaptive keeps the existing certified conditional-linear SQLRegion path:
native visit insertions train a bounded rolling expected-count model; each
job binds an immutable mean; SQL accumulates expected visits and stops future
origins below the configured certificate threshold. An entire queried block
is validated before publication; a pruned origin is never an empty-result proof.
The current default is 16 warm-up samples, a 4096-observation window, and a
0.2 expected-visit cutoff, with existing row/depth bounds unchanged.

Neither mode changes native branches, creates a foreground wait point, or
prunes native execution. Deterministic output-tree/effect-graph artifacts are
identical between modes. A two-stage background job (ID, then payload) does not
imply two RTTs for the complete foreground request.

## Compatibility and validation

The new flag defaults to **false**. Prior experimental configurations that
implicitly enabled conditional region expansion under Always must explicitly
set it to true when using this runtime. Archived measurements remain bound to
their original source snapshots; they are not relabeled as new-mode results.

`test_ttg_modes.py` checks real TOML loading, shared catalog preservation and
actual bound nonrecursive versus recursive SQL, including the no-legacy-fallback
case. Deep application SQLBlock counts and performance require separate native
sanity measurements; these unit tests alone do not establish performance parity.
