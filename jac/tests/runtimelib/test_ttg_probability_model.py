"""Pure online-label, bounded-learning and cost/fusion tests; no Jac/DB import."""

import importlib.util
from pathlib import Path
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
from threading import Event
import unittest
from unittest.mock import patch


_PATH = Path(__file__).resolve().parents[2] / "jaclang/runtime/ttg_probability_model.py"
_SPEC = importlib.util.spec_from_file_location("_ttg_probability_model_tests", _PATH)
_MODULE = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _MODULE
_SPEC.loader.exec_module(_MODULE)
TargetKey = _MODULE.TargetKey
TargetObservation = _MODULE.TargetObservation
PairObservation = _MODULE.PairObservation
ProbabilityModel = _MODULE.ProbabilityModel


def service(timely=True, **kwargs):
    fields = dict(needed=True, executed=True, covered=True, timely=timely,
                  lead_ms=10.0, ready_ms=2.0 if timely else 12.0,
                  native_miss_ms=10.0, speculative_ms=1.0)
    fields.update(kwargs)
    return TargetObservation(**fields)


class ProbabilityModelTests(unittest.TestCase):
    def setUp(self):
        self.key = TargetKey("recipe:actor-role", "ability:region:target", ("entry",), 1)
        self.other = TargetKey(self.key.context, "later-target", self.key.history, 2)

    def test_cold_is_unknown_and_does_not_create_a_bucket(self):
        model = ProbabilityModel()
        estimate = model.estimate(self.key)
        self.assertIsNone(estimate.joint.probability)
        self.assertEqual((estimate.joint.lower, estimate.joint.upper), (0, 1))
        decision = model.decide(self.key, allow_exploration=False)
        self.assertFalse(decision.admitted)
        self.assertEqual(model.stats()["target_keys"], 0)

    def test_immediate_target_never_explores_but_later_target_can_admit(self):
        model = ProbabilityModel(exploration_interval=1)
        for _ in range(128):
            model.observe(self.key, service())
            model.observe(self.other, service())
        self.assertEqual(model.decide(self.key, immediate=True).reason, "immediate_access_no_lead")
        self.assertFalse(model.decide(self.key, immediate=True).admitted)
        later = model.decide(self.other)
        self.assertEqual(later.action, "admit")
        self.assertGreater(later.expected_benefit_ms, 0)

    def test_joint_not_product_of_independent_need_and_ready(self):
        model = ProbabilityModel()
        for _ in range(64):
            model.observe(self.key, service(False))
            # Fast action in a no-demand scope cannot be paired with other demand.
            model.observe(self.key, TargetObservation(False, scope_complete=True,
                          executed=True, covered=True, ready_ms=1, speculative_ms=1))
        e = model.estimate(self.key)
        self.assertEqual(e.need.successes, 64)
        self.assertEqual(e.joint.successes, 0)
        self.assertEqual(e.joint.samples, 128)
        self.assertLess(e.joint.upper, .1)

    def test_censored_cancelled_or_unexecuted_does_not_become_failure(self):
        model = ProbabilityModel()
        model.observe(self.key, TargetObservation(None))
        model.observe(self.key, TargetObservation(True, native_miss_ms=3))
        e = model.estimate(self.key)
        self.assertEqual(e.need.samples, 1)
        self.assertEqual(e.joint.samples, 0)
        self.assertEqual(e.censored_joint, 2)
        self.assertEqual(e.ready_ms.samples, 0)
        self.assertEqual(e.native_miss_ms.mean, 3)

    def test_pending_or_guard_declined_at_access_is_known_service_negative(self):
        for covered in (None, False, True):
            model = ProbabilityModel()
            model.observe(self.key, TargetObservation(True, executed=True,
                          covered=covered, timely=False, lead_ms=1))
            e = model.estimate(self.key)
            self.assertEqual((e.joint.samples, e.joint.successes), (1, 0))
            self.assertEqual(e.ready_ms.samples, 0)

    def test_paired_clocks_and_positive_service_require_valid_coverage(self):
        self.assertTrue(TargetObservation(True, executed=True, covered=True,
                        lead_ms=5, ready_ms=4).joint)
        self.assertFalse(TargetObservation(True, executed=True, covered=True,
                         lead_ms=5, ready_ms=5).joint)
        for kwargs in (dict(needed=False), dict(needed=None, lead_ms=1),
                       dict(needed=True, timely=False),
                       dict(needed=True, executed=True, timely=True),
                       dict(needed=True, executed=True, covered=False, ready_ms=1),
                       dict(needed=True, speculative_ms=0),
                       dict(needed=True, executed=True, covered=True, timely=True,
                            lead_ms=1, ready_ms=3)):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                TargetObservation(**kwargs)

    def test_complete_absence_is_negative_but_no_ready_latency_is_inferred(self):
        model = ProbabilityModel()
        model.observe(self.key, TargetObservation(False, scope_complete=True))
        e = model.estimate(self.key)
        self.assertEqual((e.need.successes, e.joint.successes), (0, 0))
        self.assertEqual(e.joint.samples, 1)
        self.assertEqual(e.ready_ms.samples, 0)

    def test_exact_conditional_history_depth_source_and_context_not_pooled(self):
        model = ProbabilityModel()
        keys = [self.key, TargetKey(self.key.context, self.key.source, ("pruned",), 1),
                TargetKey(self.key.context, self.key.source, self.key.history, 2),
                TargetKey("different-role", self.key.source, self.key.history, 1), self.other]
        for key, label in zip(keys, (True, False, False, False, False)):
            for _ in range(32):
                model.observe(key, service() if label else TargetObservation(False, scope_complete=True))
        self.assertEqual(model.estimate(self.key).joint.successes, 32)
        for key in keys[1:]:
            self.assertEqual(model.estimate(key).joint.successes, 0)

    def test_rolling_history_forgets_old_regime_and_memory_is_bounded(self):
        model = ProbabilityModel(window=4, min_samples=2, max_keys=2, max_pairs=1,
                                 exploration_interval=1)
        for _ in range(4):
            model.observe(self.key, service())
        for _ in range(4):
            model.observe(self.key, TargetObservation(False, scope_complete=True))
        self.assertEqual((model.estimate(self.key).joint.samples,
                          model.estimate(self.key).joint.successes), (4, 0))
        for i in range(4):
            model.observe(TargetKey("ctx", str(i)), TargetObservation(None))
        self.assertEqual(model.stats()["target_keys"], 2)
        self.assertEqual(model.estimate(self.key).joint.samples, 0)
        pair = PairObservation(service(), service())
        for i in range(4):
            model.observe_pair(TargetKey("ctx", "left"+str(i)), TargetKey("ctx", "right"), pair)
        self.assertEqual(model.stats()["pair_keys"], 1)

    def test_exploration_is_global_bounded_and_shared_with_fusion(self):
        model = ProbabilityModel(exploration_interval=4, seed=123)
        actions = []
        for i in range(12):
            actions.append((model.decide_merge(self.key, self.other) if i % 2 else
                            model.decide(TargetKey("ctx", str(i)))).action)
        for start in range(0, 12, 4):
            self.assertEqual(actions[start:start+4].count("explore"), 1)
        for _ in range(10):
            self.assertEqual(model.decide(self.key, immediate=True).action, "skip")
        self.assertEqual(model.stats()["exploration_tick"], 0)

    def test_random_block_offsets_do_not_starve_fixed_target_positions(self):
        for count in (3, 16, 32):
            model = ProbabilityModel(seed=20261202)
            keys = [TargetKey("schedule", str(i)) for i in range(count)]
            probed = set()
            for index in range(32 * count * 32):
                key = keys[index % count]
                if model.decide(key).action == "explore":
                    probed.add(key)
            self.assertEqual(probed, set(keys))
        a, b = ProbabilityModel(seed=77), ProbabilityModel(seed=77)
        self.assertEqual([a.decide(self.key).action for _ in range(128)],
                         [b.decide(self.key).action for _ in range(128)])

    def test_joint_probability_without_cost_cannot_admit_except_probe(self):
        model = ProbabilityModel()
        for _ in range(128):
            model.observe(self.key, service(native_miss_ms=None, speculative_ms=None))
        self.assertEqual(model.decide(self.key, allow_exploration=False).reason,
                         "unknown_or_insufficient_cost_evidence")

    def test_high_probability_expensive_speculation_is_rejected(self):
        model = ProbabilityModel()
        for _ in range(128):
            model.observe(self.key, service(speculative_ms=20))
        decision = model.decide(self.key, allow_exploration=False)
        self.assertEqual(decision.reason, "nonpositive_expected_benefit")
        self.assertLess(decision.expected_benefit_ms, 0)

    def test_pair_conditional_denominator_includes_no_demand_trials(self):
        model = ProbabilityModel()
        absent = TargetObservation(False, scope_complete=True)
        for _ in range(16):
            model.observe_pair(self.key, self.other, PairObservation(service(), absent))
            model.observe_pair(self.key, self.other, PairObservation(absent, service()))
        e = model.estimate_pair(self.key, self.other)
        self.assertEqual((e.co_demand.samples, e.co_demand.successes), (32, 0))
        self.assertEqual((e.right_given_left.samples, e.right_given_left.successes), (16, 0))
        self.assertEqual(e.merged_joint.samples, 0)
        with self.assertRaises(ValueError):
            PairObservation(service(), service(), both_eligible=False)

    def test_actual_action_only_fusion_bootstraps_and_learns(self):
        model = ProbabilityModel()
        for _ in range(64):
            model.observe_pair(self.key, self.other, PairObservation(service(), service(),
                               separate_cost_ms=5, action="separate"))
            model.observe_pair(self.key, self.other, PairObservation(service(), service(),
                               merged_cost_ms=1, action="merged"))
        e = model.estimate_pair(self.key, self.other)
        self.assertEqual(e.early_delay_harm.samples, 0)  # no paired counterfactual fabricated
        self.assertEqual(e.separate_cost_ms.samples, 64)
        self.assertEqual(e.merged_cost_ms.samples, 64)
        decision = model.decide_merge(self.key, self.other, allow_exploration=False)
        self.assertEqual(decision.action, "admit")
        self.assertEqual(decision.reason, "observational_fusion_benefit")

    def test_paired_fusion_penalizes_delaying_early_target(self):
        model = ProbabilityModel()
        for _ in range(128):
            model.observe_pair(self.key, self.other, PairObservation(
                service(), service(), merged_left=service(False), merged_right=service(),
                separate_cost_ms=5, merged_cost_ms=1, action="paired"))
        e = model.estimate_pair(self.key, self.other)
        self.assertEqual(e.early_delay_harm.successes, 128)
        self.assertEqual(model.decide_merge(self.key, self.other, allow_exploration=False).reason,
                         "early_target_delay_risk")

    def test_observed_action_comparison_retains_early_target_loss(self):
        model = ProbabilityModel()
        for _ in range(64):
            model.observe_pair(self.key, self.other, PairObservation(service(), service(),
                               separate_cost_ms=5, action="separate"))
            model.observe_pair(self.key, self.other, PairObservation(service(False), service(),
                               merged_cost_ms=1, action="merged"))
        self.assertEqual(model.decide_merge(self.key, self.other, allow_exploration=False).reason,
                         "early_target_delay_risk")

    def test_budgeted_exploration_never_reports_unknown_as_probability_one(self):
        model = ProbabilityModel(exploration_interval=1)
        decision = model.decide_merge(self.key, self.other)
        self.assertEqual(decision.action, "explore")
        self.assertIsNone(decision.probability)
        self.assertIsNone(decision.expected_benefit_ms)

    def test_default_cold_probes_survive_censored_training_and_can_admit(self):
        model = ProbabilityModel()
        probes = 0
        for _ in range(16 * 32):
            decision = model.decide(self.key)
            if decision.action == "explore":
                probes += 1
                model.observe(self.key, service())
            else:
                model.observe(self.key, TargetObservation(True, native_miss_ms=10))
        self.assertEqual(probes, 16)
        self.assertEqual(model.estimate(self.key).joint.samples, 16)
        self.assertEqual(model.decide(self.key, allow_exploration=False).action, "admit")
        # A changed regime eventually replaces even successful probes.
        for _ in range(model.window):
            model.observe(self.key, TargetObservation(None))
        self.assertEqual(model.estimate(self.key).joint.samples, 0)
        self.assertEqual(model.estimate(self.key).censored_joint, model.window)

    def test_action_schema_does_not_invent_other_plan_measurements(self):
        for kwargs in (dict(action="merged", separate_cost_ms=2),
                       dict(action="separate", merged_cost_ms=2),
                       dict(action="paired"), dict(action="bad")):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                PairObservation(service(), service(), **kwargs)
        self.assertEqual(ProbabilityModel().decide_merge(self.key, self.other, immediate=True).action, "skip")

    def test_invalid_nonfinite_and_unbounded_inputs_fail_without_state_change(self):
        for value in (float("nan"), float("inf"), -1, True, "5"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                TargetObservation(True, lead_ms=value)
        for kwargs in (dict(window=0), dict(window=4097), dict(min_samples=129),
                       dict(confidence=True), dict(confidence=1), dict(exploration_interval=0)):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                ProbabilityModel(**kwargs)
        with self.assertRaises(ValueError):
            ProbabilityModel(exploration_interval=4096)
        for args in (("ctx", "source", ["history"]), ("ctx", "source", ("x",)*33),
                     ("ctx", "source", (), -1), ("ctx", "source", (), True)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                TargetKey(*args)

    def test_concurrent_updates_are_bounded_and_counts_exact(self):
        model = ProbabilityModel(window=256)
        def update(_):
            model.observe(self.key, service())
            model.observe_pair(self.key, self.other, PairObservation(service(), service()))
            model.estimate(self.key)
        with ThreadPoolExecutor(max_workers=4) as executor:
            list(executor.map(update, range(200)))
        self.assertEqual(model.estimate(self.key).joint.samples, 200)
        self.assertEqual(model.estimate_pair(self.key, self.other).co_demand.samples, 200)

    def test_cached_target_equals_fresh_math_and_invalidates_on_every_observation(self):
        model = ProbabilityModel(seed=42)
        rows = [service(), service(False), TargetObservation(False, scope_complete=True),
                TargetObservation(None), TargetObservation(True, native_miss_ms=4),
                TargetObservation(True, executed=True, timely=False)]
        for index in range(40):
            model.observe(self.key, rows[index % len(rows)])
            expected = model._compute_target(tuple(model._targets[self.key]))
            estimate = model.estimate(self.key)
            self.assertEqual(estimate, expected)
            self.assertIs(model.estimate(self.key), estimate)
        with self.assertRaises(FrozenInstanceError):
            estimate.joint.samples = 1000

    def test_cached_pair_equals_fresh_math_and_invalidates_independently(self):
        model = ProbabilityModel(seed=42)
        samples = [PairObservation(service(), service(), action="separate", separate_cost_ms=5),
                   PairObservation(service(False), service(), action="merged", merged_cost_ms=2),
                   PairObservation(service(), service(), merged_left=service(), merged_right=service(),
                                   separate_cost_ms=5, merged_cost_ms=1, action="paired"),
                   PairObservation(TargetObservation(None), TargetObservation(None))]
        model.observe(self.key, service())
        target = model.estimate(self.key)
        for index in range(20):
            model.observe_pair(self.key, self.other, samples[index % len(samples)])
            expected = model._compute_pair(tuple(model._pairs[self.key, self.other]))
            estimate = model.estimate_pair(self.key, self.other)
            self.assertEqual(estimate, expected)
            self.assertIs(model.estimate_pair(self.key, self.other), estimate)
            self.assertIs(model.estimate(self.key), target)
        model.observe(self.key, service(False))
        self.assertIs(model.estimate_pair(self.key, self.other), estimate)

    def test_repeated_estimates_compute_once_not_once_per_decision_or_depth_read(self):
        model = ProbabilityModel(seed=42)
        model.observe(self.key, service())
        model.observe_pair(self.key, self.other, PairObservation(service(), service()))
        with patch.object(model, "_compute_target", wraps=model._compute_target) as target_math, \
             patch.object(model, "_compute_pair", wraps=model._compute_pair) as pair_math:
            for _ in range(100):
                model.estimate(self.key)
                model.estimate_pair(self.key, self.other)
                model.decide(self.key, allow_exploration=False)
                model.decide_merge(self.key, self.other, allow_exploration=False)
            self.assertEqual(target_math.call_count, 1)
            self.assertEqual(pair_math.call_count, 1)
            model.observe(self.key, service())
            model.estimate(self.key)
            self.assertEqual(target_math.call_count, 2)

    def test_unknown_estimates_do_not_create_unbounded_cache_and_eviction_removes_cache(self):
        model = ProbabilityModel(max_keys=2, max_pairs=1, seed=42)
        empty = model.estimate(self.key)
        for i in range(100):
            self.assertIs(model.estimate(TargetKey("unknown", str(i))), empty)
        self.assertEqual(len(model._target_estimates), 0)
        self.assertEqual(model.stats()["target_keys"], 0)
        model.observe(self.key, service()); model.estimate(self.key)
        model.observe(self.other, service()); model.estimate(self.other)
        last = TargetKey(self.key.context, "last")
        model.observe(last, service())
        self.assertNotIn(self.key, model._target_estimates)
        self.assertIs(model.estimate(self.key), empty)
        self.assertLessEqual(len(model._target_estimates), 2)
        model.observe_pair(self.key, self.other, PairObservation(service(), service()))
        model.estimate_pair(self.key, self.other)
        model.observe_pair(self.other, last, PairObservation(service(), service()))
        self.assertNotIn((self.key, self.other), model._pair_estimates)
        self.assertEqual(len(model._pair_estimates), 0)

    def test_cached_estimate_commit_cannot_race_observation_invalidation(self):
        model = ProbabilityModel(seed=42)
        model.observe(self.key, service())
        entered, release = Event(), Event()
        original = model._compute_target
        def slow(rows):
            entered.set()
            if not release.wait(3):
                raise AssertionError("unit-test synchronization timed out")
            return original(rows)
        with ThreadPoolExecutor(max_workers=2) as pool:
            with patch.object(model, "_compute_target", side_effect=slow):
                first = pool.submit(model.estimate, self.key)
                self.assertTrue(entered.wait(3))
                update = pool.submit(model.observe, self.key, service(False))
                release.set()
                self.assertEqual(first.result(timeout=3).joint.samples, 1)
                update.result(timeout=3)
        self.assertEqual(model.estimate(self.key).joint.samples, 2)
        self.assertEqual(model.estimate(self.key).joint.successes, 1)

    def test_confident_bad_target_refresh_is_slower_but_within_global_budget(self):
        model = ProbabilityModel(window=64, min_samples=8, confidence=.9,
                                 exploration_interval=2, seed=42)
        for _ in range(64):
            model.observe(self.key, service(False))
        decisions = [model.decide(self.key) for _ in range(1024)]
        probes = [d for d in decisions if d.action == "explore"]
        self.assertGreater(len(probes), 0)
        self.assertLess(len(probes), 128)  # fast cold budget would allow 512
        self.assertTrue(all(d.reason.startswith("bounded_refresh:") for d in probes))
        for start in range(0, len(decisions), 2):
            self.assertLessEqual(sum(d.admitted for d in decisions[start:start+2]), 1)
        floor = ProbabilityModel(window=4096, min_samples=8, exploration_interval=2)
        for _ in range(4096):
            floor.observe(self.key, service(False))
        self.assertEqual(floor._refresh_fraction(floor.estimate(self.key).joint, .5), 1/16)

    def test_gradually_improving_service_relearns_without_lowering_thresholds(self):
        model = ProbabilityModel(window=64, min_samples=8, confidence=.9,
                                 exploration_interval=2, seed=42)
        for _ in range(64):
            model.observe(self.key, service(False))
        actions = []
        for index in range(640):
            decision = model.decide(self.key)
            actions.append(decision.action)
            if decision.admitted:
                # Exogenous synthetic regime changes gradually, independently
                # of the policy. No label is invented for unexecuted actions.
                timely = index % 10 < min(10, index // 32)
                model.observe(self.key, service(timely))
            else:
                model.observe(self.key, TargetObservation(True, native_miss_ms=10))
        self.assertIn("admit", actions[-128:])
        self.assertEqual(model.decide(self.key, allow_exploration=False).action, "admit")
        self.assertGreaterEqual(model.estimate(self.key).joint.lower, .5)
        for _ in range(model.window):
            model.observe(self.key, TargetObservation(None))
        self.assertEqual(model._refresh_fraction(model.estimate(self.key).joint, .5), 1)

    def test_fusion_refresh_uses_only_actual_merged_joint_not_separate_failure(self):
        model = ProbabilityModel(window=64, min_samples=8, confidence=.9,
                                 exploration_interval=2, seed=42)
        for _ in range(64):
            model.observe_pair(self.key, self.other, PairObservation(service(False), service(),
                               separate_cost_ms=5, action="separate"))
        # No merged evidence: separate failure cannot throttle a possible merge.
        self.assertEqual(sum(model.decide_merge(self.key, self.other).admitted for _ in range(64)), 32)
        for _ in range(64):
            model.observe_pair(self.key, self.other, PairObservation(service(False), service(),
                               merged_cost_ms=2, action="merged"))
        probes = sum(model.decide_merge(self.key, self.other).admitted for _ in range(1024))
        self.assertGreater(probes, 0)
        self.assertLess(probes, 128)

    def test_same_shape_depth_reference_is_opt_in_labelled_and_not_observation(self):
        base, deep = self.key, TargetKey(self.key.context, self.key.source, self.key.history, 5)
        model = ProbabilityModel(seed=42)
        for _ in range(128):
            model.observe(base, TargetObservation(True, native_miss_ms=10))
            model.observe(deep, service(native_miss_ms=None))
        self.assertEqual(model.decide(deep, allow_exploration=False).reason,
                         "unknown_or_insufficient_cost_evidence")
        decision = model.decide(deep, native_cost_reference=base, allow_exploration=False)
        self.assertEqual(decision.action, "admit")
        self.assertEqual(decision.cost_basis, "same_shape_depth_reference")
        self.assertEqual(decision.cost_reference, base)
        self.assertGreater(decision.expected_benefit_ms, 0)
        self.assertEqual(model.estimate(deep).native_miss_ms.samples, 0)
        self.assertTrue(all(r.native_miss_ms is None for r in model._targets[deep]))
        for _ in range(model.window):
            model.observe(base, TargetObservation(True, native_miss_ms=.1))
        self.assertEqual(model.decide(deep, native_cost_reference=base,
                                     allow_exploration=False).reason, "nonpositive_expected_benefit")

    def test_cost_reference_validation_and_own_measurement_precedence(self):
        deep = TargetKey(self.key.context, self.key.source, self.key.history, 3)
        model = ProbabilityModel(seed=42)
        for invalid in (deep, self.other, TargetKey("other", deep.source, deep.history, 0),
                        TargetKey(deep.context, deep.source, ("different",), 0), "not-a-key"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                model.decide(deep, native_cost_reference=invalid)
        for _ in range(128):
            model.observe(self.key, TargetObservation(True, native_miss_ms=100))
            model.observe(deep, service(native_miss_ms=3))
        decision = model.decide(deep, native_cost_reference=self.key, allow_exploration=False)
        self.assertEqual(decision.cost_basis, "target")
        self.assertIsNone(decision.cost_reference)
        self.assertLess(decision.expected_benefit_ms, 3)

    def test_decision_cost_metadata_defaults_preserve_existing_constructor(self):
        decision = _MODULE.Decision("skip", "unknown", None)
        self.assertEqual(decision.cost_basis, "unavailable")
        self.assertIsNone(decision.cost_reference)

    def test_need_accessor_exact_equality_across_known_censored_and_expiring_rows(self):
        model = ProbabilityModel(window=8, min_samples=2, exploration_interval=1, seed=42)
        history = []
        for index in range(80):
            label = (True, None, False, None, None)[index % 5]
            model.observe(self.key, TargetObservation(label, scope_complete=label is False))
            history.append(label)
            kept = history[-model.window:]
            estimate = model.estimate_need(self.key)
            self.assertEqual(estimate, model.estimate(self.key).need)
            self.assertEqual(estimate.samples, sum(v is not None for v in kept))
            self.assertEqual(estimate.successes, sum(v is True for v in kept))
        for _ in range(model.window):
            model.observe(self.key, TargetObservation(None))
        self.assertEqual(model.estimate_need(self.key), model.estimate(self.key).need)
        self.assertEqual(model.estimate_need(self.key).samples, 0)

    def test_need_accessor_eviction_reinsert_and_lru_match_full_estimate(self):
        model = ProbabilityModel(max_keys=2, seed=42)
        model.observe(self.key, TargetObservation(True))
        model.observe(self.other, TargetObservation(False, scope_complete=True))
        model.estimate_need(self.key)  # same LRU touch as full estimate
        last = TargetKey(self.key.context, "last")
        model.observe(last, TargetObservation(None))
        self.assertNotIn(self.other, model._need_totals)
        self.assertEqual(len(model._need_totals), 2)
        self.assertEqual(model.estimate_need(self.other), model.estimate(self.other).need)
        self.assertEqual(model.estimate_need(self.other).samples, 0)
        model.observe(self.other, TargetObservation(True))
        self.assertEqual(model.estimate_need(self.other).samples, 1)
        self.assertEqual(model.estimate_need(self.other).successes, 1)
        self.assertEqual(model.estimate_need(self.other), model.estimate(self.other).need)

    def test_need_accessor_never_scans_rows_or_computes_timing_summaries(self):
        model = ProbabilityModel(seed=42)
        for _ in range(128):
            model.observe(self.key, service())
        with patch.object(model, "estimate", side_effect=AssertionError("full estimate")), \
             patch.object(model, "_compute_target", side_effect=AssertionError("target scan")), \
             patch.object(model, "_beta", side_effect=AssertionError("label scan")), \
             patch.object(_MODULE, "_timing", side_effect=AssertionError("timing arrays")):
            for _ in range(1000):
                self.assertEqual(model.estimate_need(self.key).successes, 128)
            self.assertIsNone(model.estimate_need(self.other).probability)
        self.assertEqual(model.stats()["target_keys"], 1)

    def test_need_totals_remain_exact_during_concurrent_expiration_and_reads(self):
        model = ProbabilityModel(window=32, min_samples=4, exploration_interval=2, seed=42)
        def update(index):
            label = (True, False, None)[index % 3]
            model.observe(self.key, TargetObservation(label, scope_complete=label is False))
            # Compare one atomic state; separate unlocked reads could properly
            # observe different moments of a concurrently changing ledger.
            with model._lock:
                self.assertEqual(model.estimate_need(self.key), model.estimate(self.key).need)
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(update, range(400)))
        self.assertEqual(model.estimate_need(self.key), model.estimate(self.key).need)
        self.assertLessEqual(model.estimate_need(self.key).samples, model.window)

    def test_need_accessor_rejects_nonkeys_without_creating_state(self):
        model = ProbabilityModel(seed=42)
        for invalid in (None, (), "source", object()):
            with self.assertRaises(ValueError):
                model.estimate_need(invalid)
        self.assertEqual(model._need_totals, {})


if __name__ == "__main__":
    unittest.main()
