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
    _background_capture_type_facts, _background_batch_demands, _background_type_fact_key,
    warm_background_prefetch,
)
from jaclang.runtime.archetype import NodeArchetype, NodeAnchor


class TypeFactBase(NodeArchetype):
    pass


class TypeFactChild(TypeFactBase):
    pass


class TypeFactOther(NodeArchetype):
    pass


class TypeFactWalker:
    pass


class BackgroundTypeFactTests(unittest.TestCase):
    def loaded(self, cls, number):
        value = cls()
        anchor = NodeAnchor(archetype=value, edges=[])
        anchor.id = UUID(int=number)
        object.__getattribute__(value, '__dict__')['__jac__'] = anchor
        return anchor, value

    def capture(self, binding, value_class=TypeFactChild, present=True):
        anchor, value = self.loaded(value_class, 21)
        root, _ = self.loaded(TypeFactBase, 22)
        guard = ['node_isinstance', binding, 'TypeFactBase']
        program = {'demands': [{'guards': [(guard, True)]}]}
        mem = SimpleNamespace(__mem__={anchor.id: anchor} if present else {})
        facts = _background_capture_type_facts(program, TypeFactWalker(), anchor, root,
            mem, {'item':value}, {'target_id':anchor.id.hex}, {}, {}, {'item':anchor.id})
        return facts, anchor, root, guard

    def test_true_subclass_and_false_type_for_all_bound_origins(self):
        for binding in ({'origin':'here'}, {'origin':'root'},
                        {'origin':'local','local_name':'item'},
                        {'origin':'lookup','lookup_id':['field','self','target_id']}):
            with self.subTest(binding=binding):
                facts, anchor, root, _ = self.capture(binding)
                self.assertEqual(len(facts),1)
                self.assertIs(facts[0][2],True)
                if binding['origin']!='root':
                    facts, _, _, _ = self.capture(binding,TypeFactOther)
                    self.assertIs(facts[0][2],False)

    def test_missing_lookup_is_not_false(self):
        binding={'origin':'lookup','lookup_id':['field','self','target_id']}
        facts, _, _, _ = self.capture(binding,present=False)
        self.assertEqual(facts,())

    def test_unpopulated_lookup_does_not_get_or_materialize(self):
        anchor,_=self.loaded(TypeFactChild,23)
        stub=object.__new__(NodeAnchor);stub.id=anchor.id
        class Mem:
            __mem__={anchor.id:stub}
            def get(self,*args):raise AssertionError('Foreground Session.get')
        guard=['node_isinstance',{'origin':'lookup','lookup_id':['field','self','target_id']},'TypeFactBase']
        self.assertEqual(_background_capture_type_facts({'demands':[{'guards':[(guard,True)]}]},
            TypeFactWalker(),anchor,None,Mem(),{}, {'target_id':anchor.id.hex},{},{},{}),())

    def test_unsafe_getter_and_class_descriptor_never_execute(self):
        class Getter(TypeFactBase):
            def __getattribute__(self,name):raise AssertionError('User getter')
        class ClassDescriptor(TypeFactBase):
            @property
            def __class__(self):raise AssertionError('User class descriptor')
        for cls in (Getter,ClassDescriptor):
            with self.subTest(cls=cls):
                facts,_,_,_=self.capture({'origin':'local','local_name':'item'},cls)
                self.assertEqual(facts,())

    def test_false_guard_works_but_unknown_and_wrong_identity_decline(self):
        binding={'origin':'local','local_name':'item'}
        facts,anchor,root,guard=self.capture(binding,TypeFactOther)
        descriptor={'sql':'static','params':{},'slots':[['origin','text[]',False]]}
        demand=dict(guards=[(guard,False)],path={'origin':'here','hops':[]},
                    access_kind='graph_query',templates={'open':{'execute':descriptor,'native':descriptor}})
        job=dict(program={'demands':[demand]},actor=None,origin=str(anchor.id),root=str(root.id),
                 walker={},node={},locals={},local_origins={'item':anchor.id},type_facts=facts)
        with patch('jaclang.runtime.ttg_templates.bind_template',return_value='bound') as bind:
            self.assertEqual(len(_background_batch_demands(job,anchor,root)),1)
            self.assertEqual(bind.call_count,1)
            job['type_facts']=()
            self.assertEqual(_background_batch_demands(job,anchor,root),[])
            job['type_facts']=facts;job['local_origins']={'item':UUID(int=999)}
            self.assertEqual(_background_batch_demands(job,anchor,root),[])
            self.assertEqual(bind.call_count,1)

    def test_only_required_deduplicated_primitive_facts_cross_boundary(self):
        binding={'origin':'local','local_name':'item'}
        facts,anchor,root,guard=self.capture(binding)
        self.assertEqual(facts,((_background_type_fact_key(binding,'TypeFactBase',str(anchor.id))[0],str(anchor.id),True),))
        mem=SimpleNamespace(__mem__={anchor.id:anchor})
        program={'demands':[{'guards':[(guard,True),(guard,False)]}]}
        copied=_background_capture_type_facts(program,TypeFactWalker(),anchor,root,mem,
            {'item':anchor.archetype}, {},{},{},{'item':anchor.id})
        self.assertEqual(copied,facts)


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
    def test_server_startup_hook_prestarts_configured_workers(self):
        from jaclang.server.server import _warm_prefetch_policy
        import jaclang.runtime.ttg_access_plan as background
        cfg = SimpleNamespace(run=SimpleNamespace(
            prefetching='ttg_dependency', prefetch_limit=64, ttg_background_sql=True,
            async_prefetch='thread', ttg_prefetch_model='always', prefetch_workers=2))
        pools = {}
        try:
            with patch.dict(_warm_prefetch_policy.__globals__, {'get_config': lambda: cfg}), \
                 patch.object(background, '_background_pools', pools), \
                 patch.object(background, '_background_warmed', set()), \
                 patch('jaclang.data.pgload.connect', side_effect=AssertionError('Startup opened DB')):
                _warm_prefetch_policy()
                self.assertIn(2, pools)
                self.assertEqual(len(pools[2][0]._threads), 2)
                self.assertTrue(all(t.is_alive() for t in pools[2][0]._threads))
        finally:
            for pool, _ in pools.values():
                pool.shutdown(wait=True)

    def test_startup_prestarts_all_workers_once_without_inheriting_context(self):
        from contextvars import ContextVar
        from threading import Barrier
        import jaclang.runtime.ttg_access_plan as background
        secret = ContextVar('startup_actor', default=None)
        token = secret.set('private-startup-context')
        cfg = SimpleNamespace(run=SimpleNamespace(
            prefetching='ttg_dependency', prefetch_limit=64, ttg_background_sql=True,
            async_prefetch='thread', ttg_prefetch_model='always', prefetch_workers=3))
        pool = None
        try:
            with patch.object(background, '_background_pools', {}), \
                 patch.object(background, '_background_warmed', set()), \
                 patch('jaclang.data.pgload.connect', side_effect=AssertionError('Startup opened DB')):
                warm_background_prefetch(cfg)
                pool, _ = _background_pool(3)
                original = {t.ident for t in pool._threads}
                self.assertEqual(len(original), 3)
                self.assertTrue(all(t.is_alive() for t in pool._threads))
                with patch.object(pool, 'submit', side_effect=AssertionError('Repeated warmup')):
                    warm_background_prefetch(cfg)
                # Occupy every existing thread. No per-job Context wrapper here:
                # even the persistent thread baseline must be empty.
                barrier = Barrier(3)
                def inspect():
                    barrier.wait(timeout=5)
                    return get_ident(), secret.get()
                futures = [pool.submit(inspect) for _ in range(3)]
                observed = [f.result(timeout=5) for f in futures]
                self.assertEqual({tid for tid, _ in observed}, original)
                self.assertTrue(all(value is None for _, value in observed))
        finally:
            secret.reset(token)
            if pool is not None:
                pool.shutdown(wait=True)

    def test_startup_does_not_create_workers_for_disabled_or_other_modes(self):
        import jaclang.runtime.ttg_access_plan as background
        base = dict(prefetching='ttg_dependency', prefetch_limit=64,
                    ttg_background_sql=True, async_prefetch='thread',
                    ttg_prefetch_model='always', prefetch_workers=2)
        with patch.object(background, '_background_pool', side_effect=AssertionError('Created pool')):
            warm_background_prefetch(None)
            for field, value in (('prefetching', 'off'), ('prefetch_limit', 0),
                                 ('ttg_background_sql', False), ('async_prefetch', 'process'),
                                 ('ttg_prefetch_model', 'never')):
                warm_background_prefetch(SimpleNamespace(run=SimpleNamespace(**dict(base, **{field:value}))))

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
            def rows_batch(self, statements, isolation=None):
                calls.extend(sql for sql,_ in statements)
                return [[(123,)] if sql == 'SELECT pg_backend_pid()' else [] for sql,_ in statements]
            def load_full(self, ids, _batch_end=False): return {}
            def _finish_read_batch(self, statements): calls.append('rollback'); raise RuntimeError('rollback failure')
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
            def rows_batch(self, statements, isolation=None):
                raise RuntimeError('invalid snapshot identifier')
            def _finish_read_batch(self, statements): calls.append('rollback')
            def close(self): calls.append('close')
        job = dict(job_id='test:2', request_id='test', region=('read',), actor=None,
            snapshot='00000001-00000001-1', cancel=Event(), connection={}, isolation='serializable',
            excluded=(), origin=str(UUID(int=1)), root=None, program=dict(demands=[]),
            walker={}, node={}, locals={}, local_origins={}, limit=1)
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
        cases = [(*case, 0) for case in cases] + [
            ('42704', 'snapshot "' + token + '" does not exist', '', True, False, 1)]
        for code,message,detail,cancelled,expected,index_offset in cases:
            with self.subTest(code=code, message=message, cancelled=cancelled):
                cancel = Event(); calls = []
                class Reader:
                    def __init__(self, **kw): pass
                    def rows_batch(self, statements, isolation=None):
                        if cancelled: cancel.set()
                        index = next(i for i,(sql,_) in enumerate(statements)
                                     if sql.startswith('SET TRANSACTION SNAPSHOT'))
                        raise PgWireError({'C':code,'M':message,'D':detail},
                                          {'statement_index':index+index_offset})
                    def _finish_read_batch(self, statements): calls.append('rollback')
                    def close(self): calls.append('close')
                job = dict(job_id='test:cancel', request_id='test', region=('read',), actor=None,
                    snapshot=token, cancel=cancel, connection={}, isolation='serializable',
                    excluded=(), origin=str(UUID(int=1)), root=None, program=dict(demands=[]),
                    walker={}, node={}, locals={}, local_origins={}, limit=1)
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
