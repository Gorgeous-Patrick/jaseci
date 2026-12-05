"""Actual background worker/owner drain for a five-read dependency block.

Only private transport is fake. Dynamic predicate binding, complete ordered
selection, native query keys, and owner publication are production code.
"""
from concurrent.futures import Future
import copy
import importlib.util
import json
from pathlib import Path
import sys
from threading import Event, RLock
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from jaclang.runtime import ttg_access_plan as background


_spec = importlib.util.spec_from_file_location('_dependency_rows_fixture',
    Path(__file__).with_name('test_ttg_access_dependency_rows.py'))
_fixture = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_fixture)


class AccessDependencyWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not hasattr(sys, '_is_gil_enabled') or sys._is_gil_enabled():
            raise AssertionError('Run with the free-threaded GIL-off wrapper')

    def setUp(self):
        self.f = _fixture.DependencyRowsFixture()
        self.calls, self.events, self.bindings = [], [], []
        self.cert = copy.deepcopy(self.f.cert)
        self.cert.update(templates={'open': {'name': 'DEPENDENCY_BLOCK'}},
            native_rules={'open': {str(i): {name: dict(name=f'NATIVE_{i}_{name}',
                slots=[['origin', 'text[]', False], ['h1np0v', 'text', False]])
                for name in ('typed', 'pairs')} for i in range(5)}})
        self.node_types = {name: type(name, (), {}) for name in self.f.bindings}

    def execute(self, rows, *, excluded=(), limit=2048, inputs=None, cancel_after_payload=False,
                bind_failure=None):
        job = dict(job_id='dependencies:0', request_id='request:0', region=('walker', 'entry'), actor=None,
            snapshot='00000001-00000001-1', cancel=Event(), connection={}, isolation='serializable',
            origin=str(self.f.root), root=str(self.f.root), walker=dict(self.f.inputs if inputs is None else inputs),
            node={}, locals={}, local_origins={}, limit=limit, excluded=excluded, shapes={},
            source_type='Root', source_module=self.f.module, program={'demands': []},
            tree=self.cert, graph_bindings=self.f.bindings, graph_shapes={},
            sql_block_id='tree:dependent', sql_block_instance_id='instance:1',
            sql_block_member_ids=tuple(str(i) for i in range(5)), sql_block_kind='output_tree')
        calls, bindings = self.calls, self.bindings

        class Reader:
            def __init__(self, **kwargs):
                calls.append(('open', kwargs))

            def rows_batch(self, statements, isolation=None):
                calls.append(('rows_batch', tuple(sql for sql, _ in statements)))
                return [[(123,)] if sql == 'SELECT pg_backend_pid()' else rows if sql == 'DEPENDENCY_BLOCK' else []
                        for sql, params in statements]

            def load_full(self, ids, _batch_end=False):
                calls.append(('load_full', tuple(ids), _batch_end))
                if cancel_after_payload:
                    job['cancel'].set()
                return {uid: ('full-row', str(uid)) for uid in ids}

            def _finish_read_batch(self, statements):
                calls.append(('finish', tuple(statements)))

            def close(self):
                calls.append(('close',))

        def bind(descriptor, values):
            bindings.append((descriptor['name'], dict(values)))
            if descriptor['name'] == bind_failure:
                raise ValueError('Rejected binding')
            return SimpleNamespace(sql=descriptor['name'], params=dict(values))

        with patch('jaclang.data.store.PgStore', Reader), \
             patch('jaclang.runtime.ttg_templates.bind_template', side_effect=bind), \
             patch.object(background, 'background_job_event', self.events.append):
            result = background._background_work(job)
        if any(c[0] == 'open' for c in calls):
            self.assertEqual(self.calls[-2:], [('finish', ()), ('close',)])
        return result

    def drain(self, result, *, initial_cache=None, stale=False, cancelled=False, cached=None):
        class Mem:
            def __init__(self):
                self._lock = RLock()
                self._query_cache = dict(initial_cache or {})
                self.__raw_mem__, self.__mem__ = {}, dict(cached or {})
                self.cache_puts = []
                self.store = SimpleNamespace(in_txn=lambda: True)

            def query_cache_put(self, key, value):
                self.cache_puts.append((key, value))
                if len(self._query_cache) >= 4096:
                    self._query_cache.clear()
                self._query_cache[key] = value

            def store_raw(self, key, value):
                self.__raw_mem__[key] = value

        mem = Mem()
        state = SimpleNamespace(ctx=SimpleNamespace(mem=mem), fusion={}, submitted=set(),
                                max_length=2048, errors=[])
        owner = background.BackgroundSQLRun(state)
        future = Future(); future.set_result(result)
        cancel = Event()
        if cancelled:
            cancel.set()
        owner.pending[future] = dict(cancel=cancel, epoch={} if stale else mem._query_cache,
            key=('root',), region=('walker', 'entry'), job_id='dependencies:0',
            tree_binding=(self.node_types['Root'], None),
            graph_binding=(self.node_types, self.f.bindings))
        owner.drain()
        return owner, state, mem

    def assert_rejected(self, rows, **kwargs):
        result = self.execute(rows, **kwargs)
        self.assertIn('declined', result)
        self.assertNotIn('puts', result)
        self.assertNotIn('loaded', result)
        self.assertFalse(any(c[0] == 'load_full' for c in self.calls))
        owner, state, mem = self.drain(result)
        self.assertEqual(mem._query_cache, {})
        self.assertEqual(mem.__raw_mem__, {})
        self.assertEqual(state.submitted, set())
        self.assertEqual(owner.counts['tree_declines'], 1)
        self.assertEqual(owner.counts['published_paths'], 0)
        self.assertEqual(owner.counts['published_payloads'], 0)

    def test_five_reads_use_one_ID_statement_one_payload_then_publish_all(self):
        result = self.execute(self.f.rows())
        self.assertNotIn('error', result)
        self.assertNotIn('declined', result)
        batches = [c[1] for c in self.calls if c[0] == 'rows_batch']
        self.assertEqual(len(batches), 1)
        self.assertEqual(batches[0].count('DEPENDENCY_BLOCK'), 1)
        self.assertFalse(any(sql.startswith('NATIVE_') for sql in batches[0]))
        targets = (self.f.page_a, self.f.page_b, self.f.config, self.f.section, self.f.asset, self.f.line)
        self.assertEqual([c for c in self.calls if c[0] == 'load_full'], [('load_full', targets, True)])
        self.assertEqual(result['path_count'], 5)
        self.assertEqual(len(result['puts']), 10)
        self.assertEqual(len(result['coverage']), 4)
        owner, state, mem = self.drain(result)
        self.assertEqual(owner.counts['completed'], 1)
        self.assertEqual(owner.counts['published_paths'], 5)
        self.assertEqual(owner.counts['published_payloads'], 6)
        self.assertEqual(len(mem._query_cache), 10)
        self.assertEqual(state.submitted, set(targets))

    def test_native_predicates_bind_selected_properties_not_initial_self(self):
        result = self.execute(self.f.rows())
        self.assertNotIn('error', result)
        bound = dict(self.bindings)
        self.assertEqual(bound['DEPENDENCY_BLOCK']['input_title'], json.dumps('topic'))
        self.assertNotIn('input_selected_tag', bound['DEPENDENCY_BLOCK'])
        expected = {0: (self.f.root, 'topic'), 1: (self.f.root, 'global'),
                    2: (self.f.page_b, 'chosen'), 3: (self.f.root, 'second-bucket'),
                    4: (self.f.section, 'wanted-line')}
        for rid, (origin, value) in expected.items():
            for mode in ('typed', 'pairs'):
                self.assertEqual(bound[f'NATIVE_{rid}_{mode}'], {'origin': (str(origin),), 'h1np0v': value})

    def test_parallel_edges_preserved_but_payload_node_loaded_once(self):
        result = self.execute(self.f.rows())
        native_values = [value for key, value in result['puts'] if 'NATIVE_0_pairs' in str(key)]
        self.assertEqual(len(native_values), 1)
        self.assertEqual([pair[0] for pair in native_values[0][0]], [self.f.page_a, self.f.page_a, self.f.page_b])
        payload = next(c[1] for c in self.calls if c[0] == 'load_full')
        self.assertEqual(payload.count(self.f.page_a), 1)

    def test_empty_parent_only_publishes_two_actual_root_reads(self):
        result = self.execute([self.f.row(0), self.f.row(1, self.f.config)])
        self.assertNotIn('error', result)
        self.assertEqual(result['path_count'], 2)
        self.assertEqual(len(result['puts']), 4)
        self.assertEqual(set(result['loaded']), {self.f.config})
        self.assertFalse(any(name.startswith(('NATIVE_2_', 'NATIVE_3_', 'NATIVE_4_')) for name, _ in self.bindings))
        owner, state, mem = self.drain(result)
        self.assertEqual(owner.counts['published_paths'], 2)
        self.assertEqual(state.submitted, {self.f.config})

    def test_empty_middle_parent_still_publishes_root_side_read(self):
        rows = self.f.rows()[:4] + [self.f.row(2), self.f.row(3, self.f.asset)]
        result = self.execute(rows)
        self.assertEqual(result['path_count'], 4)
        self.assertEqual(len(result['puts']), 8)
        self.assertIn(self.f.asset, result['loaded'])
        self.assertNotIn(self.f.line, result['loaded'])
        self.assertFalse(any(name.startswith('NATIVE_4_') for name, _ in self.bindings))

    def test_excluded_payload_does_not_erase_complete_query_proof(self):
        result = self.execute(self.f.rows(), excluded=(self.f.page_a, self.f.config))
        self.assertEqual(len(result['puts']), 10)
        self.assertNotIn(self.f.page_a, result['loaded'])
        self.assertNotIn(self.f.config, result['loaded'])

    def test_missing_later_root_side_branch_discards_all(self):
        self.assert_rejected([r for r in self.f.rows() if r[0] != 3])

    def test_missing_last_dependent_read_discards_all(self):
        self.assert_rejected(self.f.rows()[:-1])

    def test_missing_filtered_candidate_still_rejects_incomplete_path(self):
        rows = self.f.rows(); del rows[5]
        self.assert_rejected(rows)

    def test_wrong_sql_index_selection_discards_all(self):
        rows = self.f.rows()
        for row in rows:
            if '1' in row[8]:
                row[8]['1'] = copy.deepcopy(self.f.objects[self.f.page_a])
                if self.f.cert['rules'][row[0]]['origin_stage'] == 1:
                    row[1] = str(self.f.page_a)
        self.assert_rejected(rows)

    def test_foreign_downstream_when_parent_empty_discards_all(self):
        self.assert_rejected(self.f.rows(), inputs=dict(self.f.inputs, title='unmatched'))

    def test_later_wrong_root_side_origin_discards_all(self):
        rows = self.f.rows(); rows[6][1] = str(self.f.page_b)
        self.assert_rejected(rows)

    def test_later_invalid_UUID_discards_all(self):
        rows = self.f.rows(); rows[-1][3] = 'invalid-edge'
        self.assert_rejected(rows)

    def test_later_wrong_type_module_or_primitive_discards_all(self):
        rows = self.f.rows(); rows[-1][5] = 'foreign.module'
        self.assert_rejected(rows)

    def test_later_context_property_conflict_discards_all(self):
        rows = self.f.rows(); rows[-1][8]['1']['props']['archetype']['bucket'] = 'changed'
        self.assert_rejected(rows)

    def test_later_changed_arity_discards_all(self):
        rows = self.f.rows(); rows[-1][7] = 2
        self.assert_rejected(rows)

    def test_row_cap_rejects_before_payload(self):
        self.assert_rejected(self.f.rows(), limit=7)

    def test_later_native_binding_failure_discards_prepared_keys(self):
        result = self.execute(self.f.rows(), bind_failure='NATIVE_4_pairs')
        self.assertIn('error', result)
        self.assertNotIn('puts', result)
        self.assertFalse(any(c[0] == 'load_full' for c in self.calls))
        owner, state, mem = self.drain(result)
        self.assertEqual(mem._query_cache, {})
        self.assertEqual(mem.__raw_mem__, {})

    def test_cancel_after_payload_does_not_publish(self):
        result = self.execute(self.f.rows(), cancel_after_payload=True)
        self.assertIs(result.get('cancelled'), True)
        owner, state, mem = self.drain(result)
        self.assertEqual(mem._query_cache, {})
        self.assertEqual(mem.__raw_mem__, {})

    def test_stale_and_cancelled_owner_drop_result(self):
        result = self.execute(self.f.rows())
        for flags in ({'stale': True}, {'cancelled': True}):
            with self.subTest(**flags):
                owner, state, mem = self.drain(result, **flags)
                self.assertEqual(owner.counts['stale'], 1)
                self.assertEqual(mem._query_cache, {})
                self.assertEqual(mem.__raw_mem__, {})

    def test_cache_capacity_rejects_before_any_put(self):
        result = self.execute(self.f.rows())
        initial = {('prior', i): i for i in range(4087)}
        owner, state, mem = self.drain(result, initial_cache=initial)
        self.assertEqual(mem._query_cache, initial)
        self.assertEqual(mem.cache_puts, [])
        self.assertEqual(mem.__raw_mem__, {})

    def test_invalid_cached_selected_source_blocks_publication(self):
        result = self.execute(self.f.rows())
        fake = SimpleNamespace(is_populated=lambda: True, archetype=object())
        owner, state, mem = self.drain(result, cached={self.f.page_b: fake})
        self.assertEqual(owner.counts['tree_declines'], 1)
        self.assertEqual(mem.cache_puts, [])
        self.assertEqual(mem.__raw_mem__, {})

    def test_sql_filtered_five_reads_keep_one_ID_and_payload_stage(self):
        self.cert['path_filtering'] = 'sql'
        result = self.execute(self.f.sql_filtered_rows())
        self.assertNotIn('error', result)
        self.assertNotIn('declined', result)
        self.assertEqual(result['path_count'], 5)
        self.assertEqual(len(result['puts']), 10)
        self.assertEqual(len([c for c in self.calls if c[0] == 'rows_batch']), 1)
        self.assertEqual(len([c for c in self.calls if c[0] == 'load_full']), 1)
        bound = dict(self.bindings)
        self.assertEqual(bound['NATIVE_2_pairs'], {'origin': (str(self.f.page_b),), 'h1np0v': 'chosen'})
        self.assertEqual(bound['NATIVE_3_pairs'], {'origin': (str(self.f.root),), 'h1np0v': 'second-bucket'})
        owner, state, mem = self.drain(result)
        self.assertEqual(owner.counts['completed'], 1)
        self.assertEqual(owner.counts['published_paths'], 5)
        self.assertEqual(len(mem._query_cache), 10)

    def test_sql_filtered_nonmatching_row_discards_all_not_fake_empty(self):
        self.cert['path_filtering'] = 'sql'
        rows = self.f.rows()[:4] + [self.f.row(2, self.f.rejected_section), self.f.row(3, self.f.asset)]
        self.assert_rejected(rows)

    def test_sql_filtered_prefilter_arity_discards_all(self):
        self.cert['path_filtering'] = 'sql'
        rows = self.f.sql_filtered_rows(); rows[4][7] = 2
        self.assert_rejected(rows)

    def test_sql_filtered_empty_parent_has_no_descendant_puts(self):
        self.cert['path_filtering'] = 'sql'
        result = self.execute([self.f.row(0), self.f.row(1, self.f.config)])
        self.assertNotIn('error', result)
        self.assertEqual(result['path_count'], 2)
        self.assertEqual(len(result['puts']), 4)
        self.assertFalse(any(name.startswith(('NATIVE_2_', 'NATIVE_3_', 'NATIVE_4_')) for name, _ in self.bindings))
        owner, state, mem = self.drain(result)
        self.assertEqual(owner.counts['published_paths'], 2)
        self.assertEqual(state.submitted, {self.f.config})

    def test_sql_filtered_one_unique_parent_does_not_bind_index_one(self):
        self.cert['path_filtering'] = 'sql'
        result = self.execute([self.f.row(0, self.f.page_b), self.f.row(1, self.f.config)])
        self.assertNotIn('error', result)
        self.assertEqual(result['path_count'], 2)
        self.assertEqual(len(result['puts']), 4)
        self.assertFalse(any(name.startswith(('NATIVE_2_', 'NATIVE_3_', 'NATIVE_4_')) for name, _ in self.bindings))

    def test_sql_filtered_wrong_downstream_selection_discards_all(self):
        self.cert['path_filtering'] = 'sql'
        rows = self.f.sql_filtered_rows()
        for row in rows:
            if '1' in row[8]:
                row[8]['1'] = copy.deepcopy(self.f.objects[self.f.page_a])
                if self.f.cert['rules'][row[0]]['origin_stage'] == 1:
                    row[1] = str(self.f.page_a)
        self.assert_rejected(rows)

    def test_sql_filtered_missing_branch_discards_all(self):
        self.cert['path_filtering'] = 'sql'
        self.assert_rejected([r for r in self.f.sql_filtered_rows() if r[0] != 3])


if __name__ == '__main__':
    unittest.main()
