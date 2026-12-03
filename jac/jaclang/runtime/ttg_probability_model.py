"""Bounded online forecasts for speculative SQL targets, never semantic guards.

Keys are reusable source/context buckets, not request IDs or origin UUIDs. The
caller retains exact request/actor/epoch/target provenance and validates labels.
``history`` is the exact conditional prefix: it is neither truncated nor backed
off to marginal site statistics. Depth zero is the current SQL origin; depth one
scores expansion of the next origin, not the presence of its returned node.

Only completed native scopes can label absent demand. Cutoffs, cancellation,
missing instrumentation and unexecuted actions are censored. Native demand
after rejected prefetch still trains necessity. A known miss while an executed
candidate is pending is a service negative, even if coverage remains unknown.
Positive service/latency requires exact valid-target owner publication; worker
completion or Future completion is insufficient. ``ready_ms`` is hook-to-usable
publication wall including queue/bind/SQL and any required cleanup/publication;
it is not CPU, transport RTT, or speculative cost.

Rolling Beta posteriors learn necessity and the DIRECT joint demand/service
label. No independence product of need and timeliness is used. Bounds are
conservative Chebyshev posterior credible bounds, not calibrated frequentist
guarantees under adaptive/nonstationary sampling. Cost admission forecasts
joint-lower * observed native-miss mean - observed speculative-cost mean within
the same bucket. That transfer assumption is explicit, not a causal saving.

Pair trials must include both eligible sites, even when either is not demanded.
Actual action-conditioned separate/merged trials support observational fusion
forecasts and bounded exploration. Genuine paired trials can directly measure
early-target harm; unobserved merged outcomes are never synthesized. This module owns no timers, SQL, worker
objects, cache publication, or native execution. Pruned paths confer no empty
result/completeness proof. Callers must enforce those contracts independently.
"""

from collections import OrderedDict, deque
from dataclasses import dataclass
from math import isfinite, sqrt
from random import Random
from statistics import fmean, median
from threading import RLock


def _boolean(value, name, optional=False):
    if optional and value is None:
        return
    if type(value) is not bool:
        raise ValueError(f"{name} must be bool" + (" or None" if optional else ""))


def _number(value, name, *, optional=False, maximum=1e9):
    if optional and value is None:
        return
    if type(value) not in (float, int) or not isfinite(value) or not 0 <= value <= maximum:
        raise ValueError(f"{name} must be finite in [0, {maximum}]")


@dataclass(frozen=True)
class TargetKey:
    """Exact reusable conditional bucket; no live objects or per-request IDs."""

    context: str
    source: str
    history: tuple[str, ...] = ()
    depth: int = 0

    def __post_init__(self):
        strings = (self.context, self.source)
        if type(self.history) is not tuple or len(self.history) > 32:
            raise ValueError("history must be an exact tuple of at most 32 labels")
        for value in strings + self.history:
            if type(value) is not str or not value or len(value) > 256:
                raise ValueError("key labels must be nonempty strings of at most 256 characters")
        if type(self.depth) is not int or not 0 <= self.depth <= 1_000_000:
            raise ValueError("depth must be a bounded nonnegative integer")


@dataclass(frozen=True)
class TargetObservation:
    """One eligible native scope/target outcome; None explicitly means censored.

    False necessity requires scope_complete. Timely false can be known from an
    observed native miss without final coverage proof; it supplies no latency.
    ready_ms requires covered=True and is measured through OWNER usability.
    Costs are separately observed costs, never derived from lead or ready wall.
    """

    needed: bool | None
    scope_complete: bool = False
    executed: bool = False
    covered: bool | None = None
    timely: bool | None = None
    lead_ms: float | None = None
    ready_ms: float | None = None
    native_miss_ms: float | None = None
    speculative_ms: float | None = None

    def __post_init__(self):
        for name in ("needed", "covered", "timely"):
            _boolean(getattr(self, name), name, optional=True)
        for name in ("scope_complete", "executed"):
            _boolean(getattr(self, name), name)
        for name in ("lead_ms", "ready_ms", "native_miss_ms", "speculative_ms"):
            _number(getattr(self, name), name, optional=True)
        if self.needed is False and not self.scope_complete:
            raise ValueError("absent demand requires a completed native observation scope")
        if self.lead_ms is not None and self.needed is not True:
            raise ValueError("lead requires an actual native demand")
        if self.native_miss_ms is not None and self.needed is not True:
            raise ValueError("native miss cost requires actual demand")
        if self.speculative_ms is not None and not self.executed:
            raise ValueError("unexecuted speculative cost is unknown, not zero")
        if self.timely is not None and (not self.executed or self.needed is not True):
            raise ValueError("service label requires actual demand and an executed candidate")
        if (self.timely is True or self.ready_ms is not None) and (
            not self.executed or self.covered is not True
        ):
            raise ValueError("positive service/ready latency requires exact valid-target coverage")
        if self.lead_ms is not None and self.ready_ms is not None and self.timely is not None:
            if self.timely != (self.ready_ms < self.lead_ms):
                raise ValueError("service label disagrees with paired publication/demand clocks")

    @property
    def joint(self):
        """Known demand-and-service label, without guessing missing outcomes."""
        if self.needed is False:
            return False
        if self.needed is not True or not self.executed:
            return None
        if self.timely is not None:
            return self.timely
        if self.lead_ms is not None and self.ready_ms is not None:
            return self.ready_ms < self.lead_ms
        return None


@dataclass(frozen=True)
class PairObservation:
    """Both eligible sites, plus optional ACTUAL comparable merged observations.

    Left is the early target. Costs are observed plan costs, not summed waits or
    fabricated timing differences. Counterfactual missing values stay unknown.
    """

    left: TargetObservation
    right: TargetObservation
    merged_left: TargetObservation | None = None
    merged_right: TargetObservation | None = None
    both_eligible: bool = True
    separate_cost_ms: float | None = None
    merged_cost_ms: float | None = None
    action: str = "separate"

    def __post_init__(self):
        _boolean(self.both_eligible, "both_eligible")
        if not self.both_eligible:
            raise ValueError("pair denominator requires both sites eligible, not selected-only trials")
        for name in ("left", "right"):
            if type(getattr(self, name)) is not TargetObservation:
                raise ValueError("pair needs validated TargetObservation values")
        for name in ("merged_left", "merged_right"):
            value = getattr(self, name)
            if value is not None and type(value) is not TargetObservation:
                raise ValueError("merged outcome must be a TargetObservation or None")
        if (self.merged_left is None) != (self.merged_right is None):
            raise ValueError("supply both merged target observations or neither")
        if type(self.action) is not str or self.action not in ("separate", "merged", "paired"):
            raise ValueError("pair action must be separate, merged or paired")
        if self.action == "merged" and (self.merged_left is not None or self.separate_cost_ms is not None):
            raise ValueError("actual merged trial must not fabricate separate observations/cost")
        if self.action == "paired" and self.merged_left is None:
            raise ValueError("paired trial requires actual observations of both plans")
        if self.merged_left is not None:
            for original, merged in ((self.left, self.merged_left), (self.right, self.merged_right)):
                if original.needed != merged.needed:
                    raise ValueError("paired plans must describe the same native demand outcomes")
        for name in ("separate_cost_ms", "merged_cost_ms"):
            _number(getattr(self, name), name, optional=True)
        if self.merged_cost_ms is not None and self.merged_left is None and self.action != "merged":
            raise ValueError("merged cost requires observed merged targets")

    @property
    def effective_action(self):
        return "paired" if self.merged_left is not None else self.action


@dataclass(frozen=True)
class BetaEstimate:
    probability: float | None
    lower: float
    upper: float
    samples: int
    successes: int


@dataclass(frozen=True)
class TimingSummary:
    samples: int
    mean: float | None
    median: float | None
    minimum: float | None
    maximum: float | None


@dataclass(frozen=True)
class TargetEstimate:
    need: BetaEstimate
    joint: BetaEstimate
    lead_ms: TimingSummary
    ready_ms: TimingSummary
    native_miss_ms: TimingSummary
    speculative_ms: TimingSummary
    censored_need: int
    censored_joint: int


@dataclass(frozen=True)
class PairEstimate:
    co_demand: BetaEstimate
    right_given_left: BetaEstimate
    merged_joint: BetaEstimate
    early_delay_harm: BetaEstimate
    cost_saving_ms: TimingSummary
    early_native_miss_ms: TimingSummary
    trials: int
    separate_joint: BetaEstimate
    separate_early_service: BetaEstimate
    merged_early_service: BetaEstimate
    separate_cost_ms: TimingSummary
    merged_cost_ms: TimingSummary


@dataclass(frozen=True)
class Decision:
    action: str
    reason: str
    probability: float | None
    expected_benefit_ms: float | None = None
    cost_basis: str = "unavailable"
    cost_reference: TargetKey | None = None

    @property
    def admitted(self):
        return self.action in ("admit", "explore")


def _timing(values):
    values = tuple(values)
    if not values:
        return TimingSummary(0, None, None, None, None)
    return TimingSummary(len(values), fmean(values), median(values), min(values), max(values))


class ProbabilityModel:
    """Thread-safe rolling conditional model with hard memory/work limits.

    Each observation invalidates only its own cached estimate in O(1).
    Estimates are immutable: repeated reads are O(1), and a cache miss computes
    at most 4096 rows under the same lock as observation/eviction.
    Retention is max(window, min_samples * exploration_interval), capped by
    constructor validation at 4096. The default retains the expected minimum
    cold probes across skipped/censored scopes; random allocation is not a
    promise that each key obtains that many probes within a fixed horizon.
    All evidence and censor counts still age out by eligible observations.
    There is no scan of all keys. LRU eviction forgets old contexts, not aliases
    them to another history. One random offset per global exploration block
    avoids fixed-position phase locking. At most one per completed block of
    exploration_interval non-admissions explores; immediate targets never explore. Rejected actions may
    still learn from subsequent native scopes. No automatic request reset.
    Confidently poor joint outcomes thin those budgeted probes by upper/threshold
    (floor 1/16), never increase the global budget or lower admission protection.
    Aging can restore the cold rate; refresh is not permanent blacklisting.
    """

    def __init__(self, *, window=128, max_keys=1024, max_pairs=256,
                 min_samples=16, confidence=0.95, exploration_interval=32, seed=None):
        for name, value, ceiling in (("window", window, 4096), ("max_keys", max_keys, 16384),
                                     ("max_pairs", max_pairs, 4096), ("min_samples", min_samples, window),
                                     ("exploration_interval", exploration_interval, 1_000_000)):
            if type(value) is not int or not 1 <= value <= ceiling:
                raise ValueError(f"{name} must be a positive bounded integer")
        if type(confidence) not in (int, float) or not isfinite(confidence) or not 0 < confidence < 1:
            raise ValueError("confidence must be finite between zero and one")
        retention = max(window, min_samples * exploration_interval)
        if retention > 4096:
            raise ValueError("min_samples * exploration_interval exceeds the 4096-observation retention cap")
        if seed is not None and type(seed) is not int:
            raise ValueError("seed must be int or None")
        self.window, self.max_keys, self.max_pairs = retention, max_keys, max_pairs
        self.min_samples, self.confidence = min_samples, confidence
        self.exploration_interval = exploration_interval
        self._targets, self._pairs = OrderedDict(), OrderedDict()
        self._target_estimates, self._pair_estimates = {}, {}
        self._need_totals = {}
        self._lock = RLock()
        self._exploration_tick = 0
        self._rng = Random(seed)
        self._probe_offset = None
        self._empty_target_estimate = self._compute_target(())
        self._empty_pair_estimate = self._compute_pair(())

    @staticmethod
    def _key(key):
        if type(key) is not TargetKey:
            raise ValueError("use a validated immutable TargetKey")

    def _beta(self, values):
        labels = [v for v in values if v is not None]
        n, successes = len(labels), sum(labels)
        return self._beta_counts(n, successes)

    def _beta_counts(self, n, successes):
        if not n:
            return BetaEstimate(None, 0.0, 1.0, 0, 0)
        alpha, beta = successes + 1, n - successes + 1
        probability = alpha / (alpha + beta)
        variance = alpha * beta / ((alpha + beta) ** 2 * (alpha + beta + 1))
        radius = sqrt(variance / (1 - self.confidence))
        return BetaEstimate(probability, max(0.0, probability-radius), min(1.0, probability+radius), n, successes)

    def _append(self, table, estimates, key, value, limit):
        if key not in table:
            if len(table) == limit:
                evicted, _ = table.popitem(last=False)
                estimates.pop(evicted, None)
                if table is self._targets:
                    self._need_totals.pop(evicted, None)
            table[key] = deque(maxlen=self.window)
        estimates.pop(key, None)
        table.move_to_end(key)
        table[key].append(value)

    def observe(self, key, observation):
        self._key(key)
        if type(observation) is not TargetObservation:
            raise ValueError("observation must be TargetObservation")
        with self._lock:
            rows = self._targets.get(key)
            known, successes = self._need_totals.get(key, (0, 0))
            if rows is not None and len(rows) == self.window:
                expired = rows[0].needed
                if expired is not None:
                    known -= 1
                    successes -= int(expired)
            if observation.needed is not None:
                known += 1
                successes += int(observation.needed)
            self._append(self._targets, self._target_estimates, key, observation, self.max_keys)
            self._need_totals[key] = (known, successes)

    def estimate_need(self, key):
        """Exact necessity posterior in O(1), without scanning any observations.

        Rolling totals include only known native demand labels, expire with the
        same deque, and disappear on LRU eviction. Censoring never adds failure.
        This is the necessity-only frontier accessor; service admission continues
        to use the separate joint/cost evidence.
        """
        self._key(key)
        with self._lock:
            counts = self._need_totals.get(key)
            if counts is None:
                return self._empty_target_estimate.need
            self._targets.move_to_end(key)
            return self._beta_counts(*counts)

    def estimate(self, key):
        self._key(key)
        with self._lock:
            rows = self._targets.get(key)
            if rows is None:
                return self._empty_target_estimate
            self._targets.move_to_end(key)
            if key not in self._target_estimates:
                self._target_estimates[key] = self._compute_target(tuple(rows))
            return self._target_estimates[key]

    def _compute_target(self, rows):
        need = self._beta(r.needed for r in rows)
        joint = self._beta(r.joint for r in rows)
        timing = lambda field: _timing(getattr(r, field) for r in rows if getattr(r, field) is not None)
        return TargetEstimate(need, joint, timing("lead_ms"), timing("ready_ms"),
                              timing("native_miss_ms"), timing("speculative_ms"),
                              len(rows)-need.samples, len(rows)-joint.samples)

    def _refresh_fraction(self, estimate, minimum):
        if estimate.samples >= self.min_samples and estimate.upper < minimum:
            return max(1 / 16, estimate.upper / minimum)
        return 1.0

    def _explore_or(self, reason, probability, benefit, allow, *, refresh_fraction=1.0,
                    cost_basis="unavailable", cost_reference=None):
        if allow:
            with self._lock:
                if self._exploration_tick == 0:
                    self._probe_offset = self._rng.randrange(self.exploration_interval)
                probe = self._exploration_tick == self._probe_offset
                self._exploration_tick = (self._exploration_tick + 1) % self.exploration_interval
                if probe and (refresh_fraction == 1.0 or self._rng.random() < refresh_fraction):
                    prefix = "bounded_refresh:" if refresh_fraction < 1.0 else "bounded_probe:"
                    return Decision("explore", prefix+reason, probability, benefit,
                                    cost_basis, cost_reference)
        return Decision("skip", reason, probability, benefit, cost_basis, cost_reference)

    def decide(self, key, *, min_joint_probability=0.5, immediate=False,
               allow_exploration=True, min_benefit_ms=0.0, native_cost_reference=None):
        """Target-level admission; immediate Access is skipped independently.

        The caller chooses an immutable source/context/depth key, checks native
        semantics/permissions, and owns the actual bounded probe execution.
        A native_cost_reference is opt-in ONLY for a caller-certified identical
        linear query shape at another depth. It shares a measured mean for this
        forecast, never inserts a fictional native observation at this depth.
        """
        self._key(key)
        _number(min_joint_probability, "min_joint_probability", maximum=1)
        _number(min_benefit_ms, "min_benefit_ms")
        _boolean(immediate, "immediate"); _boolean(allow_exploration, "allow_exploration")
        if native_cost_reference is not None:
            self._key(native_cost_reference)
            if (native_cost_reference.context != key.context
                    or native_cost_reference.source != key.source
                    or native_cost_reference.history != key.history
                    or native_cost_reference.depth == key.depth):
                raise ValueError("native cost reference must match context/source/history and differ only in depth")
        if immediate:
            return Decision("skip", "immediate_access_no_lead", None)
        estimate = self.estimate(key)
        joint = estimate.joint
        native, speculative = estimate.native_miss_ms, estimate.speculative_ms
        cost_basis = "target" if native.mean is not None else "unavailable"
        used_reference = None
        if native.samples < self.min_samples and native_cost_reference is not None:
            reference_cost = self.estimate(native_cost_reference).native_miss_ms
            if reference_cost.samples >= self.min_samples:
                native = reference_cost
                cost_basis, used_reference = "same_shape_depth_reference", native_cost_reference
        benefit = None
        if native.mean is not None and speculative.mean is not None:
            benefit = joint.lower * native.mean - speculative.mean
        if joint.samples < self.min_samples:
            reason = "unknown_or_insufficient_joint_evidence"
        elif joint.upper < min_joint_probability:
            reason = "low_joint_demand_service_probability"
        elif joint.lower < min_joint_probability:
            reason = "uncertain_joint_demand_service_probability"
        elif min(native.samples, speculative.samples) < self.min_samples:
            reason = "unknown_or_insufficient_cost_evidence"
        elif benefit <= min_benefit_ms:
            reason = "nonpositive_expected_benefit"
        else:
            return Decision("admit", "joint_probability_and_cost", joint.probability, benefit,
                            cost_basis, used_reference)
        return self._explore_or(reason, joint.probability, benefit, allow_exploration,
                                refresh_fraction=self._refresh_fraction(joint, min_joint_probability),
                                cost_basis=cost_basis, cost_reference=used_reference)

    def observe_pair(self, left, right, observation):
        self._key(left); self._key(right)
        if left == right or left.context != right.context:
            raise ValueError("pair requires distinct targets in the same reusable context")
        if type(observation) is not PairObservation:
            raise ValueError("observation must be PairObservation")
        with self._lock:
            self._append(self._pairs, self._pair_estimates, (left, right), observation, self.max_pairs)

    def estimate_pair(self, left, right):
        self._key(left); self._key(right)
        with self._lock:
            key = (left, right)
            rows = self._pairs.get(key)
            if rows is None:
                return self._empty_pair_estimate
            self._pairs.move_to_end(key)
            if key not in self._pair_estimates:
                self._pair_estimates[key] = self._compute_pair(tuple(rows))
            return self._pair_estimates[key]

    def _compute_pair(self, rows):
        both, conditional, merged, harm, savings, native = [], [], [], [], [], []
        separate, separate_early, merged_early, separate_cost, merged_cost = [], [], [], [], []
        def joint_pair(a, b):
            if a is False or b is False:
                return False
            return True if a is True and b is True else None
        for row in rows:
            a, b = row.left, row.right
            if a.needed is not None and b.needed is not None:
                both.append(a.needed and b.needed)
            if a.needed is True and b.needed is not None:
                conditional.append(b.needed)
            action = row.effective_action
            if action in ("separate", "paired"):
                separate.append(joint_pair(a.joint, b.joint))
                separate_early.append(a.joint)
            if action == "merged":
                merged.append(joint_pair(a.joint, b.joint))
                merged_early.append(a.joint)
            if row.merged_left is not None:
                ma, mb = row.merged_left.joint, row.merged_right.joint
                merged.append(joint_pair(ma, mb))
                merged_early.append(ma)
                if a.joint is not None and ma is not None:
                    harm.append(a.joint is True and ma is False)
            if row.separate_cost_ms is not None and row.merged_cost_ms is not None:
                savings.append(row.separate_cost_ms-row.merged_cost_ms)
            if row.separate_cost_ms is not None:
                separate_cost.append(row.separate_cost_ms)
            if row.merged_cost_ms is not None:
                merged_cost.append(row.merged_cost_ms)
            if a.native_miss_ms is not None:
                native.append(a.native_miss_ms)
        return PairEstimate(self._beta(both), self._beta(conditional), self._beta(merged),
                            self._beta(harm), _timing(savings), _timing(native), len(rows),
                            self._beta(separate), self._beta(separate_early), self._beta(merged_early),
                            _timing(separate_cost), _timing(merged_cost))

    def decide_merge(self, left, right, *, min_joint_probability=0.5,
                     max_early_delay_probability=0.1, min_benefit_ms=0.0,
                     allow_exploration=True, immediate=False):
        """Fusion forecast from paired or action-conditioned actual evidence.

        It selects no SQL plan and changes no semantics. Unknown merged results
        use bounded exploration of caller-certified fusion. Observational action
        comparison is a forecast, not causal/counterfactual proof.
        """
        _number(min_joint_probability, "min_joint_probability", maximum=1)
        _number(max_early_delay_probability, "max_early_delay_probability", maximum=1)
        _number(min_benefit_ms, "min_benefit_ms")
        _boolean(allow_exploration, "allow_exploration"); _boolean(immediate, "immediate")
        if immediate:
            self._key(left); self._key(right)
            return Decision("skip", "immediate_access_no_lead", None)
        e = self.estimate_pair(left, right)
        # Only ACTUAL merged-action evidence can slow fusion exploration.
        # A separate-plan early miss is not a counterfactual merged failure.
        refresh = self._refresh_fraction(e.merged_joint, min_joint_probability)
        paired = min(e.merged_joint.samples, e.early_delay_harm.samples,
                     e.cost_saving_ms.samples, e.early_native_miss_ms.samples) >= self.min_samples
        observed = min(e.merged_joint.samples, e.separate_early_service.samples,
                       e.merged_early_service.samples, e.separate_cost_ms.samples,
                       e.merged_cost_ms.samples, e.early_native_miss_ms.samples) >= self.min_samples
        if paired:
            risk = e.early_delay_harm.upper
            saving = e.cost_saving_ms.mean
        elif observed:
            risk = max(0.0, e.separate_early_service.upper-e.merged_early_service.lower)
            saving = e.separate_cost_ms.mean-e.merged_cost_ms.mean
        else:
            return self._explore_or("unknown_or_insufficient_fusion_evidence", e.merged_joint.probability,
                                    None, allow_exploration, refresh_fraction=refresh)
        benefit = saving - risk * e.early_native_miss_ms.mean
        if risk > max_early_delay_probability:
            reason = "early_target_delay_risk"
        elif e.merged_joint.lower < min_joint_probability:
            reason = "low_or_uncertain_merged_joint_probability"
        elif benefit <= min_benefit_ms:
            reason = "nonpositive_expected_fusion_benefit"
        else:
            return Decision("admit", "paired_fusion_benefit" if paired else "observational_fusion_benefit",
                            e.merged_joint.probability, benefit)
        return self._explore_or(reason, e.merged_joint.probability, benefit, allow_exploration,
                                refresh_fraction=refresh)

    def stats(self):
        """Noncreating bounded model inventory, without observations/provenance."""
        with self._lock:
            return dict(target_keys=len(self._targets), pair_keys=len(self._pairs),
                        window=self.window, exploration_tick=self._exploration_tick)
