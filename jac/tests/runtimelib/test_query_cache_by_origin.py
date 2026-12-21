"""Exercise the native one-hop planner and Session cache with scripted rows."""
from threading import Lock
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch, Mock
from uuid import UUID

from jaclang.data import query_planner as qp
from jaclang.data.store import TxnIsolation
from jaclang.runtime.graph_query import GraphQuery, QHop, QPred, QOrder
from jaclang.server.session import Session

A, B, C, D, E, F, G = (UUID(int=n) for n in range(1, 8))


class Memory:
    query_cache_get = Session.query_cache_get
    query_cache_put = Session.query_cache_put
    query_cache_put_batch = Session.query_cache_put_batch
    invalidate_query_cache = Session.invalidate_query_cache

    def __init__(self):
        self._query_cache_lock = Lock()
        self._query_cache = {}
        self.store = SimpleNamespace(promotions={}, rows=Mock(return_value=[]),
            txn_isolation=Mock(return_value=TxnIsolation.SNAPSHOT_READ_ONLY))

    def read_barrier(self):
        pass


class OriginCacheTests(TestCase):
    def setUp(self):
        self.enterContext(patch.dict('os.environ', JAC_QUERY_CACHE_BY_ORIGIN='1', JAC_QUERY_CACHE='1'))
        self.enterContext(patch.object(qp, 'access_gated', return_value=False))
        self.actor = self.enterContext(patch.object(qp, '_acl_pushdown_root', return_value=None))
        self.mem = Memory()
        self.rows = self.mem.store.rows

    def fetch(self, ids, name='x', **opts):
        q = GraphQuery([], hops=[QHop(dir=2, preds=[QPred('name', '==', name)])], **opts)
        return qp._sql_pairs(self.mem, ids, q, 1)[0]

    def test_order_shared_child_parallel_edges_and_empty(self):
        self.rows.return_value = [(D,E,1),(D,F,1),(D,G,2)]
        self.assertEqual(self.fetch([A,B,C]), [(D,E),(D,F),(D,G)])
        self.assertIn(', f0.ord FROM',self.rows.call_args.args[0])
        self.rows.side_effect = AssertionError('Missed a complete answer')
        self.assertEqual(self.fetch([B]), [(D,G)])
        self.assertEqual(self.fetch([C]), [])
        self.assertEqual(self.fetch([A]), [(D,E),(D,F)])
        self.assertEqual(self.fetch([A,B,C]), [(D,E),(D,F),(D,G)])

    def test_actor_filter_and_epoch(self):
        self.actor.return_value = str(C)
        self.fetch([A,B])
        self.fetch([A])
        self.assertEqual(self.rows.call_count, 1)
        self.fetch([A], name='y')
        self.actor.return_value = str(F)
        self.fetch([A])
        self.actor.return_value = str(C)
        self.mem.invalidate_query_cache()
        self.fetch([A])
        self.assertEqual(self.rows.call_count, 4)

    def test_no_partial_publication(self):
        def interrupted():
            yield D,E,1
            raise RuntimeError('interrupted cursor')
        self.rows.return_value = interrupted()
        with self.assertRaises(RuntimeError):
            self.fetch([A,B])
        self.assertFalse(self.mem._query_cache)
        self.rows.return_value = [(D,E,3)]
        with self.assertRaises(ValueError):
            self.fetch([A,B])
        self.assertFalse(self.mem._query_cache)

    def test_invalidation_during_read(self):
        def lookup(*args):
            self.mem.invalidate_query_cache()
            return [(D,E,1)]
        self.rows.side_effect = lookup
        self.fetch([A,B])
        self.assertFalse(self.mem._query_cache)

    def test_no_alias_for_bounded_or_edge_only_or_duplicate(self):
        for opts in [dict(limit=1),dict(offset=1),dict(slc=slice(0,1)),dict(edges_only=True)]:
            self.mem.invalidate_query_cache()
            self.fetch([A,B], **opts)
            self.assertNotIn(', f0.ord FROM',self.rows.call_args.args[0])
            self.assertEqual(len(self.mem._query_cache),1)
        self.fetch([A,A])
        self.assertNotIn(', f0.ord FROM',self.rows.call_args.args[0])

    def test_switch_and_isolation(self):
        with patch.dict('os.environ', JAC_QUERY_CACHE_BY_ORIGIN='0'):
            self.fetch([A,B])
            self.fetch([A])
        self.assertEqual(self.rows.call_count,2)
        self.mem.invalidate_query_cache()
        self.mem.store.txn_isolation.return_value=TxnIsolation.READ_COMMITTED
        self.fetch([A,B])
        self.fetch([A])
        self.assertEqual(self.rows.call_count,4)

    def test_capacity_does_not_evict_to_insert_aliases(self):
        self.mem._query_cache.update(dict.fromkeys(range(4094)))
        self.fetch([A,B])
        self.assertEqual(len(self.mem._query_cache),4095)
        self.assertIn(0,self.mem._query_cache)

    def test_native_switch_disabled_and_no_acl_pushdown(self):
        with patch.dict('os.environ', JAC_QUERY_CACHE='off'):
            self.fetch([A, B])
            self.assertNotIn(', f0.ord FROM', self.rows.call_args.args[0])
            self.assertFalse(self.mem._query_cache)
        with patch.object(qp, 'access_gated', return_value=True):
            self.fetch([A, B])
            self.assertNotIn(', f0.ord FROM', self.rows.call_args.args[0])

    def test_no_alias_for_order_residual_or_multihop(self):
        for q, upto in (
            (GraphQuery([], hops=[QHop(dir=2)], order=[QOrder('name')]), 1),
            (GraphQuery([], hops=[QHop(dir=2, preds=[QPred('name', 'in', frozenset({'x'}))])]), 1),
            (GraphQuery([], hops=[QHop(dir=2), QHop(dir=2)]), 2),
            (GraphQuery([], hops=[QHop(dir=2), QHop(dir=2)]), 1),
        ):
            self.mem.invalidate_query_cache()
            qp._sql_pairs(self.mem, [A, B], q, upto)
            self.assertNotIn(', f0.ord FROM', self.rows.call_args.args[0])
            self.assertLessEqual(len(self.mem._query_cache), 1)
