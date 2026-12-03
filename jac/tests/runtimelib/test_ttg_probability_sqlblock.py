"""Whole-block policy/feedback contracts with exact keys, no Jac or DB import."""
import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import UUID


DIR = Path(__file__).resolve().parents[2] / "jaclang/runtime"


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, DIR / filename)
    value = importlib.util.module_from_spec(spec); sys.modules[name] = value
    spec.loader.exec_module(value); return value


M = load("_block_policy_model", "ttg_probability_model.py")
S = load("_block_policy_types", "ttg_sqlblock.py")
names = ("jaclang", "jaclang.runtime", "jaclang.runtime.ttg_probability_model")
saved = {name:sys.modules.get(name) for name in names}
try:
    for name in names[:2]: sys.modules[name] = ModuleType(name)
    sys.modules[names[2]] = M
    R = load("_block_policy_runtime", "ttg_probability_runtime.py")
finally:
    for name, value in saved.items():
        if value is None: sys.modules.pop(name, None)
        else: sys.modules[name] = value


class WholeBlockPolicyTests(unittest.TestCase):
    def setUp(self):
        self.clock = SimpleNamespace(now=100.)
        timer = patch.object(R, 'perf_counter', side_effect=lambda:self.clock.now)
        timer.start(); self.addCleanup(timer.stop)
        self.owner = SimpleNamespace(mem=SimpleNamespace(_query_cache=object()))
        self.engine = M.ProbabilityModel(window=64, min_samples=1, confidence=.5,
                                         exploration_interval=1, seed=42)
        self.origin = UUID(int=1)

    def plan(self, count=3, tree=False, shared=False, immediate=False, engine=None, scope='scope'):
        template = S.SQLBlockTemplate('source', 'tree' if tree else 'mixed',
            tuple(S.BlockMember(str(i), 'shared' if tree or shared else 'shape'+str(i)) for i in range(count)),
            'output_tree' if tree else 'finite', 'certificate' if tree else None)
        registry = S.BlockBindings()
        bound = registry.bind(template, self.origin, None, self.owner.mem._query_cache, scope)
        profile = R.BackgroundProfile(self.owner, engine=engine or self.engine)
        program = dict(trigger='Root', demands=[] if tree else [
            dict(id=i, path=dict(origin='here')) for i in range(count)])
        shapes = {i:('shared-shape',) if shared else ('shape'+str(i),) for i in range(count)}
        records, selected = profile.plan_block(('walker', 'entry', -1), program, shapes,
            self.origin, None, {}, None, bound, immediate=immediate,
            tree_shape=('tree-shape',) if tree else None)
        return profile, bound, records, selected, program, shapes

    def submit(self, profile, bound, records, program):
        job = dict(job_id='job', sql_block_instance_id=bound.instance_id, program=program)
        profile.submitted(job, records)
        return job

    def test_finite_three_is_whole_even_when_first_access_is_immediate(self):
        profile, bound, records, selected, _, _ = self.plan(immediate=True)
        self.assertEqual([d['id'] for d in selected['demands']], [0, 1, 2])
        self.assertTrue(selected['block_admitted'])
        self.assertIsNone(selected['selected_pair'])
        self.assertEqual(profile.stats['admitted'], 1)
        self.assertEqual(len(records), 3)
        self.assertEqual(profile.stats['block_policy'][0]['required_member_ids'], ['0','1','2'])

    def test_skip_repeated_plan_does_not_restore_original_demands(self):
        engine = M.ProbabilityModel(seed=7)  # first cold budget position does not probe
        profile, bound, records, selected, original, shapes = self.plan(engine=engine)
        self.assertFalse(selected['block_admitted']); self.assertEqual(selected['demands'], [])
        _, repeated = profile.plan_block(('walker','entry',-1), original, shapes,
            self.origin, None, {}, None, bound)
        self.assertEqual(repeated['demands'], [])
        self.assertFalse(repeated['block_admitted'])
        self.assertEqual(profile.stats['skipped'], 1)

    def test_one_immediate_target_skips_but_empty_tree_program_can_admit(self):
        profile, _, _, program, _, _ = self.plan(count=1, immediate=True)
        self.assertFalse(program['block_admitted'])
        self.assertEqual(profile.stats['probes'], 0)
        _, _, _, tree, _, _ = self.plan(count=2, tree=True, scope='tree')
        self.assertTrue(tree['block_admitted'])
        self.assertEqual(tree['demands'], [])

    def test_actual_shape_aliases_are_one_unit_and_record_all_member_ids(self):
        profile, bound, records, program, _, _ = self.plan(count=2, shared=True)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].member_ids, ('0','1'))
        job = self.submit(profile, bound, records, program)
        native = ('native', 'same')
        profile.result(job, dict(profile_worker_ms=12, profile_paths=[
            (0, 0, records[0].cache_key, native), (1, 0, records[0].cache_key, native)]))
        self.clock.now = 100.001
        token = profile.access(records[0].cache_key); profile.native(token, 7)
        profile.access(records[0].cache_key)  # later foreground-cache use is not another cost
        profile.seal_native_scope(); profile.close(True)
        group = profile.stats['block_policy'][0]['observed_groups'][0]
        self.assertEqual(group['native_unique_keys'], 1)
        self.assertEqual(group['actual_native_miss_ms'], 7)
        cost = self.engine.estimate(M.TargetKey(bound.template.stats_key,'__block_cost__',('sql_block',),0))
        self.assertEqual(cost.speculative_ms.samples, 1)
        self.assertEqual(cost.speculative_ms.mean, 12)
        self.assertIsNone(self.engine.estimate(records[0].key).speculative_ms.mean)

    def test_tree_dynamic_six_origins_two_alias_members_is_six_units_not_twelve(self):
        profile, bound, records, program, _, _ = self.plan(count=2, tree=True)
        job = self.submit(profile, bound, records, program)
        paths, puts = [], []
        keys = [('ttg_compiled_pairs_v1',(UUID(int=i),),('tree-shape',),None) for i in range(1,7)]
        for i,key in enumerate(keys):
            native = ('native', i)
            paths.extend((member,0,key,native) for member in ('0','1'))
            puts.extend(((key,((),())),(native,((),()))))
        self.clock.now = 100.001
        profile.result(job, dict(profile_worker_ms=18, profile_paths=paths))
        profile.result(job, dict(profile_worker_ms=18, profile_paths=paths))  # same job is not double cost
        self.assertEqual(len(records), 6)
        profile.published(job, puts)
        self.clock.now = 100.002
        for key in keys:
            token = profile.access(key); profile.hit(token, key)
            profile.resolved(key, [])  # full resolver hook must dedup existing lookup
        profile.seal_native_scope(); profile.close(True)
        observed = profile.stats['block_policy'][0]['observed_groups']
        self.assertEqual(len(observed), 1)
        self.assertEqual((observed[0]['native_unique_keys'],observed[0]['BG_served_unique_keys']), (6,6))
        self.assertEqual(profile.stats['block_policy'][0]['actual_worker_ms'], 18)
        self.assertEqual(self.engine.estimate(records[0].key).joint.samples, 6)
        self.assertIsNone(self.engine.estimate(records[0].key).native_miss_ms.mean)

    def test_dynamic_native_demand_before_result_stays_pending_miss(self):
        profile, bound, records, program, _, _ = self.plan(count=2, tree=True)
        job = self.submit(profile, bound, records, program)
        key = ('ttg_compiled_pairs_v1',(UUID(int=9),),('tree-shape',),None)
        self.clock.now = 100.001
        token = profile.access(key); profile.native(token, 5)
        self.clock.now = 100.003
        profile.result(job, dict(profile_worker_ms=9, profile_paths=[('0',0,key,('native',9)),('1',0,key,('native',9))]))
        profile.published(job, [(key,((),())),(('native',9),((),()))])
        self.assertEqual(len(records), 2)
        self.assertIs(records[1].timely, False)
        profile.seal_native_scope(); profile.close(True)
        estimate = self.engine.estimate(records[1].key)
        self.assertEqual((estimate.joint.samples,estimate.joint.successes), (1,0))
        self.assertEqual(estimate.native_miss_ms.mean, 5)

    def test_semantic_required_is_not_fictional_observed_access_or_service(self):
        profile, bound, records, program, _, _ = self.plan()
        self.submit(profile,bound,records,program)
        profile.seal_native_scope(); profile.close(True)
        self.assertTrue(all(bound.template.member_need(m) is True for m in bound.template.member_ids))
        for r in records:
            self.assertEqual(self.engine.estimate(r.key).joint.samples, 0)
            self.assertEqual(self.engine.estimate(r.key).need.samples, 0)

    def test_block_counts_seal_before_normal_commit_and_outer_failure_censors(self):
        for failure in (False,True):
            with self.subTest(outer_failure=failure):
                engine = M.ProbabilityModel(window=64,min_samples=1,exploration_interval=1)
                profile,bound,records,program,_,_ = self.plan(scope=str(failure),engine=engine)
                self.clock.now += .001
                profile.access(records[0].cache_key)
                profile.seal_native_scope()
                self.owner.mem._query_cache = object()  # normal commit after native seal
                profile.close(not failure)
                n, count = R._block_count(engine,(bound.template.stats_key,records[0].block_group))
                self.assertEqual(n, 0 if failure else 1)
                self.assertEqual(profile.stats['block_policy'][0]['native_scope_complete'],not failure)

    def test_preseal_invalidation_and_observer_error_cannot_train_counts(self):
        for error in (False,True):
            engine = M.ProbabilityModel(window=16,min_samples=1,exploration_interval=1)
            profile,bound,records,_,_,_ = self.plan(engine=engine)
            self.clock.now += .001
            profile.access(records[0].cache_key)
            if error: profile.incomplete_resolution()
            else: self.owner.mem._query_cache = object()
            profile.seal_native_scope(); profile.close(True)
            self.assertEqual(R._block_count(engine,(bound.template.stats_key,records[0].block_group))[0], 0)

    def test_resolved_only_native_demand_no_invented_cache_hit_cost_or_lookup_clock(self):
        profile,bound,records,program,_,_ = self.plan(count=2,tree=True)
        job = self.submit(profile,bound,records,program)
        key = ('ttg_compiled_pairs_v1',(UUID(int=9),),('tree-shape',),None)
        self.clock.now += .001
        profile.resolved(key, [])
        self.assertEqual(records[-1].demand_clock, 'resolved_return_upper_bound')
        self.assertIs(records[-1].timely, False)
        profile.seal_native_scope(); profile.close(True)
        estimate = self.engine.estimate(records[-1].key)
        self.assertEqual(estimate.joint.samples, 1)
        self.assertEqual(estimate.ready_ms.samples, 0)
        self.assertEqual(estimate.lead_ms.samples, 0)
        self.assertEqual(estimate.native_miss_ms.samples, 0)

    def test_late_first_member_does_not_veto_other_members_expected_saving(self):
        profile,bound,records,_,original,shapes = self.plan()
        for r in records:
            for index in range(128):
                timely = r.demand_id != 0 and index % 8 != 0
                self.engine.observe(r.key, M.TargetObservation(True, executed=True, covered=True,
                    timely=timely, native_miss_ms=30 if not timely else None))
        costkey = M.TargetKey(bound.template.stats_key,'__block_cost__',('sql_block',),0)
        for _ in range(16):
            self.engine.observe(costkey,M.TargetObservation(None,executed=True,speculative_ms=10))
        next_profile = R.BackgroundProfile(self.owner,engine=self.engine)
        _, selected = next_profile.plan_block(('walker','entry',-1),original,shapes,
            self.origin,None,{},None,bound,immediate=True)
        self.assertTrue(selected['block_admitted'])
        self.assertEqual(len(selected['demands']),3)
        self.assertEqual(next_profile.stats['block_policy'][0]['action'],'admit')


if __name__ == '__main__':
    unittest.main()
