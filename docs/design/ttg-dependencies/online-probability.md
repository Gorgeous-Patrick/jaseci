# Online probability policy for background SQL

Select the experimental policy with the existing configuration surface:

```toml
[run]
prefetching = "ttg_dependency"
async_prefetch = "thread"
ttg_background_sql = true
ttg_prefetch_model = "probability"
```

The default remains `always`. `ProbabilityPrefetch(engine=ProbabilityModel(...))`
can also be supplied through `use_prefetch_model` or `dependency_prefetch` for an
isolated experiment. The default engine is shared within a process; restarting
the process resets learning. No database or disk persistence is performed.

Defaults use 16 samples, 95% posterior bounds, and one randomly positioned probe
per block of 32 eligible rejected decisions. The observation window expands to
512 to retain sparse probes; it is capped at 4,096. The runtime examines at most
32 learned service depths, 64 native necessity depths and 16 adjacent fusion candidates. Its
current joint-admission threshold is 0.5 and SQL necessity cutoff is 0.2; the
existing 2,048-row budget and overflow rejection still apply. These are
experimental policy settings, not correctness assumptions.
Confidently low service probability thins probes further within the same global
budget, with a nonzero refresh floor. Unknown and censored contexts retain the
ordinary exploration rate; aging can return a context to that rate.

## What is predicted

Each compiler-certified graph demand has its own source/region/type-context
bucket. The model estimates necessity and the **joint probability of native
demand and timely background service**. It does not multiply independent
estimates of demand and readiness. Native lookups still run normally; a policy
decision only controls speculation. A target at a direct pre-Visit hook has no
lead and is skipped (a certified recursive program can still benefit its later
origins). Entry/resumed-region targets learn their actual lead times.

An actual native pairs lookup supplies the demand timestamp. A positive service
label requires an actual cache return of that exact target or its validated
native SQL alias, in the same actor/epoch, after owner publication. Worker or
Future completion alone is insufficient. A miss while a submitted job is
pending is a service negative for that Access. Absent demand is negative only
after normal scope completion. Errors, incomplete scopes, rejected jobs' absent
latency, and missing observations remain censored. Runtime profiling errors
disable feedback/speculation and never waive a native check.

The native miss cost includes the resolver's SQL and payload materialization.
One worker wall interval includes setup, binding, SQL, payload and cleanup; it
is divided among that job's profiled targets as an explicitly **shared cost
estimate**, not per-statement latency or CPU time. Admission requires enough
evidence that a conservative joint-probability estimate times observed native
miss cost exceeds this estimated speculative cost. This is an observational
forecast, not proof of a causal speedup. The measured benchmark must include
foreground profiling/admission overhead.
For a compiler-certified homogeneous linear query, deeper cache hits may have
no own native miss samples. Admission can then use a measured miss cost from the
same source/query shape at the base depth. The decision explicitly records this
reference; it does not add fictitious per-depth cost observations.

## SQL fusion and depth cutoff

The compiler emits bounded adjacent-pair candidates from supported finite,
predicate-free graph demands. Each is one tagged `UNION ALL` query plan, with
separate origin parameters, stable order and overflow sentinel for each branch.
This differs from sending separate SQL statements in one protocol batch. The
runtime chooses among already compiled candidates using co-demand, actual
separate/merged action costs and early-target service evidence. Both guarded
bindings must actually be available; otherwise the original statements remain.
No predicate is made true by a statistical prediction.
When candidates compete, a learned admission takes priority over an exploratory
candidate, irrespective of source order.

Certified homogeneous linear recurrence has an optional bound probability
array. Depth zero is the current origin; element one scores expansion of its
successor origin. These are cumulative **necessity** observations, not
independent marginals multiplied twice. A low service probability at an early
origin must not cut off deeper targets that can still be timely. Block admission
therefore also considers the joint utility of its profiled later targets.
Necessity has a separate native-observation history. The first certified chain
entry is registered before admission; full native path results supply actual
origin-to-successor identities, including topology and cache results. Normal
scope completion can label deeper demand absent even when no background job
ran. Fanout, cycles, unlinked demand, invalidation and incomplete resolver
coverage censor negative labels. Depth is never inferred from visit counts.
Successful outer-walker completion seals demand-only labels before the normal
Session commit replaces the query-cache epoch. The outer profile consumes this
snapshot only when its scope also closes successfully. An earlier invalidation
or a failed outer scope still censors absence. Sealing neither publishes cache
entries nor extends a background lease; it only distinguishes normal completion
from invalidation during execution.
This first-origin curve is not reused for a later origin in the same request.
Unknown depths explore neutrally under the normal job budget. Well observed
low-probability depths can stop expansion
inside PostgreSQL. The cutoff removes **whole future origins**: reached origins
retain complete native-order neighbor results, ACL checks, duplicates and caps.
A pruned origin supplies no empty-result cache entry or whole-chain certificate.
The foreground will query it if execution actually reaches it.

Output-tree certificates, arbitrary predicates, dynamic lookup origins and
general heterogeneous fusion are not trained by this initial background policy.
Unsupported targets retain ordinary foreground execution. This implementation
does not infer graph depth from source line numbers or native visit counts;
recursive depth observations come from actual SQL result origins.

## Bounded learning and evaluation

Source/context/history keys exclude actor IDs, row IDs, credentials and request
IDs. Exact ephemeral provenance stays in a bounded owner-local ledger. The
shared model uses locked bounded rolling histories and LRU caps. Estimates
are computed lazily and cached until observation or eviction; repeated
decisions do not repeatedly scan the same history. Missing
evidence cannot turn into a zero-latency sample. Budgeted randomized probes
allow learning after rejection without deterministic phase-lock to one site.
Model parameters, training cost, cold starts and unfavorable measurements must
be reported along with warmed results. A near-only workload has no intrinsic
prefetch benefit; skipping its speculation does not guarantee zero overhead or
a speedup over TTG off.

The Beta posterior bounds are conservative bounds under the model's assumed
Bernoulli observations. Adaptive admission, censoring and repeated requests can
select which outcomes are observed. These estimates are not demonstrated to be
unbiased or calibrated population probabilities, and their confidence setting
is not a measured end-to-end speedup guarantee.

## Local native evaluation (2026-12-02)

The final implementation passed eight native correctness cells, including exact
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
