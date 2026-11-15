"""DB-free compiler, ownership, queue and cancellation contracts."""
import unittest
from concurrent.futures import Future
from threading import Event, get_ident
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

from jaclang.compiler.frontend.parser.frontend import parse
from jaclang.compiler.frontend import unitree as u
from jaclang.runtime.ttg_access_plan import (
    compile_access_plan, BackgroundSQLRun, _background_pool, _background_work, _background_submit,
)


def program(source):
    module, failed = parse(source, 'background_contract.jac')
    assert not failed
    arch = next(a for a in module.body if isinstance(a, u.Archetype) and a.name.value == 'W')
    return compile_access_plan(arch)['background_sql']


class BackgroundCompilerTests(unittest.TestCase):
    def test_emitted_bounded_and_exact_native_statement(self):
        result = program('node A {} node B {} edge E {} walker W { can run with A entry { visit [here->:E:->[?:B]]; } }')
        demand = result['programs']['run:-1']['demands'][0]
        self.assertEqual(demand['scheduling'], 'visit_projection')
        for mode in ('gated', 'open'):
            templates = demand['templates'][mode]
            self.assertEqual(templates['execute']['sql'], templates['native']['sql'] + ' LIMIT 2049')
            self.assertIn(['origin', 'text[]', False], templates['execute']['slots'])
        self.assertIn('root_id', demand['templates']['gated']['execute']['sql'])

    def test_native_condition_hooks_keep_local_binding_and_distinct_region(self):
        result = program('node A {} node B {} edge E {} walker W { can run with A entry { x = opaque(); if x { report [root->:E:->[?:B]]; } } }')
        self.assertFalse(result['programs']['run:-1']['demands'])
        self.assertTrue(any(p['demands'] for k,p in result['programs'].items() if k != 'run:-1'))

    def test_singleton_prefix_is_not_substituted_for_all_origins(self):
        result = program('node A {} walker W { can run with A entry { x = [here-->][0]; report [x-->]; } }')
        demands = result['programs']['run:-1']['demands']
        self.assertTrue(all(not d['path'].get('singletons') for d in demands))

    def test_opaque_effect_does_not_hoist_later_access(self):
        result = program('node A {} walker W { can run with A entry { opaque(); report [here-->]; } }')
        self.assertFalse(result['programs']['run:-1']['demands'])

    def test_original_counter_and_cancellation_are_not_simulated(self):
        result = program('node A { has value: int; } edge E {} walker W { has visited: int = 0; can run with A entry { self.visited += 1; report here.value; if self.visited >= 32 { disengage; } visit [->:E:->]; } }')
        demand = result['programs']['run:-1']['demands'][0]
        self.assertTrue(demand['recurrence'])
        self.assertIn('WITH RECURSIVE', demand['linear']['open']['sql'])
        self.assertFalse(demand['guards'])

    def test_unknown_helper_prevents_recurrence_certificate(self):
        result = program('node A {} edge E {} walker W { can run with A entry { opaque(); visit [->:E:->]; } }')
        self.assertFalse(result['programs']['run:-1']['demands'])


class BackgroundMailboxTests(unittest.TestCase):
    def fake_run(self):
        import threading
        class Mem:
            _raw_lock = threading.RLock()
            _lock = threading.RLock()
            _query_cache = {}
            __raw_mem__ = {}
            __mem__ = {}
            store = SimpleNamespace(in_txn=lambda: True)
            def query_cache_put(self,k,v): self._query_cache[k] = v
            def store_raw(self,k,v): self.__raw_mem__[k] = v
        state = SimpleNamespace(ctx=SimpleNamespace(mem=Mem()), fusion={},
                                submitted=set(), max_length=2, errors=[])
        run = BackgroundSQLRun(state)
        return run, state

    def test_completed_result_only_published_by_owner_and_same_epoch(self):
        run,state = self.fake_run()
        uid = UUID(int=1)
        f = Future(); f.set_result(dict(puts=[(('path',), ('empty',))], loaded={uid:'row'}))
        run.pending[f] = dict(cancel=Event(), epoch=run.mem._query_cache, key=('region',))
        run.drain()
        self.assertEqual(run.mem._query_cache[('path',)], ('empty',))
        self.assertIn(uid, state.submitted)
        self.assertEqual(run.counts['completed'], 1)
        run.invalidate()
        self.assertNotIn(uid, run.mem.__raw_mem__)

    def test_epoch_mismatch_rejects_entire_path_and_payload(self):
        run,state = self.fake_run()
        f = Future(); f.set_result(dict(puts=[(('bad',), 1)], loaded={UUID(int=2):'row'}))
        run.pending[f] = dict(cancel=Event(), epoch={}, key=('old',))
        run.drain()
        self.assertNotIn(('bad',), run.mem._query_cache)
        self.assertFalse(state.submitted)
        self.assertEqual(run.counts['stale'], 1)

    def test_close_cancels_queued_future_and_suppresses_publication(self):
        run,state = self.fake_run()
        f = Future(); cancel = Event()
        run.pending[f] = dict(cancel=cancel)
        run.close()
        self.assertTrue(f.cancelled())
        self.assertTrue(cancel.is_set())
        self.assertIsNone(run.mem._ttg_background_sql)
        run.drain()
        self.assertFalse(state.submitted)

    def test_overflow_is_not_a_partial_cache(self):
        run,state = self.fake_run()
        f = Future(); f.set_result(dict(overflow=True))
        run.pending[f] = dict(cancel=Event(), epoch=run.mem._query_cache)
        run.drain()
        self.assertFalse(state.submitted)
        self.assertEqual(run.counts['native_declines'], 1)

    def test_failed_future_is_a_recorded_miss_not_business_exception(self):
        run,state = self.fake_run()
        f = Future(); f.set_exception(RuntimeError('worker unexpectedly failed'))
        run.pending[f] = dict(cancel=Event(), epoch=run.mem._query_cache)
        run.drain()
        self.assertEqual(run.counts['worker_errors'], 1)
        self.assertIn('unexpectedly failed', state.errors[0])

    def test_pool_inspection_and_bounded_slots(self):
        pool, gate = _background_pool(1)
        self.assertTrue(gate.acquire(blocking=False))
        self.assertTrue(gate.acquire(blocking=False))
        self.assertFalse(gate.acquire(blocking=False))
        gate.release(); gate.release()
        self.assertIs(_background_pool(1)[0], pool)

    def test_cleanup_failure_discards_result_and_still_closes(self):
        calls = []
        class Reader:
            def __init__(self, **kw): pass
            def begin(self, isolation): calls.append('begin')
            def rows(self, sql, params):
                calls.append(sql)
                return [(123,)] if sql == 'SELECT pg_backend_pid()' else []
            def rollback(self): calls.append('rollback'); raise RuntimeError('rollback failure')
            def close(self): calls.append('close'); raise RuntimeError('close failure')
        job = dict(job_id='test:1', request_id='test', region=('read',), actor=None,
            snapshot='00000001-00000001-1', cancel=Event(), connection={},
            isolation='serializable', excluded=(), origin=str(UUID(int=1)), root=None,
            program=dict(demands=[]), walker={}, node={}, locals={}, local_origins={}, limit=1)
        with patch('jaclang.data.store.PgStore', Reader):
            result = _background_work(job)
        self.assertIn('cleanup failed', result['error'])
        self.assertIn('rollback failure', result['error'])
        self.assertIn('close failure', result['error'])
        self.assertEqual(calls[-2:], ['rollback', 'close'])

    def test_worker_expired_snapshot_is_a_miss_with_private_cleanup(self):
        calls = []
        class Reader:
            def __init__(self, **kw): pass
            def begin(self, isolation): pass
            def rows(self, sql, params):
                if sql.startswith('SET TRANSACTION SNAPSHOT'):
                    raise RuntimeError('invalid snapshot identifier')
                return []
            def rollback(self): calls.append('rollback')
            def close(self): calls.append('close')
        job = dict(job_id='test:2', request_id='test', region=('read',), actor=None,
            snapshot='00000001-00000001-1', cancel=Event(), connection={}, isolation='serializable')
        with patch('jaclang.data.store.PgStore', Reader):
            result = _background_work(job)
        self.assertIn('invalid snapshot identifier', result['error'])
        self.assertEqual(calls, ['rollback', 'close'])

    def test_private_store_never_checks_out_or_releases_pool_connection(self):
        from jaclang.data.store import PgStore, ConnInfo
        closed = []
        connection = SimpleNamespace(close=lambda: closed.append(True))
        def forbidden(*args, **kwargs):
            raise AssertionError('Private worker touched the shared connection pool')
        with patch('jaclang.data.pgpool.checkout', forbidden), \
             patch('jaclang.data.pgpool.release', forbidden), \
             patch('jaclang.data.pgload.connect', return_value=connection):
            store = PgStore(conninfo=ConnInfo(), use_pool=False)
            store._conn = store._connect()
            self.assertIs(store._conn, connection)
            store.close()
        self.assertEqual(closed, [True])

    def test_exporter_fault_is_visible_and_stays_native_fallback(self):
        from jaclang.data.store import PgStore, ConnInfo, TxnIsolation
        run,state = self.fake_run()
        state.cache_token = 'export-fault'
        run.mem.store = PgStore(conninfo=ConnInfo())
        run.mem._dirty = {}; run.mem._deleted = set(); run.mem._txn_changed = set()
        run.mem.read_barrier = lambda: None
        events = []
        with patch.object(PgStore, 'txn_isolation', return_value=TxnIsolation.SERIALIZABLE), \
             patch.object(PgStore, 'rows', side_effect=RuntimeError('export fault')), \
             patch('jaclang.runtime.ttg_access_plan.background_job_event', events.append):
            self.assertFalse(run._snapshot())
        self.assertEqual(run.counts['worker_errors'], 1)
        self.assertIn('export fault', state.errors[0])
        self.assertEqual(events[0]['phase'], 'export_failed')

    def test_only_exact_expired_snapshot_after_owner_cancel_is_a_miss(self):
        from jaclang.data.pgwire import PgWireError
        token = '00000001-00000001-1'
        cases = [('42704', 'snapshot "' + token + '" does not exist', '', True, True),
                 ('42704', 'snapshot "' + token + '" does not exist', '', False, False),
                 ('42704', 'snapshot "other" does not exist', '', True, False),
                 ('22023', 'invalid snapshot identifier: "bad"', '', True, False),
                 ('08006', 'connection failure', '', True, False),
                 ('XX000', 'internal error', '', True, False),
                 ('55000', 'could not import the requested snapshot', 'The source process with PID 123 is not running anymore.', True, True),
                 ('55000', 'could not import the requested snapshot', 'The source process with PID 123 is not running anymore.', False, False),
                 ('55000', 'could not import the requested snapshot', 'The source transaction is not running anymore.', True, False),
                 ('55000', 'other failure', 'The source process with PID 123 is not running anymore.', True, False)]
        for code,message,detail,cancelled,expected in cases:
            with self.subTest(code=code, message=message, cancelled=cancelled):
                cancel = Event(); calls = []
                class Reader:
                    def __init__(self, **kw): pass
                    def begin(self, isolation):
                        if cancelled: cancel.set()
                    def rows(self, sql, params):
                        if sql.startswith('SET TRANSACTION SNAPSHOT'):
                            raise PgWireError({'C':code,'M':message,'D':detail})
                        return []
                    def rollback(self): calls.append('rollback')
                    def close(self): calls.append('close')
                job = dict(job_id='test:cancel', request_id='test', region=('read',), actor=None,
                    snapshot=token, cancel=cancel, connection={}, isolation='serializable')
                with patch('jaclang.data.store.PgStore', Reader):
                    result = _background_work(job)
                self.assertEqual(result.get('cancelled', False), expected)
                self.assertEqual('error' in result, not expected)
                self.assertEqual(calls, ['rollback', 'close'])

    def test_pool_thread_birth_and_reuse_do_not_retain_native_context(self):
        from contextvars import ContextVar
        from concurrent.futures import ThreadPoolExecutor
        secret = ContextVar('background_test_actor', default=None)
        token = secret.set('native-private-request')
        cancel = Event(); cancel.set()
        job = dict(job_id='birth', request_id='native', region=('read',), actor=None,
                   snapshot='00000001-00000001-1', isolation='serializable', cancel=cancel)
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                self.assertTrue(_background_submit(pool, job).result(timeout=5)['cancelled'])
                # Inspect the reused thread's baseline context, outside our job
                # Context.run wrapper: it must not hold the originating actor.
                self.assertIsNone(pool.submit(secret.get).result(timeout=5))
        finally:
            secret.reset(token)


if __name__ == '__main__':
    unittest.main()
