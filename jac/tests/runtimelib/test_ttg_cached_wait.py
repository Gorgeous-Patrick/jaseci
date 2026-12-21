"""Native query reuse at the VisitWeave wait and finite submission boundaries."""
from concurrent.futures import Future
from threading import Lock
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch, Mock
from uuid import UUID

from jaclang.data import query_planner as qp
from jaclang.data.sqlcompile import compile_query
from jaclang.runtime.graph_query import GraphQuery, QHop
from jaclang.runtime.ttg_access_plan import _finite_block_cached, _only_unbound_locals
from jaclang.runtime.ttg_sqlblock import BlockMember, BoundSQLBlock, SQLBlockTemplate
from jaclang.runtime.ttg_templates import cache_key
import test_ttg_block_wait as waits
import test_query_cache_by_origin as batches


A, B, C, D = [UUID(int=i) for i in range(1, 5)]


class CachedWaitTests(TestCase):
    def setUp(self):
        self.enterContext(patch.dict('os.environ', JAC_QUERY_CACHE_BY_ORIGIN='1',
                                     JAC_QUERY_CACHE='1'))
        self.enterContext(patch.object(qp, 'access_gated', return_value=False))
        self.run_bg, _ = waits.BlockWaitTests.make(self)
        mem = self.mem = batches.Memory()
        mem._raw_lock = Lock()
        mem._lock = Lock()
        mem.__mem__, mem.__raw_mem__ = {}, {}
        mem._dirty, mem._deleted, mem._txn_changed = set(), set(), False
        mem.store.in_txn = lambda: True
        mem._ttg_background_sql = self.run_bg
        self.run_bg.mem = mem
        self.q = GraphQuery([], hops=[QHop(dir=2)])
        self.shape_key = cache_key(self.q, [A], None)
        self.future = Future()
        self.mem.store.rows.return_value = [(C, D, 1)]
        qp._sql_pairs(mem, [A, B], self.q, 1)
        self.mem.store.rows.side_effect = AssertionError('Unexpected foreground SQL')

    def pending(self, origin):
        key = cache_key(self.q, [origin], None)
        waits.BlockWaitTests.pending(self, self.run_bg, key, self.future)

    def test_native_batch_alias_precedes_pending_compiled_key(self):
        for tier in ('raw', 'loaded'):
            with self.subTest(tier=tier):
                self.pending(A)
                self.mem.__raw_mem__ = {C: object()} if tier == 'raw' else {}
                self.mem.__mem__ = {C: NS(is_populated=lambda: True)} if tier == 'loaded' else {}
                with patch.object(self.future, 'result', side_effect=AssertionError('Waited')):
                    self.assertEqual(qp._sql_pairs(self.mem, [A], self.q, 1), ([(C, D)], []))
                self.assertEqual(self.run_bg.counts['block_wait_count'], 0)
                self.assertNotIn(self.shape_key, self.mem._query_cache)

    def test_known_empty_skips_wait(self):
        self.pending(B)
        with patch.object(self.future, 'result', side_effect=AssertionError('Waited')):
            self.assertEqual(qp._sql_pairs(self.mem, [B], self.q, 1), ([], []))
        self.assertEqual(self.run_bg.counts['block_wait_count'], 0)

    def test_missing_payload_still_joins_even_with_native_ids(self):
        self.pending(A)
        self.future.set_result(dict(puts=[(self.shape_key, (((C, D),), ()))],
                                    coverage=[], loaded={}))
        self.assertEqual(qp._sql_pairs(self.mem, [A], self.q, 1), ([(C, D)], []))
        self.assertEqual(self.run_bg.counts['block_wait_ready'], 1)

    def test_topology_and_local_payload_need_no_wait(self):
        origin = NS(persistent=True, ensure_id=lambda: A)
        self.mem.__raw_mem__[C] = object()
        with patch.object(qp, 'origin_anchors', return_value=[origin]), \
             patch.object(qp, 'anchor_key', return_value=A), \
             patch.object(qp, '_topology_node_ids', return_value=[C]), \
             patch.object(self.run_bg, 'wait_for_query') as wait:
            self.assertTrue(qp._resolve_pairs(self.mem, self.q, 1)[3])
            wait.assert_not_called()

    def covered(self, ids=(A,), **opts):
        native = compile_query(self.q, 1)
        native.params.pop('origin')
        desc = dict(sql=native.sql, params=native.params, slots=[('origin', 'text[]', False)])
        demands = [dict(id=i, access_kind='graph_query',
                        path=dict(origin='local', local_name=str(i), hops=[{}]),
                        templates={'open': {'native': desc}}) for i in range(len(ids))]
        demands[-1].update(opts)
        members = tuple(BlockMember(str(i), 'test') for i in range(len(ids)))
        block = BoundSQLBlock(SQLBlockTemplate('source', 'block', members),
                              A, None, self.mem._query_cache, 'scope')
        return _finite_block_cached(self.mem, block, dict(demands=demands),
                                    {i: self.shape_key[2] for i in range(len(ids))},
                                    None, None, {str(i): v for i, v in enumerate(ids)})

    def test_entire_block_must_be_resident(self):
        self.assertFalse(self.covered())
        self.mem.__raw_mem__[C] = object()
        self.assertTrue(self.covered((A, B)))
        self.assertFalse(self.covered((A, D)))
        self.assertFalse(self.covered(guards=[(True, True)]))
        self.assertFalse(self.covered(linear={'open': {}}))
        self.assertFalse(self.covered(recurrence=True))
        self.assertFalse(self.covered(access_kind='lookup_by_id'))
        self.mem._deleted.add(C)
        self.assertFalse(self.covered())

    def test_compiled_alias_and_stale_coverage(self):
        self.mem._query_cache = {self.shape_key: ((), ())}
        self.assertTrue(self.covered())
        self.mem._query_cache[self.shape_key] = ((), ('unresolved',))
        self.assertFalse(self.covered())
        self.mem.query_cache_get = Mock(side_effect=self.invalidate)
        self.assertFalse(self.covered())

    def invalidate(self, key):
        self.mem._query_cache = {}
        return ((), ())

    def test_only_drop_entirely_unbound_local_programs(self):
        program = dict(demands=[dict(path=dict(origin='local', local_name='pages'))])
        self.assertTrue(_only_unbound_locals(program, {}))
        self.assertFalse(_only_unbound_locals(program, {'pages': A}))
        program['demands'].append(dict(path=dict(origin='here')))
        self.assertFalse(_only_unbound_locals(program, {}))
