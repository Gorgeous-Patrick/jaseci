"""Actual whole-finite worker and owner drain; fake Store, no private decoder.

Every result belongs to one selected three-access block. Invalid later branches
must discard earlier locally prepared puts and avoid payload/publication entirely.
Actual wire-plan semantics are checked by ttg_finite_block_native_check.py.
"""
from concurrent.futures import Future
from threading import Event, RLock
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID
import sys
import unittest

from jaclang.runtime import ttg_access_plan as background


class FiniteBlockWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not hasattr(sys, '_is_gil_enabled') or sys._is_gil_enabled():
            raise AssertionError('Accepted free-threaded GIL-off wrapper required')

    def setUp(self):
        self.origins = tuple(UUID(int=i) for i in (1, 2, 3))
        self.targets = tuple(UUID(int=i) for i in (11, 12, 13))
        self.edges = tuple(UUID(int=i) for i in (21, 22, 23))
        self.calls, self.events, self.bindings = [], [], []

    def row(self, slot, empty=False, ordinal=1, arity=1, origin=None):
        origin = self.origins[slot] if origin is None else origin
        if empty:
            return (slot, str(origin), None, None, None, None, None, None)
        return (slot, str(origin), str(self.targets[slot]), str(self.edges[slot]),
                'Node', 'test', ordinal, arity)

    def execute(self, rows, *, prepared_count=3):
        calls, bindings = self.calls, self.bindings
        whole = dict(ids=[1, 2, 3], templates={'open': {'name': 'WHOLE_BLOCK'}})
        demands = [dict(id=i + 1, access_kind='graph_query') for i in range(3)]
        job = dict(job_id='block:0', request_id='request:0', region=('reader',), actor=None,
                   snapshot='00000001-00000001-1', cancel=Event(), connection={},
                   isolation='serializable', excluded=(), origin=str(self.origins[0]), root=None,
                   walker={}, node={}, locals={}, local_origins={}, limit=2048,
                   profile_enabled=True,
                   shapes={i + 1: ('shape-' + str(i),) for i in range(3)},
                   program=dict(demands=demands, finite_block=whole))
        prepared = [dict(demand=demand, spec=dict(hops=[('Edge', 'Node', 1)]),
                         origin=origin, values={'origin': (str(origin),)},
                         descriptors={'native': {'name': 'NATIVE_' + str(i + 1)}},
                         compiled=SimpleNamespace(sql='SINGLE_' + str(i + 1), params={}))
                    for i, (demand, origin) in enumerate(zip(demands, self.origins))]

        class Reader:
            def __init__(self, **kwargs):
                calls.append(('open', kwargs))

            def rows_batch(self, statements, isolation=None):
                calls.append(('rows_batch', tuple(sql for sql, _ in statements)))
                result = []
                for sql, _ in statements:
                    if sql == 'SELECT pg_backend_pid()':
                        result.append([(123,)])
                    elif sql == 'WHOLE_BLOCK':
                        result.append(rows)
                    elif sql.startswith('SINGLE_'):
                        raise AssertionError('Whole block bypassed actual fused ID plan')
                    else:
                        result.append([])
                return result

            def load_full(self, ids, _batch_end=False):
                calls.append(('load_full', tuple(ids), _batch_end))
                return {uid: ('full-row', str(uid)) for uid in ids}

            def _finish_read_batch(self, statements):
                calls.append(('finish', tuple(statements)))

            def close(self):
                calls.append(('close',))

        def bind(descriptor, values):
            bindings.append((descriptor['name'], dict(values)))
            return SimpleNamespace(sql=descriptor['name'], params=dict(values))

        with patch('jaclang.data.store.PgStore', Reader), \
             patch.object(background, '_background_batch_demands', return_value=prepared[:prepared_count]), \
             patch('jaclang.runtime.ttg_templates.bind_template', side_effect=bind), \
             patch.object(background, 'background_job_event', self.events.append):
            result = background._background_work(job)
        if any(c[0] == 'open' for c in calls):
            self.assertEqual(calls[-2:], [('finish', ()), ('close',)])
        return result

    def drain(self, result, *, initial_cache=None):
        class Mem:
            def __init__(self):
                self._lock = RLock()
                self._query_cache, self.__raw_mem__, self.__mem__ = {}, {}, {}
                self.store = SimpleNamespace(in_txn=lambda: True)
                self.cache_puts = []

            def query_cache_put(self, key, value):
                # Same capacity-clear boundary as the real Session method.
                # The owner must decline before any such call can clear data.
                self.cache_puts.append((key, value))
                if len(self._query_cache) >= 4096:
                    self._query_cache.clear()
                self._query_cache[key] = value

            def store_raw(self, key, value):
                self.__raw_mem__[key] = value

        mem = Mem()
        mem._query_cache.update(initial_cache or {})
        state = SimpleNamespace(ctx=SimpleNamespace(mem=mem), fusion={}, submitted=set(),
                                max_length=2048, errors=[])
        owner = background.BackgroundSQLRun(state)
        future = Future()
        future.set_result(result)
        owner.pending[future] = dict(cancel=Event(), epoch=mem._query_cache,
                                     key=('region',), region=('reader',), job_id='block:0',
                                     whole_finite=True)
        owner.drain()
        return owner, state, mem

    def assert_no_publication(self, result, *, overflow=False):
        if overflow:
            self.assertIs(result.get('overflow'), True)
        else:
            self.assertIn('error', result)
        self.assertNotIn('puts', result)
        self.assertNotIn('loaded', result)
        self.assertFalse(any(c[0] == 'load_full' for c in self.calls))
        owner, state, mem = self.drain(result)
        self.assertEqual(mem._query_cache, {})
        self.assertEqual(mem.__raw_mem__, {})
        self.assertEqual(state.submitted, set())
        self.assertEqual(owner.counts['published_paths'], 0)
        self.assertEqual(owner.counts['published_payloads'], 0)
        self.assertEqual(owner.counts['native_declines' if overflow else 'worker_errors'], 1)
        for slot, origin in enumerate(self.origins):
            key = ('ttg_compiled_pairs_v1', (origin,), ('shape-' + str(slot),), None)
            self.assertIsNone(mem._query_cache.get(key))

    def valid_rows(self):
        return [self.row(i) for i in range(3)]

    def test_three_complete_accesses_use_one_ID_query_one_payload_then_publish_all(self):
        result = self.execute(self.valid_rows())
        self.assertNotIn('error', result)
        self.assertIs(result['profile_merged'], True)
        self.assertEqual(result['path_count'], 3)
        self.assertEqual(set(result['loaded']), set(self.targets))
        self.assertEqual([p[0] for p in result['profile_paths']], [1, 2, 3])
        self.assertTrue(all(p[1] == 0 for p in result['profile_paths']))
        statements = [c[1] for c in self.calls if c[0] == 'rows_batch']
        self.assertEqual(len(statements), 1)
        self.assertEqual(statements[0].count('WHOLE_BLOCK'), 1)
        self.assertFalse(any(s.startswith('SINGLE_') for s in statements[0]))
        self.assertIn(('WHOLE_BLOCK', {f'block_origin_{i}': uid
                                      for i, uid in enumerate(self.origins)}), self.bindings)
        self.assertEqual([c for c in self.calls if c[0] == 'load_full'],
                         [('load_full', self.targets, True)])
        owner, state, mem = self.drain(result)
        self.assertEqual(owner.counts['completed'], 1)
        self.assertEqual(owner.counts['published_paths'], 3)
        self.assertEqual(len(mem._query_cache), 6)
        self.assertEqual(state.submitted, set(self.targets))

    def test_selected_empty_third_branch_gets_exact_empty_proof_not_omitted(self):
        result = self.execute([self.row(0), self.row(1), self.row(2, empty=True)])
        self.assertNotIn('error', result)
        owner, state, mem = self.drain(result)
        key = ('ttg_compiled_pairs_v1', (self.origins[2],), ('shape-2',), None)
        self.assertEqual(mem._query_cache[key], ((), ()))
        self.assertEqual(state.submitted, set(self.targets[:2]))
        self.assertEqual(owner.counts['published_paths'], 3)

    def test_three_explicit_empty_branches_are_complete(self):
        result = self.execute([self.row(i, empty=True) for i in range(3)])
        self.assertNotIn('error', result)
        self.assertEqual(result['loaded'], {})
        owner, state, mem = self.drain(result)
        self.assertEqual(owner.counts['published_paths'], 3)
        self.assertEqual(state.submitted, set())
        self.assertEqual(len(mem._query_cache), 6)

    def test_missing_third_branch_discards_all(self):
        self.assert_no_publication(self.execute(self.valid_rows()[:2]))

    def test_missing_third_required_binding_fails_before_private_store(self):
        result = self.execute(self.valid_rows(), prepared_count=2)
        self.assert_no_publication(result)
        self.assertFalse(any(c[0] == 'open' for c in self.calls))

    def test_invalid_UUID_in_later_target_discards_earlier_puts(self):
        rows = self.valid_rows()
        last = list(rows[-1]); last[2] = 'not-a-uuid'; rows[-1] = tuple(last)
        self.assert_no_publication(self.execute(rows))

    def test_invalid_UUID_in_later_edge_discards_earlier_puts(self):
        rows = self.valid_rows()
        last = list(rows[-1]); last[3] = 'not-a-uuid'; rows[-1] = tuple(last)
        self.assert_no_publication(self.execute(rows))

    def test_wrong_third_origin_discards_all(self):
        self.assert_no_publication(self.execute([self.row(0), self.row(1),
                                                self.row(2, origin=UUID(int=999))]))

    def test_duplicate_later_ordinal_discards_all(self):
        rows = [self.row(0), self.row(1), self.row(2, arity=2), self.row(2, arity=2)]
        self.assert_no_publication(self.execute(rows))

    def test_changed_later_arity_discards_all(self):
        rows = [self.row(0), self.row(1), self.row(2, arity=2),
                self.row(2, ordinal=2, arity=3)]
        self.assert_no_publication(self.execute(rows))

    def test_incomplete_later_cardinality_discards_all(self):
        self.assert_no_publication(self.execute([self.row(0), self.row(1), self.row(2, arity=2)]))

    def test_duplicate_third_empty_marker_discards_all(self):
        rows = [self.row(0), self.row(1), self.row(2, empty=True), self.row(2, empty=True)]
        self.assert_no_publication(self.execute(rows))

    def test_dirty_third_empty_marker_discards_all(self):
        rows = self.valid_rows()[:2]
        marker = list(self.row(2, empty=True)); marker[6] = 1
        self.assert_no_publication(self.execute(rows + [tuple(marker)]))

    def test_non_eight_column_later_row_discards_all(self):
        self.assert_no_publication(self.execute(self.valid_rows()[:2] + [self.row(2)[:7]]))

    def test_third_branch_overflow_discards_earlier_complete_branches(self):
        rows = self.valid_rows()[:2] + [self.row(2, ordinal=i + 1, arity=2049)
                                       for i in range(2049)]
        self.assert_no_publication(self.execute(rows), overflow=True)

    def assert_capacity_declined(self, result, initial_cache):
        owner, state, mem = self.drain(result, initial_cache=initial_cache)
        self.assertEqual(mem._query_cache, initial_cache)
        self.assertEqual(mem.cache_puts, [])
        self.assertEqual(mem.__raw_mem__, {})
        self.assertEqual(state.submitted, set())
        self.assertEqual(owner.covered, set())
        self.assertEqual(owner.counts['completed'], 0)
        self.assertEqual(owner.counts['published_paths'], 0)
        self.assertEqual(owner.counts['published_payloads'], 0)
        self.assertEqual(owner.counts['native_declines'], 1)

    def test_near_cache_capacity_declines_whole_block_before_any_put(self):
        result = self.execute(self.valid_rows())
        self.assertNotIn('error', result)
        self.assertEqual(len(result['puts']), 6)
        initial = {('unrelated', i): ('prior', i) for i in range(4091)}
        self.assert_capacity_declined(result, initial)

    def test_replacement_keys_at_full_boundary_may_conservatively_decline(self):
        result = self.execute(self.valid_rows())
        self.assertNotIn('error', result)
        # Even replacing existing keys would clear a full Session cache. The
        # conservative guard counts all puts and leaves every old value intact.
        initial = {key: ('old-value',) for key, _ in result['puts']}
        initial.update({('unrelated', i): ('prior', i) for i in range(4096 - len(initial))})
        self.assertEqual(len(initial), 4096)
        self.assert_capacity_declined(result, initial)

    def test_exact_capacity_fit_publishes_all_without_evicting_prior_keys(self):
        result = self.execute(self.valid_rows())
        initial = {('unrelated', i): ('prior', i) for i in range(4096 - len(result['puts']))}
        owner, state, mem = self.drain(result, initial_cache=initial)
        self.assertEqual(len(mem._query_cache), 4096)
        self.assertEqual({k: mem._query_cache[k] for k in initial}, initial)
        self.assertEqual(mem.cache_puts, result['puts'])
        for key, value in result['puts']:
            self.assertEqual(mem._query_cache[key], value)
        self.assertEqual(state.submitted, set(self.targets))
        self.assertEqual(owner.counts['completed'], 1)
        self.assertEqual(owner.counts['published_paths'], 3)
        self.assertEqual(owner.counts['native_declines'], 0)


if __name__ == '__main__':
    unittest.main()
