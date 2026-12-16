"""Conditional-region enqueue to real node resolver joins, without PostgreSQL."""
from concurrent.futures import Future
from contextlib import ExitStack
from pathlib import Path
from threading import Semaphore
from types import SimpleNamespace as NS
from uuid import UUID
import unittest
from unittest.mock import patch, Mock
from jaclang.runtime import ttg_access_plan as access
from jaclang.runtime.ttg_dependencies import compile_checkpoint_plan
from jaclang.compiler.driver.program import JacProgram
from jaclang.compiler.frontend import unitree as u
import test_ttg_block_wait as block_wait_tests

class RegionWaitTests(unittest.TestCase):
    make=block_wait_tests.BlockWaitTests.make
    result=block_wait_tests.BlockWaitTests.result
    @classmethod
    def setUpClass(cls):
        p=JacProgram();m=p.compile(str(Path(__file__).parent/'fixtures/visit_dependencies/check.jac'),no_cgen=True)
        assert not p.errors_had,p.errors_had
        a=next(a for a in m.get_all_sub_nodes(u.Archetype) if a.name.value=='PermissionVisit')
        plan=compile_checkpoint_plan(a)
        cls.graph=NS(walker_name='PermissionVisit',events=[NS(**e)for e in plan['events']],access_plan=plan['access_plan'],entries=plan['entries'],interability_regions=plan['interability_regions'])
        cls.cert=next(c for c in plan['interability_regions']['regions'].values() if c.get('traversal')=='visit_dependencies')
        assert cls.cert['conditional'] and 'sql_block_id' not in cls.cert
    def enqueue(self,enabled=True):
        run,_=self.make(enabled);mem=run.mem
        mem.__mem__={};mem._dirty=set();mem._deleted=set();mem._txn_changed=False
        mem.store.conninfo=NS(host='unused',port=1,user='unused',password='',database='unused',unix_socket_dir='')
        run.region_prediction=True;run.state.sqlregion_prediction=True;run.state.cache_token='region-test';run.state.workers=1;run.state.ctx.user_root=None
        run.snapshot='1-1-1';run.isolation='serializable';run.epoch=mem._query_cache
        inputs=dict(user='bob',now=100,max_depth=32);wlk=NS(**inputs);classes={}
        def resolve(w,token):return classes.setdefault(token,type(token,(),{'__module__':'fixture'}))
        anchor=NS(id=UUID(int=1),archetype=resolve(wlk,self.cert['source_type'])())
        scope=NS(wlk=wlk,path=[anchor],disengaged=False,ignores=[],next=[],next_head=0)
        future=Future();jobs=[]
        bindings={n:dict(module='fixture',fields=f) for n,f in self.cert['primitive_fields'].items()}
        with ExitStack() as stack:
            for p in [patch.object(run,'_snapshot',return_value=True),patch.object(access,'_background_plain_fields',side_effect=lambda o:inputs if o is wlk else {}),patch.object(access,'_background_capture_type_facts',return_value={}),patch.object(access,'_background_pool',return_value=(object(),Semaphore(1))),patch.object(access,'_background_submit',side_effect=lambda pool,job:jobs.append(job) or future),patch.object(access,'background_job_event'),patch.object(access,'background_job_submitted'),patch('jaclang.runtime.ttg_continuation.continuation_type',side_effect=resolve),patch('jaclang.runtime.graph_walk.access_gated',return_value=False),patch('jaclang.data.ttg_acl.standard_node_access',return_value=True),patch('jaclang.runtime.ttg_frontier.template_type_matches',return_value=True),patch('jaclang.runtime.ttg_visit_region_runtime.bind_visit',return_value=(bindings,{},{}))]:stack.enter_context(p)
            run.enqueue(self.graph,scope,self.cert['entry'])
        self.assertEqual(len(jobs),1)
        self.assertIsNone(run.pending[future]['sql_block'])
        return run,future,jobs[0]
    def query(self,user='bob'):
        from jaclang.runtime.graph_query import GraphQuery,QHop,QPred
        return GraphQuery([],hops=[QHop(dir=2,edge=type('HasGrant',(),{}),nd=type('DirectGrant',(),{}),preds=[QPred('subject','==',user)])])
    def key(self,q,actor=None,origin=UUID(int=1)):
        from jaclang.data.sqlcompile import compile_query
        from jaclang.data.query_planner import _query_cache_key
        c=compile_query(q,1,acl_root=actor);c.params['origin']=[str(origin)]
        return _query_cache_key('pairs',c.sql,c.params,1)
    def resolve(self,run,q):
        from jaclang.data import query_planner as planner
        run.mem.read_barrier=lambda:None;run.mem.query_cache_get=run.mem._query_cache.get
        run.mem.store.rows=Mock(return_value=[])
        with patch.object(planner,'access_gated',return_value=False),patch.object(planner,'_acl_pushdown_root',return_value=None):
            result=planner._sql_pairs(run.mem,[UUID(int=1)],q,1)
        return result
    def test_actual_unbound_region_enqueue_and_node_resolver_join(self):
        run,future,job=self.enqueue();q=self.query();key=self.key(q)
        self.assertIn(key,run.pending[future]['wait_keys'])
        self.assertEqual(len(run.pending[future]['wait_keys']),2) # Grant + userset at entry, not TupleTarget.
        future.set_result(self.result(key))
        self.assertEqual(self.resolve(run,q),([],[]))
        run.mem.store.rows.assert_not_called()
        self.assertEqual(run.counts['block_wait_ready'],1)
    def test_disabled_switch_does_not_join_region(self):
        run,future,job=self.enqueue(False)
        self.assertNotIn('wait_keys',run.pending[future])
        with patch.object(future,'result',side_effect=AssertionError('Unexpected join')):self.resolve(run,self.query())
        self.assertEqual(run.counts['block_wait_count'],0);run.mem.store.rows.assert_called_once()
    def test_pruned_missing_entry_key_still_falls_back(self):
        run,future,job=self.enqueue();future.set_result(dict(puts=[],loaded={},coverage=[]))
        self.resolve(run,self.query())
        self.assertEqual(run.counts['block_wait_fallback'],1);run.mem.store.rows.assert_called_once()
    def test_subject_mismatch_does_not_join(self):
        run,future,job=self.enqueue()
        with patch.object(future,'result',side_effect=AssertionError('Wrong subject joined')):self.resolve(run,self.query('alice'))
        self.assertEqual(run.counts['block_wait_count'],0);run.mem.store.rows.assert_called_once()
    def test_origin_actor_source_are_exact(self):
        run,future,job=self.enqueue();keys=access._background_wait_keys(job);q=self.query()
        self.assertNotIn(self.key(q,origin=UUID(int=2)),keys)
        self.assertNotIn(self.key(q,actor=str(UUID(int=9))),keys)
        foreign=dict(job,source_type='Unrelated');self.assertEqual(access._background_wait_keys(foreign),{})
        gated=dict(job,actor=str(UUID(int=9)));self.assertIn(self.key(q,actor=str(UUID(int=9))),access._background_wait_keys(gated))
    def test_predicate_binding_matches_actual_publication_and_native_query(self):
        # Exercise the real publication binder with both request and literal
        # predicates, including an expiry field. Guard evaluation is separate.
        from copy import deepcopy
        from jaclang.runtime.ttg_visit_region_sql import compile_visit_templates
        from jaclang.runtime.ttg_visit_region_runtime import visit_paths
        from jaclang.runtime.graph_query import GraphQuery,QHop,QPred
        run,future,job=self.enqueue()
        cert=deepcopy(job['tree'])
        cert['rules'][0]['predicates'] += [
            ['expires','>',('input','now'),'int'],
            ['not_before','<=',('literal',100),'int']]
        cert=compile_visit_templates(cert)
        job=dict(job,tree=cert,excluded=[],limit=100)
        origin=UUID(job['origin'])
        groups={(origin,0):[],(origin,1):[]}
        with patch('jaclang.runtime.ttg_visit_region_rows.validate_visit_rows',
                   return_value=(groups,{origin:'PermissionObject'})):
            publication=visit_paths(job,[])
        self.assertEqual(set(access._background_wait_keys(job)),
                         {key for key,value in publication['puts']})
        q=GraphQuery([],hops=[QHop(dir=2,edge=type('HasGrant',(),{}),
            nd=type('DirectGrant',(),{}),preds=[QPred('subject','==','bob'),
                QPred('expires','>',100),QPred('not_before','<=',100)])])
        self.assertIn(self.key(q),access._background_wait_keys(job))
        changed=dict(job,walker=dict(job['walker'],now=101))
        self.assertNotIn(self.key(q),access._background_wait_keys(changed))

    def test_epoch_write_invalidation_before_join_never_uses_result(self):
        run,future,job=self.enqueue();run.invalidate();run.mem._query_cache={}
        self.resolve(run,self.query());self.assertEqual(run.counts['block_wait_count'],0)
        run.mem.store.rows.assert_called_once()

if __name__=='__main__':unittest.main()
