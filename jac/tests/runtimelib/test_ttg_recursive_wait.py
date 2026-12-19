"""Recursive entry joins must match the actual native read and publication."""
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID

from jaclang.compiler.driver.program import JacProgram
from jaclang.compiler.frontend import unitree as u
from jaclang.runtime.graph_query import GraphQuery, QHop, QPred
from jaclang.runtime.ttg_access_plan import _background_wait_keys
from jaclang.runtime.ttg_dependencies import compile_checkpoint_plan
from jaclang.runtime.ttg_recursive_call_runtime import call_paths
import test_ttg_block_wait as block
import test_ttg_region_wait as region


class RecursiveWaitTests(TestCase):
    make = block.BlockWaitTests.make
    pending = block.BlockWaitTests.pending
    key = region.RegionWaitTests.key
    resolve = region.RegionWaitTests.resolve

    @classmethod
    def setUpClass(cls):
        cls.jobs = {}
        cls.plans = {}
        for app, walker, helper, inputs in (
            ('openmrs', 'ConceptSetRead', 'expand', {}),
            ('keycloak', 'AttributeRead', 'group_values', dict(attribute_name='team', aggregate=False)),
        ):
            compiler = JacProgram()
            path = Path(__file__).parent / 'fixtures/recursive_calls' / (app + '.jac')
            module = compiler.compile(str(path), no_cgen=True)
            if compiler.errors_had:
                raise AssertionError(compiler.errors_had)
            arch = next(a for a in module.get_all_sub_nodes(u.Archetype) if a.name.value == walker)
            cls.plans[app] = compile_checkpoint_plan(arch)['access_plan']
            bg = cls.plans[app]['background_sql']
            cert = bg['recursive_calls'][helper]
            cls.jobs[app] = dict(tree=cert, origin=str(UUID(int=1)), actor=None,
                                 source_type=cert['source_type'], walker=inputs,
                                 graph_bindings={}, excluded=[], call_adaptive=False, limit=64)

    def query(self, app, value='team'):
        edge, node, predicates = (('HasMember', 'ConceptMember', []) if app == 'openmrs'
                                  else ('HasAttribute', 'Attribute', [QPred('name', '==', value)]))
        return GraphQuery([], hops=[QHop(dir=2, edge=type(edge, (), {}),
                                          nd=type(node, (), {}), preds=predicates)])

    def test_only_matching_first_read_in_both_modes_and_acl_contexts(self):
        for app, job in self.jobs.items():
            for adaptive in (False, True):
                for actor in (None, str(UUID(int=9))):
                    keys = _background_wait_keys(dict(job, actor=actor, call_adaptive=adaptive))
                    key = self.key(self.query(app), actor)
                    self.assertEqual(keys, {key: key})
                    self.assertNotIn(self.key(self.query(app), actor, UUID(int=2)), keys)
            self.assertEqual(_background_wait_keys(dict(job, source_type='Other')), {})
        keys = _background_wait_keys(self.jobs['keycloak'])
        self.assertNotIn(self.key(self.query('keycloak', 'other')), keys)
        self.assertEqual(_background_wait_keys(dict(self.jobs['keycloak'], walker={})), {})

    def test_only_immediate_base_singleton_keeps_binding_and_bypasses_worker(self):
        for app, wait, adaptive, bypass in (
            ('keycloak', True, False, True), ('keycloak', False, False, False),
            ('keycloak', True, True, False), ('openmrs', True, False, False),
        ):
            run, _ = self.make(wait)
            run.state.ctx.user_root = None
            run.region_prediction = adaptive
            cert = self.jobs[app]['tree']
            typ = type(cert['source_type'], (), {})
            origin = SimpleNamespace(id=UUID(int=1), archetype=typ())
            scope = SimpleNamespace(path=[origin], disengaged=False, wlk=object())
            graph = SimpleNamespace(walker_name='Walker', access_plan=self.plans[app],
                                    events=[SimpleNamespace(ability='read', kind='entry')],
                                    interability_regions={}, entries={})
            with patch('jaclang.runtime.ttg_continuation.continuation_type', return_value=typ), \
                 patch('jaclang.runtime.graph_walk.access_gated', return_value=False), \
                 patch('jaclang.runtime.ttg_access_plan._background_plain_fields',
                       side_effect=ValueError('stop at worker preparation')) as prepare:
                run.enqueue(graph, scope, 0, recursive=cert, origin_anchor=origin)
            self.assertEqual(len(run.block_bindings.summary['instances']), 1)
            self.assertEqual(run.counts.get('recursive_singleton_native', 0), int(bypass))
            self.assertEqual(prepare.called, not bypass)

    def test_resolver_uses_published_empty_instead_of_native_sql(self):
        for app, job in self.jobs.items():
            run, _ = self.make()
            future = Future()
            key = self.key(self.query(app))
            self.pending(run, key, future)['wait_keys'] = _background_wait_keys(job)
            # Isolate the publication binder from the separate row-proof tests.
            groups = {(UUID(int=1), 0): ()}
            with patch('jaclang.runtime.ttg_recursive_call_rows.validate_recursive_rows',
                       return_value=(groups, {})):
                result = call_paths(job, [])
            self.assertEqual(result['puts'], [(key, ((), ()))])
            future.set_result(dict(result, loaded={}))
            self.assertEqual(self.resolve(run, self.query(app)), ([], []))
            run.mem.store.rows.assert_not_called()
            self.assertEqual(run.counts['block_wait_ready'], 1)

    def test_entry_template_is_optional_and_retains_acl_and_limit(self):
        from jaclang.runtime.ttg_access_plan import _background_tree_query
        for actor in (None, str(UUID(int=9))):
            job = dict(self.jobs['openmrs'], actor=actor, call_entry_only=True,
                       source_module='fixture', transition_mean=0.5)
            query = _background_tree_query(job)
            self.assertEqual(query.params['row_limit'], 65)
            self.assertEqual('actor_uuid' in query.params, bool(actor))
            self.assertEqual(query.sql.count('LEFT JOIN LATERAL'), 2)
            self.assertIn('UNION ALL', query.sql)
            self.assertIn('ORDER BY origin_id,rule_id,ord', query.sql)
            old = dict(job['tree'])
            del old['entry_templates']
            for generic in (dict(job, tree=old), dict(job, call_entry_only=False)):
                self.assertIn('WITH RECURSIVE', _background_tree_query(generic).sql)
        self.assertFalse(self.jobs['keycloak']['tree']['entry_templates'])

    def test_missing_publication_or_switch_off_uses_native_sql(self):
        for enabled in (False, True):
            run, _ = self.make(enabled)
            future = Future()
            q = self.query('keycloak')
            self.pending(run, self.key(q), future)['wait_keys'] = _background_wait_keys(self.jobs['keycloak'])
            future.set_result(dict(puts=[], loaded={}, coverage=[]))
            self.resolve(run, q)
            run.mem.store.rows.assert_called_once()
            self.assertEqual(run.counts['block_wait_fallback'], int(enabled))
