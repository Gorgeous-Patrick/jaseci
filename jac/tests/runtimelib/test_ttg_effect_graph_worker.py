"""Actual background worker and owner drain for a cross-ability SQLBlock.

Only the private database transport is fake. The production twelve-column row
proof, native-key construction and all-or-nothing owner publication run intact.
"""
from concurrent.futures import Future
import copy
import importlib.util
from pathlib import Path
import sys
from threading import Event, RLock
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import UUID

from jaclang.runtime import ttg_access_plan as background


_spec = importlib.util.spec_from_file_location('_effect_graph_rows_fixture',
    Path(__file__).with_name('test_ttg_effect_graph.py'))
_fixture = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_fixture)


class EffectGraphWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not hasattr(sys, '_is_gil_enabled') or sys._is_gil_enabled():
            raise AssertionError('Run with the free-threaded GIL-off wrapper')

    def setUp(self):
        self.fixture = _fixture.EffectGraphRowProofTests()
        self.fixture.setUp()
        self.calls, self.events, self.bindings = [], [], []
        self.cert = copy.deepcopy(self.fixture.cert)
        self.cert.update(traversal='effect_graph', templates={'open': {'name': 'WHOLE_GRAPH'}},
            native_rules={'open': {str(i): {name: dict(name=f'NATIVE_{i}_{name}',
                slots=[['origin', 'text[]', False]]) for name in ('typed', 'pairs')} for i in range(3)}})
        self.shapes = {i: ('native-shape', i) for i in range(3)}
        self.node_types = {name: type(name, (), {}) for name in self.fixture.bindings}

    def execute(self, rows, *, excluded=(), limit=2048, cancel_after_payload=False, bind_failure=None):
        job = dict(job_id='graph:0', request_id='request:0', region=('walker', 'entry'), actor=None,
            snapshot='00000001-00000001-1', cancel=Event(), connection={}, isolation='serializable',
            origin=str(self.fixture.root), root=str(self.fixture.root), walker={}, node={},
            locals={}, local_origins={}, limit=limit, excluded=excluded, shapes={},
            source_type='Root', source_module=self.fixture.module, program={'demands': []},
            tree=self.cert, graph_bindings=self.fixture.bindings, graph_shapes=self.shapes,
            sql_block_id='tree:multi', sql_block_instance_id='instance:1',
            sql_block_member_ids=('0', '1', '2'), sql_block_kind='output_tree')
        calls, bindings = self.calls, self.bindings

        class Reader:
            def __init__(self, **kwargs):
                calls.append(('open', kwargs))

            def rows_batch(self, statements, isolation=None):
                calls.append(('rows_batch', tuple(sql for sql, _ in statements)))
                return [[(123,)] if sql == 'SELECT pg_backend_pid()' else rows if sql == 'WHOLE_GRAPH' else []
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
            key=('root',), region=('walker', 'entry'), job_id='graph:0',
            tree_binding=(self.node_types['Root'], None),
            graph_binding=(self.node_types, self.fixture.bindings))
        owner.drain()
        return owner, state, mem

    def assert_rejected(self, rows):
        result = self.execute(rows)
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

    def test_one_ID_statement_one_payload_stage_whole_graph_published(self):
        result = self.execute(self.fixture.rows())
        self.assertNotIn('error', result)
        self.assertNotIn('declined', result)
        batches = [c[1] for c in self.calls if c[0] == 'rows_batch']
        self.assertEqual(len(batches), 1)
        self.assertEqual(batches[0].count('WHOLE_GRAPH'), 1)
        self.assertFalse(any(sql.startswith('NATIVE_') for sql in batches[0]))
        targets = (self.fixture.part, self.fixture.child, self.fixture.material)
        self.assertEqual([c for c in self.calls if c[0] == 'load_full'], [('load_full', targets, True)])
        self.assertEqual(result['path_count'], 5)  # Terminal marker is not a query.
        self.assertEqual(len(result['coverage']), 4)
        self.assertEqual(len(result['puts']), 15)
        owner, state, mem = self.drain(result)
        self.assertEqual(owner.counts['completed'], 1)
        self.assertEqual(owner.counts['published_paths'], 5)
        self.assertEqual(owner.counts['published_payloads'], 3)
        self.assertEqual(len(mem._query_cache), 15)
        self.assertEqual(state.submitted, set(targets))
        completed = [e for e in self.events if e['phase'] == 'completed']
        self.assertEqual(completed[0]['paths'], 5)
        self.assertEqual(completed[0]['sql_block_instance_id'], 'instance:1')

    def test_terminal_marker_never_publishes_empty_native_key(self):
        result = self.execute(self.fixture.rows())
        owner, state, mem = self.drain(result)
        for rid in self.shapes:
            key = ('ttg_compiled_pairs_v1', (self.fixture.material,), self.shapes[rid], None)
            self.assertNotIn(key, mem._query_cache)
        actual_empty = ('ttg_compiled_pairs_v1', (self.fixture.child,), self.shapes[2], None)
        self.assertEqual(mem._query_cache[actual_empty], ((), ()))

    def test_empty_seed_publishes_only_the_queried_rule(self):
        result = self.execute([self.fixture.row(self.fixture.root, 'Root', 0)])
        self.assertEqual(result['path_count'], 1)
        self.assertEqual(result['loaded'], {})
        owner, state, mem = self.drain(result)
        self.assertEqual(len(mem._query_cache), 3)
        self.assertEqual(state.submitted, set())

    def test_excluded_payload_keeps_complete_path_proofs(self):
        result = self.execute(self.fixture.rows(), excluded=(self.fixture.part,))
        self.assertEqual(set(result['loaded']), {self.fixture.child, self.fixture.material})
        self.assertEqual(len(result['puts']), 15)

    def test_missing_later_branch_discards_earlier_complete_paths(self):
        rows = self.fixture.rows(); del rows[4]
        self.assert_rejected(rows)

    def test_missing_terminal_proof_discards_all(self):
        self.assert_rejected(self.fixture.rows()[:-1])

    def test_later_wrong_property_type_discards_all(self):
        rows = self.fixture.rows(); rows[-1][7]['archetype']['mass'] = True
        self.assert_rejected(rows)

    def test_target_source_identity_disagreement_discards_all(self):
        rows = self.fixture.rows(); rows[-1][7]['archetype']['mass'] = 8
        self.assert_rejected(rows)

    def test_later_invalid_edge_UUID_discards_all(self):
        rows = self.fixture.rows(); rows[2][2] = 'not-a-uuid'
        self.assert_rejected(rows)

    def test_incomplete_cardinality_discards_all(self):
        rows = self.fixture.rows(); rows[2][6] = 2
        self.assert_rejected(rows)

    def test_reachable_cycle_preserves_back_edge_and_loads_payload_once(self):
        rows = self.fixture.rows()
        rows[3] = self.fixture.row(self.fixture.child, 'Part', 1, self.fixture.part, 'Part', edge=104)
        result = self.execute(rows)
        targets = (self.fixture.part, self.fixture.child, self.fixture.material)
        self.assertEqual([c for c in self.calls if c[0] == 'load_full'], [('load_full', targets, True)])
        owner, state, mem = self.drain(result)
        self.assertEqual(owner.counts['published_paths'], 5)
        self.assertEqual(state.submitted, set(targets))
        key = ('ttg_compiled_pairs_v1', (self.fixture.child,), self.shapes[1], None)
        self.assertEqual(mem._query_cache[key], (((self.fixture.part, UUID(int=104)),), ()))

    def test_disconnected_cycle_discards_all(self):
        rows = self.fixture.rows()
        for src, dst in ((UUID(int=8), UUID(int=9)), (UUID(int=9), UUID(int=8))):
            rows.extend([self.fixture.row(src, 'Part', 1, dst, 'Part'),
                         self.fixture.row(src, 'Part', 2)])
        self.assert_rejected(rows)

    def test_later_native_binding_failure_discards_prepared_puts(self):
        result = self.execute(self.fixture.rows(), bind_failure='NATIVE_2_pairs')
        self.assertIn('error', result)
        self.assertNotIn('puts', result)
        self.assertFalse(any(c[0] == 'load_full' for c in self.calls))
        owner, state, mem = self.drain(result)
        self.assertEqual(mem._query_cache, {})
        self.assertEqual(mem.__raw_mem__, {})

    def test_row_cap_failure_discards_all(self):
        result = self.execute(self.fixture.rows(), limit=5)
        self.assertIn('declined', result)
        self.assertFalse(any(c[0] == 'load_full' for c in self.calls))
        owner, state, mem = self.drain(result)
        self.assertEqual(mem._query_cache, {})
        self.assertEqual(mem.__raw_mem__, {})

    def test_cancel_after_payload_never_publishes(self):
        result = self.execute(self.fixture.rows(), cancel_after_payload=True)
        self.assertIs(result.get('cancelled'), True)
        owner, state, mem = self.drain(result)
        self.assertEqual(mem._query_cache, {})
        self.assertEqual(mem.__raw_mem__, {})

    def test_stale_or_cancelled_owner_never_publishes(self):
        result = self.execute(self.fixture.rows())
        for kwargs in ({'stale': True}, {'cancelled': True}):
            with self.subTest(**kwargs):
                owner, state, mem = self.drain(result, **kwargs)
                self.assertEqual(owner.counts['stale'], 1)
                self.assertEqual(mem._query_cache, {})
                self.assertEqual(mem.__raw_mem__, {})

    def test_cache_capacity_declines_before_first_put(self):
        result = self.execute(self.fixture.rows())
        initial = {('unrelated', i): i for i in range(4082)}
        owner, state, mem = self.drain(result, initial_cache=initial)
        self.assertEqual(mem._query_cache, initial)
        self.assertEqual(mem.cache_puts, [])
        self.assertEqual(mem.__raw_mem__, {})
        self.assertEqual(owner.counts['completed'], 0)

    def test_cached_source_with_custom_storage_blocks_all_publication(self):
        result = self.execute(self.fixture.rows())
        fake = SimpleNamespace(is_populated=lambda: True, archetype=object())
        owner, state, mem = self.drain(result, cached={self.fixture.part: fake})
        self.assertEqual(owner.counts['tree_declines'], 1)
        self.assertEqual(mem.cache_puts, [])
        self.assertEqual(mem.__raw_mem__, {})

    def test_missing_owner_source_type_proof_blocks_all_publication(self):
        result = self.execute(self.fixture.rows()); result.pop('source_types')
        owner, state, mem = self.drain(result)
        self.assertEqual(owner.counts['tree_declines'], 1)
        self.assertEqual(mem.cache_puts, [])
        self.assertEqual(mem.__raw_mem__, {})


if __name__ == '__main__':
    unittest.main()
