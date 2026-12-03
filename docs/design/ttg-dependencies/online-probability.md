# Online probability policy for background SQL

Select the experimental policy with the existing configuration surface:

```toml
[run]
prefetching = "ttg_dependency"
async_prefetch = "thread"
ttg_background_sql = true
ttg_prefetch_model = "probability"
```

The default remains `always`. An explicit `ProbabilityPrefetch(engine=...)` can
isolate learning for an experiment. The default model learns within the current
process; a restart resets it. No learned state is persisted to the database.

## Logical SqlBlock and its runtime binding

A SqlBlock groups accesses whose dependency relation has been certified by the
compiler and bound to the running graph. It is not a SQL statement, protocol
batch, or necessarily a single handler basic block. The serialized catalog is
`graph.access_plan.sql_blocks`. Each entry has a stable template identity,
source member IDs and shape identities, and an optional traversal certificate.

* `MixedInvoice.read` has one finite block containing all three unconditional
  accesses: Heavy, LaterB and LaterC. Its ID stage is one tagged `UNION ALL`
  statement covering all three members, followed by the payload stage.
* `VisibleFolderTree.walk` in JDrive has one certified `output_tree` block.
  The loop and trailing visit use the same path shape. Recursive Folder
  activations reuse one owner-scope block instance; they do not create a new
  logical block for each Folder. Both `always` and `probability` can execute the
  certified recursive ID plan and payload stage.

Reusable template/statistics identities exclude actor, row, epoch and request
IDs. A runtime binding retains the exact actor, origin, epoch and owner scope.
Finite bindings distinguish origins. A tree binding retains its first origin
and records later native activations under that same instance. The bounded
registry separately reports native activation origins and validated published
coverage. Neither registry membership nor a template is cache-completeness proof.

The finite compiler supports one to 32 predicate-free demands, independently
ordered and capped. Every selected empty branch must return an explicit marker.
A missing branch, incomplete cardinality, invalid provenance or overflow rejects
the entire fused result before publication. Existing native descriptors still
define the actual cache keys. Unsupported fusion retains the original statement
path, or declines speculation; foreground execution remains authoritative.

## Block admission and observed service

### Agreed compiler and policy contract

The intended contract is one database round trip to obtain the complete ID
result of an admitted SqlBlock. Fetching the payload is a separate stage.
Transaction setup may share the ID-stage protocol batch; this contract does
not count connection establishment or foreground snapshot export as free.
Mixed's whole finite statement and JDrive's recursive statement implement this
contract for their supported shapes. Splitting a block into dependent ID-stage
round trips is not an alternative implementation of this contract. Existing
unsupported-shape fallbacks remain fallbacks, not proof of whole-block prefetch.

Compiler analysis must establish read/write dependencies, effects and legal
block boundaries, including graph traversal across abilities. Private output
accumulation should not itself be a boundary when noninterference with the
graph reads can be proved. This requires receiver/alias/effect and control-flow
reasoning, not a blanket exemption for methods named `append`. Current narrow
output-tree certificates and ordinary-access analysis do not yet provide this
uniform analysis; JDrive support must not be read as general walker support.

The cost model's intended decisions are:

1. Whether to prefetch a whole SqlBlock, using demand probability, usable lead
   time and expected benefit versus cost. This includes deciding whether to
   prefetch a later, conditionally reached block.
2. Whether to prefetch multiple SqlBlocks together using a compiler-proven
   legal fused plan. Their combined ID stage must still take one round trip;
   co-demand, cost and the earlier block's availability deadline inform the
   decision.

The compiler proves legality; the model predicts profitability. The model
must not reinterpret the deterministic members of one block as independent
probabilistic targets to select or split. General cross-block prediction and
fusion remain intended scope, not a claim that the current implementation
supports arbitrary block transitions (see Scope and limits below).

Known required members of the current bound block are necessary by construction.
Their necessity is not discounted by a learned probability. The policy decides
whether executing the **whole block** is worthwhile. It cannot select just an
arbitrary pair from Mixed's three known accesses. A first Access that is already
near does not by itself veto benefits to later members.

Timing utility is learned from actual native demands and cache returns. Positive
background service requires the actual returned key (or a published native
alias), actor and epoch to match validated owner publication. Worker completion
alone is insufficient. Shared aliases must not duplicate savings: JDrive's loop
and visit can use the same per-origin cache entry. The block's worker cost is
observed once, not divided into invented per-query durations. Forecasts based on
service frequency, observed native misses and shared block cost are observational
estimates, not proof of causal speedup.

Randomized bounded probes allow cold learning; a test may explicitly configure
more frequent probes but must not seed fictitious observations. Unknown costs,
unfinished scopes and profiling failures remain unknown. Safety, ACL, snapshot,
cancellation and full-result validation never depend on a probability threshold.
No prediction removes a foreground Access or makes a false guard true.

## Scope and limits

This repair establishes block identity and whole-block admission for finite
regions and the certified output-tree traversal. It does **not** claim a general
predictor that speculatively follows arbitrary conditional blocks A → B → C.
Recording native block transitions alone is not permission to execute an
unreached block. General heterogeneous fusion and unresolved predicates retain
native fallback.

The earlier adjacent-pair and homogeneous depth-cutoff compiler APIs remain
available for compatibility and focused tests. A homogeneous necessity-depth
curve is not a general cross-block control-flow model. The earlier December 2
measurements below used that earlier runtime policy; they are preserved evidence,
not performance results for the unified SqlBlock implementation.

Model histories and registries are bounded. Posterior intervals assume the
model's Bernoulli observations; adaptive admission and censoring can select
which outcomes are observed. They are not measured end-to-end speedup guarantees.
A near-only workload may have no prefetch benefit, and skipping speculation does
not eliminate the cost of profiling and admission.

## Unified-block correctness regression (2026-12-03)

Real MixedInvoice and JDrive sources passed all six local PostgreSQL cases:
each application under Off, Always, and Probability. Business reports and full
persisted graph state matched across modes. Repository catalog tests compile
the actual sources and verify stable identities on repeated compilation.

| Application | Logical blocks | Runtime evidence in each admitted case |
|---|---:|---|
| MixedInvoice | 1 finite block, 3 members | One instance, all three accesses covered by one ID statement and one payload stage |
| JDrive VisibleFolderTree | 1 output-tree block, 2 source aliases | One instance across six Folder origins; loop and visit share each origin's cache key |

Each admitted case observed two background send/Sync/Ready cycles on its private
backend. After owner publication, the covered foreground traversal issued no
anchor queries. Off submitted no background jobs. These counts exclude the
foreground snapshot export and application setup.

This is a correctness regression, **not a performance measurement**: a test-only
hook waits for the submitted Future, and Probability uses exploration interval
one with seed 42 to exercise cold admission without fabricated observations.
There is no production wait. The first JDrive attempt exposed missing Jac object
metadata in the test oracle; strict type/UUID/key validation repaired that oracle
without changing runtime or business code. Its failed evidence was retained;
the passing Mixed cases were carried with unchanged-source proof, and all three
JDrive modes were rerun. Native records are under the parent workspace's
`project-notes/measurements/ttg-sqlblock-regression-20261203`; compact receipts
are durable, while full raw records remain in the test's RAM directory.

## Historical local native evaluation (2026-12-02)

The December 2 implementation passed eight native correctness cells, including exact
business output and persisted graph checks for each policy/workload. A separate
PostgreSQL fixture passed 14 SQL semantics checks. Focused tests passed 38 model,
27 ledger, 14 worker/owner-publication, 11 compiler, and 27 existing background
SQL cases. In particular, missing fused branches cannot become false empty
results, and completed native traversal records absent deeper demand even when
the normal commit replaces the cache epoch.

Performance used local free-threaded Jac and local PostgreSQL, one fresh process
per policy/workload, one cold request, 192 training requests, and eight test
requests. Learning continued during test. The declared experimental model used
window 256, minimum eight samples, confidence 0.90, exploration interval two,
and seed 42. These deliberately faster-learning settings differ from defaults.
There were no sleeps, injected database delays, preseeded observations, or
foreground waits for prefetch. Setup and post-response observer drains were
outside HTTP; common instrumentation and foreground model work were measured.

The following are **total HTTP milliseconds for the eight test requests**.
Negative change is faster. These are descriptive correlated requests within one
process, not eight independent experimental repetitions.

| Workload | TTG off | Probability | Change | Off / probability median (ms) |
|---|---:|---:|---:|---:|
| NearOnly, 256 immediate rows | 426.834 | 444.922 | +4.24% | 53.488 / 55.128 |
| MixedInvoice, 256/8/8 rows | 483.714 | 491.574 | +1.63% | 60.244 / 60.622 |
| MixedInvoice, 256/256/256 rows | 1,224.221 | 1,159.263 | -5.31% | 152.850 / 144.686 |
| DecayReview, varying depth | 655.414 | 619.124 | -5.54% | 68.216 / 75.116 |

For DecayReview, a mixture median hides the depth-dependent tradeoff. In the
fixed test order the matched observations were:

| Requested reviews | Off (ms) | Probability (ms) | Change |
|---|---:|---:|---:|
| 1, first request | 62.666 | 67.923 | +8.39% |
| 2 | 61.466 | 67.496 | +9.81% |
| 4 | 64.388 | 74.805 | +16.18% |
| 8 | 72.043 | 75.427 | +4.70% |
| 1, second request | 61.437 | 67.195 | +9.37% |
| 16 | 81.338 | 80.194 | -1.41% |
| 32 | 104.618 | 85.717 | -18.07% |
| 64 | 147.457 | 100.368 | -31.93% |

Training is not free. The 192-request HTTP totals were 10,589.742 → 10,675.890 ms
for NearOnly (+0.81%), 11,840.536 → 11,855.682 ms for small MixedInvoice (+0.13%),
29,904.552 → 28,892.966 ms for large MixedInvoice (-3.38%), and
15,350.616 → 14,941.966 ms for DecayReview (-2.66%). All cold/training/test vectors,
drain durations, configuration and evidence hashes are retained in
[the sanitized measurement record](measurements/probability-local-20261202.json).
The workspace-bound harness is `reproduction/ttg-probability-bench-20261202` in
the parent workspace; it requires its explicit runtime bindings and owned
PostgreSQL instance and is not a standalone fresh-checkout launcher.

An earlier preserved implementation had test-total changes of +1.18% NearOnly,
-0.80% small MixedInvoice (its median regressed +2.07%), and +17.51% DecayReview,
including a 229.035 ms shallow-request outlier. Those observations motivated
the bounded model caching, pair-priority, cost-reference and native-necessity
repairs; they are not pooled with the final results. The final larger workload
is a separately declared dataset, not a replacement for the small regression.

Saved execution records also distinguish policy decisions from execution. A
large-MixedInvoice test request contains a completed finite `UNION ALL`
statement joined to its actual worker job and batch interval. Its eight test
requests recorded 16 exact background cache hits; the policy's fusion counter
was five. A DecayReview test job captured a necessity vector whose first
below-threshold depth was 47 and returned 47 SQL rows, matching the prediction
instead of traversing all 64 remaining fixture origins. The last-origin label
is derived from that row count and the verified single-successor fixture, not
from a captured last-row UID. A separate worker path count was unavailable.
These execution checks do not attribute the measured speedup solely to fusion
or pruning, nor equate published rows with timely hits.

This experiment demonstrates useful workload-specific gains, especially at
deeper traversal, while retaining shallow and small-workload regressions. It
does not establish universal improvement, a calibrated probability model, or
causal attribution of individual milliseconds. The policy remains opt-in.
