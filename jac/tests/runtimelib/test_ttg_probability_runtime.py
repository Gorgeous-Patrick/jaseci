"""Pure owner-ledger contracts; isolated package stubs avoid Jac compilation.

These tests validate observation identity and censoring, not native SQL behavior
or performance. The clock is deterministic and never sleeps.
"""
import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch


_RUNTIME = Path(__file__).resolve().parents[2] / "jaclang/runtime"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# Save/restore real packages so discovery with other tests is not contaminated.
_NAMES = ("jaclang", "jaclang.runtime", "jaclang.runtime.ttg_probability_model")
_SAVED = {name: sys.modules.get(name) for name in _NAMES}
try:
    for _name in _NAMES[:2]:
        sys.modules[_name] = ModuleType(_name)
    M = _load("_ttg_ledger_model_tests", _RUNTIME / "ttg_probability_model.py")
    sys.modules[_NAMES[2]] = M
    R = _load("_ttg_ledger_runtime_tests", _RUNTIME / "ttg_probability_runtime.py")
finally:
    for _name, _prior in _SAVED.items():
        if _prior is None:
            sys.modules.pop(_name, None)
        else:
            sys.modules[_name] = _prior


class RecordingModel(M.ProbabilityModel):
    """Use real observation validation; deterministic admission isolates ledger."""
    def __init__(self, admit=True, merge=False):
        super().__init__(seed=123)
        self.admit, self.merge = admit, merge
        self.targets, self.pairs = [], []

    def decide(self, key, **kwargs):
        return M.Decision("admit" if self.admit and not kwargs.get("immediate") else "skip", "test", None)

    def decide_merge(self, left, right, **kwargs):
        return M.Decision("admit" if self.merge and not kwargs.get("immediate") else "skip", "test", None)

    def observe(self, key, observation):
        super().observe(key, observation)
        self.targets.append((key, observation))

    def observe_pair(self, left, right, observation):
        super().observe_pair(left, right, observation)
        self.pairs.append((left, right, observation))


class RuntimeLedgerTests(unittest.TestCase):
    def setUp(self):
        self.clock = SimpleNamespace(now=100.0)
        self.timer = patch.object(R, "perf_counter", side_effect=lambda: self.clock.now)
        self.timer.start()
        self.addCleanup(self.timer.stop)
        self.owner = SimpleNamespace(mem=SimpleNamespace(_query_cache=object()))

    def test_useful_later_pair_preempts_earlier_probe(self):
        engine = RecordingModel(admit=False)
        engine.decide_merge = lambda left, right, **kw: (
            M.Decision('explore', 'test_probe', .01, -4)
            if left.source.endswith(':1') else
            M.Decision('admit', 'test_learned', .98, 3))
        profile = R.BackgroundProfile(self.owner, engine=engine)
        program = dict(trigger='entry',
                       demands=[dict(id=i, path=dict(origin='here')) for i in (1, 2, 3)],
                       fusion_pairs=[dict(ids=[1, 2]), dict(ids=[2, 3])])
        _, selected = profile.plan(('source', 'entry', -1), program,
                                   {i: ('shape', i) for i in (1, 2, 3)},
                                   'node', 'root', {}, 'actor')
        self.assertEqual(selected['selected_pair']['ids'], [2, 3])
        self.assertEqual([d['id'] for d in selected['demands']], [2, 3])
        self.assertEqual(profile.stats['admitted'], 2)
        self.assertEqual(profile.stats['skipped'], 1)
        self.assertEqual(profile.stats['probes'], 0)

    def plan(self, admit=True, pair=False, merge=False, origin="node-a", actor="actor-a"):
        engine = RecordingModel(admit, merge)
        profile = R.BackgroundProfile(self.owner, engine=engine)
        demands = [dict(id=1, path=dict(origin="here"))]
        if pair:
            demands.append(dict(id=2, path=dict(origin="here")))
        program = dict(demands=demands, trigger="entry")
        if pair:
            program["fusion_pairs"] = [dict(ids=[1, 2])]
        records, selected = profile.plan(("server.Walker:hash", "entry", -1), program,
                                         {1: ("shape-a",), 2: ("shape-b",)},
                                         origin, "root-a", {}, actor)
        job = dict(job_id="job", program=selected, profile_pair=selected["selected_pair"])
        profile.submitted(job, records)
        return profile, engine, records, job

    def result(self, profile, records, job, *, merged=False, elapsed=4, paths=None):
        profile.result(job, dict(profile_merged=merged, profile_worker_ms=elapsed,
                                profile_paths=paths or [(r.demand_id, 0, r.cache_key) for r in records]))

    def observation(self, engine, index=0):
        return engine.targets[index][1]

    def test_skipped_native_demand_trains_need_without_fictional_latency(self):
        profile, engine, records, job = self.plan(admit=False)
        self.clock.now = 100.010
        token = profile.access(records[0].cache_key)
        profile.native(token, 3)
        profile.close(True)
        o = self.observation(engine)
        self.assertTrue(o.needed)
        self.assertFalse(o.executed)
        self.assertIsNone(o.timely)
        self.assertIsNone(o.joint)
        self.assertIsNone(o.ready_ms)
        self.assertIsNone(o.speculative_ms)
        self.assertEqual(o.native_miss_ms, 3)
        self.assertEqual(engine.estimate(records[0].key).need.successes, 1)

    def test_pending_miss_is_certain_negative_without_ready_latency(self):
        profile, engine, records, job = self.plan()
        self.clock.now = 100.001
        token = profile.access(records[0].cache_key)
        profile.native(token, 2)
        profile.close(True)
        o = self.observation(engine)
        self.assertTrue(o.needed and o.executed)
        self.assertIs(o.timely, False)
        self.assertIs(o.joint, False)
        self.assertIsNone(o.ready_ms)

    def test_exact_published_hit_including_empty_result_is_positive(self):
        profile, engine, records, job = self.plan()
        self.result(profile, records, job)
        self.clock.now = 100.002
        profile.published(job, [(records[0].cache_key, ())])
        self.clock.now = 100.003
        token = profile.access(records[0].cache_key)
        profile.hit(token, records[0].cache_key)
        profile.close(True)
        o = self.observation(engine)
        self.assertIs(o.timely, True)
        self.assertIs(o.joint, True)
        self.assertLess(o.ready_ms, o.lead_ms)

    def test_worker_result_alone_is_not_publication_or_hit(self):
        profile, engine, records, job = self.plan()
        self.result(profile, records, job)
        self.clock.now = 100.003
        token = profile.access(records[0].cache_key)
        profile.hit(token, records[0].cache_key)  # native cache hit, no BG provenance
        profile.close(True)
        self.assertIs(self.observation(engine).timely, False)
        self.assertIsNone(self.observation(engine).ready_ms)

    def test_wrong_key_or_actor_does_not_turn_published_candidate_into_service(self):
        for wrong in (("unrelated",), ("ttg_compiled_pairs_v1", ("node-a",), ("shape-a",), "actor-b")):
            with self.subTest(key=wrong):
                profile, engine, records, job = self.plan()
                self.clock.now = 100.001
                profile.published(job, [(records[0].cache_key, ())])
                self.clock.now = 100.002
                token = profile.access(records[0].cache_key)
                profile.hit(token, wrong)
                profile.close(True)
                self.assertIs(self.observation(engine).timely, False)

    def test_epoch_changed_between_access_and_hit_cannot_serve_old_target(self):
        profile, engine, records, job = self.plan()
        self.clock.now = 100.001
        profile.published(job, [(records[0].cache_key, ())])
        self.clock.now = 100.002
        token = profile.access(records[0].cache_key)
        self.owner.mem._query_cache = object()
        profile.hit(token, records[0].cache_key)
        profile.close(True)
        self.assertIs(self.observation(engine).timely, False)

    def test_native_alias_requires_actual_associated_publication(self):
        for publish_alias in (False, True):
            with self.subTest(publish_alias=publish_alias):
                self.clock.now = 100
                profile, engine, records, job = self.plan()
                r = records[0]; alias = ("native", "node-a", "actor-a")
                self.result(profile, records, job, paths=[(1, 0, r.cache_key, alias)])
                self.clock.now = 100.001
                puts = [(r.cache_key, ())] + ([(alias, ())] if publish_alias else [])
                profile.published(job, puts)
                self.clock.now = 100.002
                token = profile.access(r.cache_key)
                profile.hit(token, alias)
                profile.close(True)
                self.assertIs(self.observation(engine).timely, publish_alias)

    def test_late_publication_does_not_rewrite_first_access_service(self):
        profile, engine, records, job = self.plan()
        self.clock.now = 100.001
        token = profile.access(records[0].cache_key)
        profile.native(token, 2)
        self.clock.now = 100.004
        self.result(profile, records, job)
        profile.published(job, [(records[0].cache_key, ())])
        self.clock.now = 100.005
        second = profile.access(records[0].cache_key)
        profile.hit(second, records[0].cache_key)
        profile.close(True)
        o = self.observation(engine)
        self.assertIs(o.timely, False)
        self.assertGreater(o.ready_ms, o.lead_ms)

    def test_exception_censors_absence_but_preserves_observed_demand(self):
        profile, engine, records, job = self.plan(pair=True)
        self.clock.now = 100.001
        profile.access(records[0].cache_key)
        profile.close(False)
        demanded, censored = [o for _, o in engine.targets]
        self.assertIs(demanded.needed, True)
        self.assertIs(demanded.timely, False)
        self.assertIsNone(censored.needed)
        self.assertIsNone(censored.joint)
        self.assertEqual(profile.stats["censored"], 1)

    def test_completed_scope_absence_is_negative(self):
        profile, engine, records, job = self.plan()
        profile.close(True)
        self.assertIs(self.observation(engine).needed, False)
        self.assertIs(self.observation(engine).joint, False)

    def test_depth_only_from_actual_profile_paths_not_visit_counts(self):
        profile, engine, records, job = self.plan()
        depth_key = ("actual-depth-origin", "actor-a")
        self.clock.now = 100.001
        token = profile.access(depth_key)
        profile.native(token, 2)
        self.clock.now = 100.002
        profile.result(job, dict(visited=999, depth=999, profile_worker_ms=6,
                       profile_paths=[(1, 3, depth_key), (1, -1, ("bad",)),
                                      (1, True, ("bool",)), (88, 20, ("unknown-demand",))]))
        self.assertEqual([r.key.depth for r in records], [0, 3])
        self.assertEqual(records[1].cache_key, depth_key)
        self.assertEqual(records[1].native_ms, 2)
        self.assertIs(records[1].timely, False)
        self.assertEqual(sum(r.cost_ms for r in records), 6)
        profile.close(True)
        self.assertIs(engine.targets[1][1].needed, True)

    def test_depth_lookup_in_another_epoch_does_not_become_demand(self):
        profile, engine, records, job = self.plan()
        depth_key = ("depth",)
        self.owner.mem._query_cache = object()
        self.clock.now = 100.001
        profile.access(depth_key)
        self.result(profile, records, job, paths=[(1, 2, depth_key)])
        self.assertIsNone(records[1].demand)
        profile.close(False)
        self.assertIsNone(engine.targets[1][1].needed)

    def test_pair_actual_action_no_unexecuted_counterfactual_cost(self):
        for merged in (False, True):
            with self.subTest(merged=merged):
                profile, engine, records, job = self.plan(pair=True, merge=merged)
                self.clock.now = 100.001
                for r in records:
                    profile.access(r.cache_key)
                self.result(profile, records, job, merged=merged, elapsed=4)
                profile.close(True)
                pair = engine.pairs[0][2]
                self.assertEqual(pair.action, "merged" if merged else "separate")
                self.assertEqual(pair.merged_cost_ms if merged else pair.separate_cost_ms, 4)
                self.assertIsNone(pair.separate_cost_ms if merged else pair.merged_cost_ms)
                self.assertIsNone(pair.merged_left)

    def test_declined_fusion_records_actual_separate_action(self):
        profile, engine, records, job = self.plan(pair=True, merge=True)
        self.result(profile, records, job, merged=False)
        profile.close(True)
        self.assertEqual(engine.pairs[0][2].action, "separate")

    def test_reusable_learning_key_excludes_exact_origin_and_actor(self):
        a, _, ar, _ = self.plan(origin="node-a", actor="actor-a")
        b, _, br, _ = self.plan(origin="node-b", actor="actor-b")
        self.assertEqual(ar[0].key, br[0].key)
        self.assertNotEqual(ar[0].cache_key, br[0].cache_key)

    def test_resolution_cost_clock_only_one_actual_native_miss(self):
        profile, engine, records, job = self.plan()
        self.owner.mem._ttg_background_sql = SimpleNamespace(probability=profile)
        token = R.begin_resolution(self.owner.mem)
        access = profile.access(records[0].cache_key)
        token[2].append(access)
        self.clock.now += .003
        R.end_resolution(token)
        profile.close(True)
        self.assertAlmostEqual(self.observation(engine).native_miss_ms, 3)

    def test_late_first_target_does_not_veto_profitable_later_recurrence(self):
        _, _, initial, _ = self.plan(admit=False)
        base = initial[0].key
        later = R.replace(base, depth=2)
        engine = M.ProbabilityModel(seed=7)
        for _ in range(128):
            engine.observe(base, M.TargetObservation(True, executed=True, covered=True,
                           timely=False, lead_ms=1, ready_ms=2,
                           native_miss_ms=10, speculative_ms=1))
            engine.observe(later, M.TargetObservation(True, executed=True, covered=True,
                           timely=True, lead_ms=20, ready_ms=2,
                           native_miss_ms=10, speculative_ms=1))
        profile = R.BackgroundProfile(self.owner, engine=engine)
        program = dict(trigger="entry", demands=[dict(id=1, path=dict(origin="here"), recurrence=True)])
        records, selected = profile.plan(("server.Walker:hash", "entry", -1), program,
                                         {1: ("shape-a",)}, "node-a", "root-a", {}, "actor-a")
        self.assertEqual([d["id"] for d in selected["demands"]], [1])
        self.assertEqual(profile.stats["probes"], 0)  # later depth did not get 32 probe chances
        self.assertEqual(profile.stats["admitted"], 1)

    def test_high_need_low_early_service_does_not_prune_recursive_frontier(self):
        profile, records = self.chain_plan()
        engine = M.ProbabilityModel(seed=7)
        depth_one = R.replace(records[0].key, depth=1)
        for _ in range(128):
            engine.observe(depth_one, M.TargetObservation(True, executed=True, covered=True,
                           timely=False, lead_ms=1, ready_ms=2,
                           native_miss_ms=10, speculative_ms=1))
            engine.observe(profile._survival_key(records[0].key, 1),
                           M.TargetObservation(True, scope_complete=True))
        profile.engine = engine
        estimate = engine.estimate(depth_one)
        self.assertLess(estimate.joint.upper, .2)
        values = profile.survival(records[0], maximum=2)
        self.assertEqual(values[0], estimate.need.upper)
        self.assertGreater(values[0], .2)
        self.assertEqual(values[1], 1.0)  # unobserved tail is not a fabricated negative

    def chain_plan(self):
        profile = R.BackgroundProfile(self.owner, engine=RecordingModel(admit=False))
        program = dict(trigger='entry', demands=[dict(id=1, path=dict(origin='here'),
                       recurrence=True, linear_profiled={'open': 'certified'})])
        records, _ = profile.plan(('source', 'step', -1), program, {1: ('shape',)},
                                  'A', 'root', {}, 'actor')
        return profile, records

    def test_native_chain_labels_rejected_prefetch_without_worker_rows(self):
        profile, records = self.chain_plan()
        key = records[0].cache_key
        profile.resolved(key, [('B', 'edge-ab')])
        profile.resolved((key[0], ('B',), key[2], key[3]), [('C', 'edge-bc')])
        profile.close(True)
        one = profile.engine.estimate(profile._survival_key(records[0].key, 1))
        two = profile.engine.estimate(profile._survival_key(records[0].key, 2))
        self.assertEqual((one.need.samples, one.need.successes), (1, 1))
        self.assertEqual((two.need.samples, two.need.successes), (1, 0))
        self.assertEqual(one.ready_ms.samples, 0)
        self.assertEqual(one.native_miss_ms.samples, 0)

    def test_completed_no_access_chain_trains_absence_not_fake_empty_cache(self):
        profile, records = self.chain_plan()
        profile.close(True)
        estimate = profile.engine.estimate(profile._survival_key(records[0].key, 1))
        self.assertEqual((estimate.need.samples, estimate.need.successes), (1, 0))
        self.assertEqual(estimate.speculative_ms.samples, 0)

    def test_unlinked_or_ambiguous_chain_cannot_train_negative_depth(self):
        for kind in ('unlinked', 'fanout', 'epoch', 'exception', 'cycle', 'unkeyed', 'partial', 'observer_error'):
            with self.subTest(kind=kind):
                profile, records = self.chain_plan()
                key = records[0].cache_key
                if kind == 'unlinked':
                    profile.resolved((key[0], ('X',), key[2], key[3]), [])
                elif kind == 'fanout':
                    profile.resolved(key, [('B', 'e1'), ('C', 'e2')])
                elif kind == 'epoch':
                    self.owner.mem._query_cache = object()
                elif kind == 'cycle':
                    profile.resolved(key, [('A', 'loop')])
                elif kind == 'unkeyed':
                    profile.resolved(None, [])
                elif kind == 'partial':
                    profile.incomplete_resolution()
                elif kind == 'observer_error':
                    profile.resolved(key, [None])
                    self.assertEqual(profile.stats['errors'], 1)
                profile.close(kind != 'exception')
                estimate = profile.engine.estimate(profile._survival_key(records[0].key, 2))
                self.assertEqual(estimate.need.samples, 0)

    def test_first_origin_survival_is_not_reused_at_other_origins(self):
        profile, records = self.chain_plan()
        r = records[0]
        for _ in range(128):
            profile.engine.observe(profile._survival_key(r.key, 1),
                                   M.TargetObservation(False, scope_complete=True))
        self.assertLess(profile.survival(r, 1)[0], .2)
        other = R.replace(r, cache_key=(r.cache_key[0], ('other',), *r.cache_key[2:]))
        self.assertEqual(profile.survival(other, 1), (1.0,))

    def test_normal_completion_seals_absence_before_commit_epoch_reset(self):
        profile, records = self.chain_plan()
        profile.resolved(records[0].cache_key, [('B', 'edge-ab')])
        profile.seal_native_scope()
        self.owner.mem._query_cache = object()  # Normal post-walk commit.
        profile.close(True)
        estimate = profile.engine.estimate_need(profile._survival_key(records[0].key, 1))
        self.assertEqual((estimate.samples, estimate.successes), (1, 0))

    def test_failed_outer_scope_does_not_consume_sealed_negative(self):
        profile, records = self.chain_plan()
        profile.seal_native_scope()
        self.owner.mem._query_cache = object()
        profile.close(False)
        estimate = profile.engine.estimate_need(profile._survival_key(records[0].key, 1))
        self.assertEqual(estimate.samples, 0)

    def test_invalidation_before_native_completion_remains_censored(self):
        profile, records = self.chain_plan()
        self.owner.mem._query_cache = object()
        profile.seal_native_scope()
        profile.close(True)
        estimate = profile.engine.estimate_need(profile._survival_key(records[0].key, 1))
        self.assertEqual(estimate.samples, 0)

    def test_linear_deep_hits_can_use_labelled_same_shape_native_cost(self):
        _, _, initial, _ = self.plan(admit=False)
        base = initial[0].key
        later = R.replace(base, depth=2)
        engine = M.ProbabilityModel(seed=7)
        for _ in range(128):
            engine.observe(base, M.TargetObservation(True, executed=True,
                           timely=False, native_miss_ms=10, speculative_ms=1))
            engine.observe(later, M.TargetObservation(True, executed=True,
                           covered=True, timely=True, speculative_ms=1))
        decision = engine.decide(later, native_cost_reference=base,
                                 allow_exploration=False)
        self.assertTrue(decision.admitted)
        self.assertEqual(decision.cost_basis, 'same_shape_depth_reference')
        self.assertEqual(engine.estimate(later).native_miss_ms.samples, 0)
        profile = R.BackgroundProfile(self.owner, engine=engine)
        program = dict(trigger='entry', demands=[dict(id=1, path=dict(origin='here'),
                       recurrence=True, linear_profiled={'open': 'certified'})])
        _, selected = profile.plan(('server.Walker:hash', 'entry', -1), program,
                                    {1: ('shape-a',)}, 'node-a', 'root-a', {}, 'actor-a')
        self.assertEqual([d['id'] for d in selected['demands']], [1])
        self.assertEqual(profile.stats['probes'], 0)


if __name__ == "__main__":
    unittest.main()
