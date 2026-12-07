# Recursive helper prediction prototype

Status: implemented and exercised by the accepted OpenMRS/Keycloak and Deep
benchmark captures. The 2026-12-07 complete experiment report, including all
regressions and source-bound acceptance receipts, is preserved in external-tools
`results/20261207-complete-experiment/`. This is a bounded prototype, not a
general recursive-function compiler.
The pre-prototype runtime checkpoint is `7845d76f3`. The Keycloak visit rewrite
and its negative result are preserved separately in external-tools `a7cf0474`.

This extension targets ordinary recursive helper calls without rewriting the
application into a different walker traversal. Native statements retain their
ordering, exceptions, visited-set checks, local aggregation and short circuits.

## Forecast targets

* Activation: a native invocation was attempted, then either returned at its
  private guard or reached its first graph read. This is OpenMRS's visited-set
  boundary. The label is 0 or 1, never a cache-hit or fetched-row label.
* Continuation: an invocation made a native recursive call. The initial
  certificate supports at most one such call per invocation for this target,
  as in Keycloak's optional parent traversal. The label is the actual count.

The two targets have distinct keys. Declared primitive walker inputs partition
their contexts. Only normally completed native scopes train the bounded model;
exceptions, missing instrumentation and capacity overflow censor observations.
Cold estimates remain explicitly unknown and use the existing exploratory
expectation of 1.0. The current cutoff is 0.2, with a 64-depth prototype bound.

## Compilation and execution

The compiler must certify the entire helper body with a closed structural
grammar. A matching function name or an arbitrary unclassified `if` is not a
proof. Exact node and edge types, primitive field storage, ordinary methods,
private primitive containers, native query shapes and immutable query inputs
are bound before submitting a worker. Unknown effects decline speculation.

The ID statement follows the certified read dependencies and applies the known
`is_set` field predicate in SQL. It multiplies the learned expectation during
future expansion. Fetch-frontier deduplication avoids repeatedly querying the
same origin, including cycles. This internal deduplication does not reproduce
the application's visited set, does not change native DFS order, and does not
deduplicate output occurrences. Each emitted native path retains its complete
ordered edge/node pairs and explicit empty marker. Omitted paths remain unknown.

OpenMRS's membership and member-to-child reads form one per-invocation block
after the native activation guard. Keycloak's attribute read and conditional
parent read remain distinct blocks: Base does not assume the parent read is
required. Adaptive may extend across the conditional boundary. A worker uses
one ID statement followed by one payload batch; setup and snapshot protocol are
accounted for separately. No foreground wait is added.

The prototype's product forecast is a history-based approximation, not a proof
of independence or a simulation of request-local state. In particular, shared
nodes and changing visited history can make activation probabilities differ
within one request. Semantic correctness relies on native fallback and complete
path validation, not on prediction accuracy.

## Acceptance checks

Keep the original OpenMRS and Keycloak apps, fixtures, oracles and operation
ordering. Test shared/cyclic membership, duplicate occurrences, empty sets,
DFS order, attribute-list duplicates, first matching group, aggregation,
nullable parents, and native errors. Reject malformed, missing, overflowing or
foreign SQL rows atomically. Compare Off, Base and Adaptive on clarity1, with
all process vectors and regressions retained. Repeat the larger Deep10 sanity
suite: one deterministic SQLBlock per app and preserved performance benefits.
