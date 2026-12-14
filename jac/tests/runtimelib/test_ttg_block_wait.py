"""Optional demand join: exact identity, owner publication and native fallback."""
import threading
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from types import SimpleNamespace
from uuid import UUID
from unittest.mock import patch

from jaclang.runtime.ttg_access_plan import BackgroundSQLRun, _background_wait_keys


class BlockWaitTests(unittest.TestCase):
    def make(self, enabled=True):
        class Mem:
            def __init__(self):
                self._lock = threading.RLock()
                self._raw_lock = threading.RLock()
                self._query_cache = {}
                self.__raw_mem__ = {}
                self.store = SimpleNamespace(in_txn=lambda: True)
                self.put_threads = []
            def query_cache_put(self, key, value):
                self.put_threads.append(threading.get_ident())
                self._query_cache[key] = value
            def store_raw(self, key, value):
                self.__raw_mem__[key] = value
        state = SimpleNamespace(ctx=SimpleNamespace(mem=Mem()), fusion={},
                                submitted=set(), max_length=2048, errors=[], block_wait=enabled)
        run = BackgroundSQLRun(state)
        key = ('ttg_compiled_pairs_v1', (UUID(int=1),), ('shape',), 'actor')
        return run, key

    def pending(self, run, key, future):
        record = dict(cancel=threading.Event(), epoch=run.mem._query_cache,
                      key=('region',), wait_keys={key: key}, whole_finite=True)
        run.pending[future] = record
        return record

    def result(self, key):
        return dict(puts=[(key, ((), ()))], loaded={}, coverage=[])

    def test_wait_until_worker_cleanup_and_publish_on_owner(self):
        run, key = self.make()
        entered, release = threading.Event(), threading.Event()
        def worker():
            entered.set()
            self.assertTrue(release.wait(5))
            return self.result(key)
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(worker)
            self.assertTrue(entered.wait(5))
            self.pending(run, key, future)
            # Signal from a helper only after owner enters Future.result.
            original = future.result
            def joined(*args, **kwargs):
                self.assertNotIn(key, run.mem._query_cache)
                release.set()
                return original(*args, **kwargs)
            with patch.object(future, 'result', side_effect=joined):
                # drain also calls result, now after completion but before publication.
                run.wait_for_query(key)
        self.assertIn(key, run.mem._query_cache)
        self.assertEqual(run.mem.put_threads, [threading.get_ident()])
        self.assertEqual(run.counts['block_wait_count'], 1)
        self.assertEqual(run.counts['block_wait_ready'], 1)
        self.assertEqual(run.counts['completed'], 1)

    def test_default_false_and_unrelated_keys_never_join(self):
        for enabled in (False, True):
            run, key = self.make(enabled)
            future = Future()
            self.pending(run, key, future)
            with patch.object(future, 'result', side_effect=AssertionError('Unexpected wait')):
                for other in (('ttg_compiled_pairs_v1', (UUID(int=2),), ('shape',), 'actor'),
                              ('ttg_compiled_pairs_v1', (UUID(int=1),), ('other',), 'actor'),
                              ('ttg_compiled_pairs_v1', (UUID(int=1),), ('shape',), 'other')):
                    run.wait_for_query(other)
                if not enabled:
                    run.wait_for_query(key)
            self.assertEqual(run.counts['block_wait_count'], 0)

    def test_stale_cancelled_closed_and_nonowner_never_join(self):
        for mode in ('epoch', 'cancel', 'closed', 'exporting', 'draining', 'owner', 'txn'):
            run, key = self.make()
            future = Future()
            record = self.pending(run, key, future)
            if mode == 'epoch': run.mem._query_cache = {}
            elif mode == 'cancel': record['cancel'].set()
            elif mode == 'owner': run.owner = -1
            elif mode == 'txn': run.mem.store.in_txn = lambda: False
            else: setattr(run, mode, True)
            with patch.object(future, 'result', side_effect=AssertionError('Unexpected wait')):
                run.wait_for_query(key)
            self.assertEqual(run.counts['block_wait_count'], 0)

    def test_worker_failure_decline_overflow_and_missing_coverage_fall_back(self):
        for outcome in ('exception', 'cancelled', 'overflow', 'declined', 'error', 'absent'):
            run, key = self.make()
            future = Future()
            self.pending(run, key, future)
            if outcome == 'exception': future.set_exception(ValueError('worker failed'))
            elif outcome == 'absent': future.set_result(dict(puts=[], loaded={}, coverage=[]))
            else: future.set_result({outcome: 'failed'})
            run.wait_for_query(key)
            self.assertNotIn(key, run.mem._query_cache)
            self.assertEqual(run.counts['block_wait_fallback'], 1)

    def test_epoch_change_while_waiting_rejects_result(self):
        run, key = self.make()
        future = Future()
        self.pending(run, key, future)
        def result():
            run.mem._query_cache = {}
            return self.result(key)
        with patch.object(future, 'result', side_effect=result), patch.object(future, 'done', return_value=True):
            run.wait_for_query(key)
        self.assertNotIn(key, run.mem._query_cache)
        self.assertEqual(run.counts['stale'], 1)

    def test_publication_capacity_and_already_cached(self):
        run, key = self.make()
        run.mem._query_cache.update({i: i for i in range(4096)})
        future = Future(); future.set_result(self.result(key))
        self.pending(run, key, future)
        run.wait_for_query(key)
        self.assertNotIn(key, run.mem._query_cache)
        self.assertEqual(run.counts['native_declines'], 1)
        run.mem._query_cache[key] = ((), ())
        run.wait_for_query(key)
        self.assertEqual(run.counts['block_wait_count'], 1)

    def test_keys_bind_entry_origin_actor_and_exact_shapes(self):
        base = dict(origin=str(UUID(int=1)), root=str(UUID(int=2)), actor='actor',
                    walker={}, node={}, locals={}, local_origins={'other': UUID(int=3)})
        tree = dict(base, tree={'kind':'output_tree'}, tree_shape=(('edge','node',2),), graph_shapes={1: (('edge','node',1),)})
        self.assertEqual(set(_background_wait_keys(tree)), set([
            ('ttg_compiled_pairs_v1', (UUID(int=1),), (('edge','node',2),), 'actor'),
            ('ttg_compiled_pairs_v1', (UUID(int=1),), (('edge','node',1),), 'actor')]))
        demands = [dict(id=i, access_kind='graph_query', path=p) for i,p in enumerate([
            {'origin':'here'}, {'origin':'root'}, {'origin':'local', 'local_name':'other'}])]
        finite = dict(base, tree=None, program={'demands':demands}, shapes={i: (('edge','node',2),) for i in range(3)})
        self.assertEqual({k[1][0] for k in _background_wait_keys(finite)}, {UUID(int=i) for i in (1,2,3)})

    def test_empty_predicates_match_native_without_changing_publication_alias(self):
        shape = (("edge", "node", 2, ()),)
        job = dict(origin=str(UUID(int=1)), root=None, actor=None, tree={},
                   graph_shapes={0:shape}, tree_shape=None)
        keys = _background_wait_keys(job)
        native = ('ttg_compiled_pairs_v1', (UUID(int=1),), (("edge", "node", 2),), None)
        published = ('ttg_compiled_pairs_v1', (UUID(int=1),), shape, None)
        self.assertEqual(keys, {native: published})
        run, _ = self.make()
        future = Future(); future.set_result(self.result(published))
        self.pending(run, native, future)['wait_keys'] = keys
        run.wait_for_query(native)
        self.assertEqual(run.counts['block_wait_ready'], 1)
        self.assertNotIn(native, run.mem._query_cache)
        self.assertIn(published, run.mem._query_cache)

    def test_actual_sql_resolver_records_demand_before_join_and_uses_published_result(self):
        from jaclang.data import query_planner as planner
        from jaclang.runtime import ttg_templates
        run, key = self.make()
        run.mem.read_barrier = lambda: None
        run.mem.query_cache_get = lambda k: run.mem._query_cache.get(k)
        observed = []
        profile = SimpleNamespace(access=lambda k: observed.append(k) or "observation",
                                  hit=lambda token,k: observed.append(token))
        future = Future(); future.set_result(self.result(key))
        self.pending(run, key, future)
        original = future.result
        def joined():
            self.assertEqual(observed[0], key)
            return original()
        with patch.object(planner, 'access_gated', return_value=False), \
             patch.object(planner, '_acl_pushdown_root', return_value='actor'), \
             patch.object(ttg_templates, 'cache_key', return_value=key), \
             patch.object(future, 'result', side_effect=joined):
            result = planner._sql_pairs(run.mem, [UUID(int=1)], SimpleNamespace(hops=[1]), 1,
                                        (profile, None, []))
        self.assertEqual(result, ([], []))
        self.assertEqual(observed, [key, 'observation'])
        self.assertEqual(run.counts['block_wait_ready'], 1)

    def test_actual_topology_resolver_joins_before_payload_materialization(self):
        from jaclang.data import query_planner as planner
        from jaclang.runtime import ttg_templates
        run, key = self.make()
        future = Future(); future.set_result(self.result(key))
        self.pending(run, key, future)
        origin = SimpleNamespace(persistent=True, ensure_id=lambda: UUID(int=1))
        with patch.object(planner, 'access_gated', return_value=False), \
             patch.object(planner, 'origin_anchors', return_value=[origin]), \
             patch.object(planner, 'anchor_key', return_value=UUID(int=1)), \
             patch.object(planner, '_topology_node_ids', return_value=[UUID(int=2)]), \
             patch.object(planner, '_acl_pushdown_root', return_value='actor'), \
             patch.object(ttg_templates, 'cache_key', return_value=key):
            result = planner._resolve_pairs(run.mem, SimpleNamespace(hops=[1]), 1)
        self.assertTrue(result[3])
        self.assertIn(key, run.mem._query_cache)
        self.assertEqual(run.counts['block_wait_ready'], 1)

    def test_toml_default_enabled_and_explicit_override(self):
        from jaclang.project.config import JacConfig, RunConfig
        self.assertTrue(RunConfig().ttg_block_wait)
        for text in ('', '[run]\n'):
            self.assertTrue(JacConfig.from_toml_str(text).run.ttg_block_wait)
        for enabled in (False, True):
            cfg = JacConfig.from_toml_str('[run]\nttg_block_wait='+str(enabled).lower()+'\n')
            self.assertIs(cfg.run.ttg_block_wait, enabled)

    def test_off_remains_inactive_with_default_wait_enabled(self):
        from jaclang.project.config import JacConfig
        from jaclang.runtime.ttg_dependency_prefetch import configured_dependency_prefetch
        cfg = JacConfig.from_toml_str('[run]\nprefetching="none"\n')
        self.assertTrue(cfg.run.ttg_block_wait)
        with configured_dependency_prefetch(SimpleNamespace(), cfg) as run:
            self.assertIsNone(run)


if __name__ == '__main__':
    unittest.main()
