"""Real enqueue/binder coverage for the SQL-only constant-count ablation.

Compile production certificates from existing fixtures. Mock graph storage proofs,
snapshot export and transport, but retain estimation, native traces, job capture,
SQL parameter binding and worker event construction. No PostgreSQL is contacted.
"""
from concurrent.futures import Future
from contextlib import ExitStack
from pathlib import Path
from threading import RLock, Semaphore
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch
from uuid import UUID

from jaclang.runtime import ttg_access_plan as access
from jaclang.runtime.ttg_sqlregion import VisitCountModel, VisitTrace
from jaclang.runtime.ttg_visit_region_runtime import VisitRegionTrace, context_key
from jaclang.runtime.ttg_recursive_call_runtime import prediction_key
from jaclang.runtime.ttg_call_prediction import NativeCallTrace


class ConfigurationTests(unittest.TestCase):
    def test_default_and_toml_roundtrip(self):
        from jaclang.project.config import JacConfig, RunConfig, serialize_toml
        self.assertEqual(RunConfig().ttg_sqlregion_estimator, 'learned')
        self.assertEqual(JacConfig.from_toml_str('[run]\n').run.ttg_sqlregion_estimator, 'learned')
        for mode in ('learned', 'constant_one'):
            cfg = JacConfig.from_toml_str('[run]\nttg_sqlregion_estimator="' + mode + '"\n')
            text = serialize_toml({'run': {'ttg_sqlregion_estimator': cfg.run.ttg_sqlregion_estimator}})
            self.assertEqual(JacConfig.from_toml_str(text).run.ttg_sqlregion_estimator, mode)

    def test_configured_context_propagates_to_real_run(self):
        from jaclang.project.config import JacConfig
        from jaclang.runtime.ttg_dependency_prefetch import configured_dependency_prefetch
        for mode in ('learned', 'constant_one'):
            cfg = JacConfig.from_toml_str(
                '[run]\nprefetching="ttg_dependency"\nprefetch_limit=64\n'
                'async_prefetch="thread"\nttg_background_sql=true\n'
                'ttg_sqlregion_prediction=true\nttg_block_wait=false\n'
                'ttg_sqlregion_estimator="' + mode + '"\n')
            mem = NS(_raw_lock=RLock(), __raw_mem__={}, _prefetch_threads=[])
            ctx = NS(mem=mem)
            with patch.object(access.BackgroundSQLRun, 'close'), \
                    configured_dependency_prefetch(ctx, cfg) as state:
                self.assertEqual(state.sqlregion_estimator, mode)
                self.assertEqual(state.background_run.region_estimator, mode)
                self.assertTrue(state.background_run.region_prediction)
                self.assertFalse(state.background_run.block_wait)
            self.assertEqual(ctx._ttg_dependency_metrics['fusion']['sqlregion_estimator'], mode)

    def test_minimal_state_defaults_and_invalid_active_modes(self):
        state = NS(ctx=NS(mem=NS()), fusion={}, model=None)
        run = access.BackgroundSQLRun(state)
        self.assertEqual(run.region_estimator, 'learned')
        self.assertFalse(run.region_prediction)
        for mode in ('constant-1', '', None, True, 1, []):
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, 'Unknown SQL region estimator'):
                access.BackgroundSQLRun(NS(ctx=NS(mem=NS()), fusion={}, model=None,
                                           sqlregion_estimator=mode))


class EnqueueBindingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from jaclang.compiler.driver.program import JacProgram
        from jaclang.compiler.frontend import unitree as u
        from jaclang.runtime.ttg_dependencies import compile_checkpoint_plan
        cls.plans = {}
        fixtures = Path(__file__).parent / 'fixtures'
        for family, filename, name in (
            ('visit', 'visit_dependencies/check.jac', 'PermissionVisit'),
            ('call', 'recursive_calls/openmrs.jac', 'ConceptSetRead'),
            ('homogeneous', 'ttg_sqlregion_list.jac', 'ConditionalList'),
        ):
            compiler = JacProgram()
            module = compiler.compile(str(fixtures / filename), no_cgen=True)
            if compiler.errors_had:
                raise AssertionError([str(e) for e in compiler.errors_had])
            arch = next(a for a in module.get_all_sub_nodes(u.Archetype) if a.name.value == name)
            cls.plans[family] = (name, compile_checkpoint_plan(arch))

    def capture(self, family, mode, history=(), adaptive=True, *, max_length=2048):
        name, plan = self.plans[family]
        graph = NS(walker_name=name, events=[NS(**e) for e in plan['events']],
                   access_plan=plan['access_plan'], entries=plan['entries'],
                   interability_regions=plan['interability_regions'])
        cert = None
        if family == 'visit':
            cert = next(c for c in graph.interability_regions['regions'].values()
                        if c.get('traversal') == 'visit_dependencies')
            point, source = cert['entry'], cert['source_type']
            inputs = dict(user='u', now=100, max_depth=32)
        elif family == 'call':
            cert = graph.access_plan['background_sql']['recursive_calls']['expand']
            point, source, inputs = graph.entries['read'], cert['source_type'], {}
        else:
            point, source, inputs = graph.entries['step'], 'RegionLink', {}
        classes = {}
        def resolve(_walker, token):
            return classes.setdefault(token, type(token, (), {'__module__': 'fixture'}))
        wlk = NS(**inputs)
        anchor = NS(id=UUID(int=1), archetype=resolve(wlk, source)())
        scope = NS(wlk=wlk, path=[anchor], disengaged=False, ignores=[], next=[], next_head=0)
        mem = NS(_raw_lock=RLock(), _query_cache={}, __mem__={}, __raw_mem__={},
                 _dirty=set(), _deleted=set(), _txn_changed=False,
                 store=NS(conninfo=NS(host='unused', port=1, user='unused', password='',
                                      database='unused', unix_socket_dir='')))
        state = NS(ctx=NS(mem=mem, user_root=None), fusion={}, sqlregion_prediction=adaptive,
                   sqlregion_estimator=mode, block_wait=True, model=None, workers=1,
                   submitted=set(), max_length=max_length, cache_token='test', errors=[])
        run = access.BackgroundSQLRun(state)
        run.snapshot, run.isolation, run.epoch = '1-1-1', 'serializable', mem._query_cache
        model = VisitCountModel(window=8, min_samples=2)
        if family == 'visit':
            trace = VisitRegionTrace(cert, model, context_key(cert, inputs))
            keys = [trace.execution_key(v['rule_id']) for v in cert['visits']]
        elif family == 'call':
            keys = [prediction_key(cert, inputs)]
        else:
            keys = [graph.access_plan['background_sql']['programs']['step:-1']['sql_region']['transition_key']]
            # Default constructor captures a module singleton; supply the same
            # fresh real trace model used by this isolated test's enqueue.
            run.region_traces[id(scope)] = VisitTrace(model)
        for key in keys:
            for value in history:
                model.observe(key, value)
        before = {key: model.estimate(key) for key in keys}
        jobs, events = [], []
        future = Future()
        def submit(_pool, job):
            jobs.append(job)
            return future
        bindings = {n: dict(module='fixture', fields=f) for n, f in
                    (cert or {}).get('primitive_fields', {}).items()}
        block = NS(epoch=mem._query_cache, instance_id='instance',
                   template=NS(block_id='block', kind='finite', members=[NS(member_id='0')]))
        with ExitStack() as stack:
            patches = (
                patch.object(run, 'drain'), patch.object(run, '_snapshot', return_value=True),
                patch.object(run, '_bind_sql_block', return_value=block),
                patch.object(access, '_background_plain_fields', side_effect=lambda obj: inputs if obj is wlk else {}),
                patch.object(access, '_background_capture_type_facts', return_value={}),
                patch.object(access, '_background_pool', return_value=(object(), Semaphore(1))),
                patch.object(access, '_background_submit', side_effect=submit),
                patch.object(access, 'background_job_event', side_effect=lambda event: events.append(dict(event))),
                patch.object(access, 'background_job_submitted'),
                patch('jaclang.runtime.ttg_continuation.continuation_type', side_effect=resolve),
                patch('jaclang.runtime.graph_walk.access_gated', return_value=False),
                patch('jaclang.data.ttg_acl.standard_node_access', return_value=True),
                patch('jaclang.runtime.ttg_frontier.template_type_matches', return_value=True),
                patch('jaclang.runtime.ttg_visit_region_runtime.bind_visit', return_value=(bindings, {}, {})),
                patch('jaclang.runtime.ttg_recursive_call_runtime.bind_call', return_value=(bindings, {}, {})),
                patch('jaclang.runtime.ttg_sqlregion.default_visit_model', model),
                patch('jaclang.runtime.ttg_call_prediction.default_call_model', model),
            )
            for item in patches:
                stack.enter_context(item)
            with patch.object(model, 'estimate', wraps=model.estimate) as estimate:
                run.enqueue(graph, scope, point, recursive=cert if family == 'call' else None,
                            origin_anchor=anchor if family == 'call' else None)
                estimate_keys = [call.args[0] for call in estimate.call_args_list]
        self.assertEqual({key: model.estimate(key) for key in keys}, before, 'Enqueue must not train')
        future.cancel()
        run.pending.clear()
        if family == 'visit' and not adaptive:
            self.assertEqual(jobs, [])
            self.assertEqual(estimate_keys, [])
            return NS(run=run)
        self.assertEqual(len(jobs), 1, run.counts)
        self.assertEqual(estimate_keys, keys)
        job = jobs[0]
        if family == 'homogeneous':
            bound = access._background_batch_demands(job, anchor, None)
            self.assertEqual(len(bound), 1)
            query = bound[0]['compiled']
        else:
            query = access._background_tree_query(job)
        return NS(job=job, query=query, events=events, run=run, scope=scope,
                  model=model, keys=keys, cert=cert)

    def test_recursive_frontier_uses_the_experiment_limit_and_overflow_sentinel(self):
        for requested in (64, 16384, 32768):
            result = self.capture('call', 'learned', max_length=requested)
            limit = min(requested, 16384)
            self.assertEqual(result.job['limit'], limit)
            self.assertEqual(result.query.params['row_limit'], limit + 1)
            self.assertIn('candidate LIMIT 16385)', result.query.sql)
            self.assertIn('cardinality(w.fetched)+cardinality(next.ids)<=16384', result.query.sql)

    def assert_prediction(self, result, family, effective, learned, samples):
        job = result.job
        self.assertEqual(job['prediction_min_samples'], 2)
        if family == 'visit':
            self.assertGreaterEqual(len(job['visit_means']), 2)
            self.assertEqual(list(job['visit_model_keys'].values()), result.keys)
            for rid in job['visit_means']:
                self.assertEqual(job['visit_means'][rid], effective)
                self.assertEqual(job['learned_visit_means'][rid], learned)
                self.assertEqual(job['visit_samples'][rid], samples)
                self.assertEqual(result.query.params['mean_' + str(rid)], effective)
        else:
            self.assertEqual(job['transition_model_key'], result.keys[0])
            self.assertEqual(job['transition_mean'], effective)
            self.assertEqual(job['learned_transition_mean'], learned)
            self.assertEqual(job['transition_samples'], samples)
            if family == 'call' and not job['call_adaptive']:
                # Base still records the estimator in job telemetry. The
                # entry-only SQL no longer has a recursive branch to gate.
                self.assertNotIn('transition_mean', result.query.params)
                self.assertNotIn('WITH RECURSIVE', result.query.sql)
                self.assertIn('FROM q0 WHERE target_id IS NOT NULL', result.query.sql)
            else:
                self.assertEqual(result.query.params['transition_mean'], effective)

    def test_cold_immature_zero_and_fractional_actual_sql_bindings(self):
        for family in self.plans:
            for history in ((), (0,), (0, 0), (0, 1)):
                learned = sum(history) / len(history) if history else None
                results = {}
                for mode in ('learned', 'constant_one'):
                    with self.subTest(family=family, history=history, mode=mode):
                        result = results[mode] = self.capture(family, mode, history)
                        fallback = -1.0 if family == 'visit' else 1.0
                        effective = 1.0 if mode == 'constant_one' else learned if len(history) >= 2 else fallback
                        self.assert_prediction(result, family, effective, learned, len(history))
                left, right = (results[m].query for m in ('learned', 'constant_one'))
                self.assertEqual(left.sql, right.sql)
                non_estimates = lambda q: {k: v for k, v in q.params.items()
                                           if not k.startswith('mean_') and k != 'transition_mean'}
                self.assertEqual(non_estimates(left), non_estimates(right))

    def test_counts_above_one_are_not_probabilities(self):
        for family in ('visit', 'homogeneous'):
            for mode in ('learned', 'constant_one'):
                result = self.capture(family, mode, (1, 2))
                self.assert_prediction(result, family, 1.0 if mode == 'constant_one' else 1.5, 1.5, 2)

    def test_base_conditional_visit_stays_native_and_call_stays_nonadaptive(self):
        for mode in ('learned', 'constant_one'):
            result = self.capture('visit', mode, (0, 1), adaptive=False)
            self.assertEqual(result.run.counts['conditional_base_native'], 1)
            result = self.capture('call', mode, (0, 1), adaptive=False)
            self.assertFalse(result.job['call_adaptive'])
            self.assertNotIn('sql_region_id', result.job)
            self.assert_prediction(result, 'call', .5, .5, 2)

    def test_submit_and_worker_events_preserve_all_estimator_fields(self):
        fields = ('sqlregion_estimator', 'learned_visit_means', 'learned_transition_mean',
                  'visit_model_keys', 'transition_model_key', 'prediction_min_samples',
                  'visit_means', 'visit_samples', 'transition_mean', 'transition_samples')
        for family in self.plans:
            for mode in ('learned', 'constant_one'):
                result = self.capture(family, mode, (0,))
                result.job['cancel'].set()
                worker_events = []
                with patch.object(access, 'background_job_event', side_effect=worker_events.append), \
                        patch('jaclang.data.store.PgStore', side_effect=AssertionError('No DB permitted')):
                    self.assertEqual(access._background_work_impl(result.job), {'cancelled': True})
                self.assertEqual([e['phase'] for e in result.events], ['submitting', 'submitted'])
                self.assertEqual([e['phase'] for e in worker_events], ['started', 'finished'])
                for event in result.events + worker_events:
                    for field in fields:
                        if field in result.job:
                            self.assertEqual(event[field], result.job[field], (family, mode, field))

    def test_native_feedback_preserves_label_units_and_censoring(self):
        for mode in ('learned', 'constant_one'):
            visit = self.capture('visit', mode)
            trace = visit.run.region_traces[id(visit.scope)]
            # A real empty visit executes once but inserts zero; a skipped
            # activation has zero for both. SQL selections train neither.
            first = visit.cert['visits'][0]
            trace.entry(first['ability'])
            trace.inserted(0)
            trace.confirm(first['rule_id'])
            trace.entry(first['ability'])
            self.assertFalse(trace.finish(True)['censored'])
            self.assertEqual(visit.model.estimate(trace.key(first['rule_id'])).mean, 0)
            self.assertGreater(visit.model.estimate(trace.execution_key(first['rule_id'])).mean, 0)

            call = self.capture('call', mode)
            trace = NativeCallTrace(call.keys[0], 'activation', call.model)
            trace.enter(1); trace.reached_read(1)
            trace.enter(2, 1)  # Native seen-guard return, with no read.
            self.assertFalse(trace.finish(True)['censored'])
            self.assertEqual(call.model.estimate(call.keys[0]).mean, .5)
            self.assertEqual(call.model.estimate(call.keys[0]).samples, 2)

            homogeneous = self.capture('homogeneous', mode)
            trace = homogeneous.run.region_traces[id(homogeneous.scope)]
            trace.inserted(3); trace.confirm()
            trace.entry(homogeneous.keys[0])
            self.assertFalse(trace.finish(True)['censored'])
            self.assertEqual(homogeneous.model.estimate(homogeneous.keys[0]).mean, 1.5)
            self.assertEqual(homogeneous.model.estimate(homogeneous.keys[0]).samples, 2)

            for family in self.plans:
                result = self.capture(family, mode)
                if family == 'call':
                    trace = NativeCallTrace(result.keys[0], 'activation', result.model)
                    trace.enter(1); trace.reached_read(1)
                else:
                    trace = result.run.region_traces[id(result.scope)]
                self.assertTrue(trace.finish(False)['censored'])
                self.assertTrue(all(result.model.estimate(key).samples == 0 for key in result.keys))


if __name__ == '__main__':
    unittest.main()
