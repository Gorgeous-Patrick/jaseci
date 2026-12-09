"""Actual AST provenance, heterogeneous regions and fail-closed path proofs."""
import copy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import UUID
from jaclang.compiler.driver.program import JacProgram
from jaclang.compiler.frontend import unitree as u
from jaclang.runtime.ttg_dependencies import compile_checkpoint_plan
from jaclang.runtime.ttg_visit_dependencies import compile_visit_certificate
from jaclang.runtime.ttg_visit_region_rows import validate_visit_rows
from jaclang.runtime.ttg_visit_region_runtime import VisitRegionTrace
from jaclang.runtime.ttg_sqlregion import VisitCountModel

FIXTURES=Path(__file__).parent/'fixtures/visit_dependencies'

class CompilerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.examples={}
        for file,name in [('cost','CostCollect'),('check','PermissionVisit')]:
            p=JacProgram();m=p.compile(str(FIXTURES/(file+'.jac')),no_cgen=True)
            if p.errors_had:raise AssertionError([str(e) for e in p.errors_had])
            a=next(a for a in m.get_all_sub_nodes(u.Archetype) if a.name.value==name)
            d=[];c=compile_visit_certificate(a,d)
            if c is None:raise AssertionError(d)
            cls.examples[file]=(a,c)
    def test_query_aliases_cross_types_form_one_deterministic_block(self):
        a,c=self.examples['cost'];self.assertFalse(c['conditional'])
        self.assertEqual([(v['source'],v['target']) for v in c['visits']],[('BOM','BOMItem'),('BOMItem','BOM')])
        p=compile_checkpoint_plan(a)
        self.assertEqual(len(p['access_plan']['sql_blocks']),1)
        self.assertEqual(len(p['access_plan']['sql_regions']),0)
        t=p['interability_regions']['regions'][str(p['entries']['bom'])]
        self.assertIn('WITH RECURSIVE',t['templates']['gated']['sql'])
        self.assertEqual(t['rules'][1]['exact_arity'],1)
        self.assertEqual(compile_checkpoint_plan(a)['access_plan']['sql_blocks'],p['access_plan']['sql_blocks'])
    def test_distinct_block_templates_and_same_origin_control_edges(self):
        a,c=self.examples['check'];self.assertTrue(c['conditional'])
        self.assertEqual(c['rules'][1]['native_sort'],'position')
        self.assertEqual(c['model_inputs'],{'user':'str','now':'int','max_depth':'int'})
        self.assertEqual(c['rules'][1]['source_guards'][0][0],'not_exists')
        self.assertEqual(c['rules'][2]['source_guards'][0][0],'and')
        p=compile_checkpoint_plan(a)['access_plan']
        self.assertEqual(len(p['sql_blocks']),3)
        self.assertEqual(len(p['sql_regions']),1)
        r=next(iter(p['sql_regions'].values()))
        self.assertEqual(len(r['block_ids']),3)
        self.assertTrue(any(t['source']!=t['target'] for t in r['transitions']))
        self.assertTrue(any(t['kind']=='same_origin_control' for t in r['transitions']))
    def test_local_visits_have_post_insertion_hooks_without_weakening_barriers(self):
        a,c=self.examples['check'];p=compile_checkpoint_plan(a)
        points=p['access_plan']['visit_dependency_points']
        self.assertEqual(set(points.values()),{1,2})
        for point in points:
            self.assertIn(int(point),p['points'])
            self.assertEqual(p['events'][int(point)]['kind'],'barrier')
    def variant(self,file,old,new):
        source=(FIXTURES/(file+'.jac')).read_text().replace(old,new)
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'case.jac';path.write_text(source)
            if file=='cost':(Path(tmp)/'assemble.py').write_text((FIXTURES/'assemble.py').read_text())
            p=JacProgram();m=p.compile(str(path),no_cgen=True)
            if p.errors_had:return None  # Static type rejection is also a safe negative.
            name='CostCollect' if file=='cost' else 'PermissionVisit'
            a=next(a for a in m.get_all_sub_nodes(u.Archetype) if a.name.value==name)
            return compile_visit_certificate(a)
    def test_graph_mutation_declines(self):
        self.assertIsNone(self.variant('cost','visit items;','here.quantity = 2.0; visit items;'))
    def test_query_membership_mutation_declines(self):
        self.assertIsNone(self.variant('cost','visit items;','items.pop(); visit items;'))
    def test_conditional_query_rebinding_loses_unique_provenance(self):
        self.assertIsNone(self.variant('cost','visit items;',
            'if here.quantity > 0.0 { items = [->:HasItem:->[?:BOMItem, docstatus==0]]; } visit items;'))
    def test_loop_query_rebinding_loses_unique_provenance(self):
        self.assertIsNone(self.variant('cost','visit items;',
            'for ignored in items { items = [->:HasItem:->[?:BOMItem, docstatus==0]]; } visit items;'))
    def test_opaque_sort_key_declines(self):
        self.assertIsNone(self.variant('check','row.position;','row.position + 1;'))
    def test_dedup_reset_declines(self):
        self.assertIsNone(self.variant('cost','visit items;','self.seen = set(); visit items;'))
    def test_mutated_query_parameter_declines(self):
        self.assertIsNone(self.variant('check','self.allowed = True;','self.user = "x"; self.allowed = True;'))
    def test_query_cache_method_escape_declines(self):
        self.assertIsNone(self.variant('check','tuples = self.tuple_cache[here.key];','tuples = self.tuple_cache.pop(here.key);'))
    def test_node_escape_into_private_map_declines(self):
        self.assertIsNone(self.variant('cost','self.owners[item.key] = here.key;','self.owners[item.key] = here;'))
    def test_renamed_nodes_do_not_match_application_names(self):
        c=self.variant('check','PermissionObject','OtherObject')
        self.assertIsNotNone(c);self.assertEqual(c['source_type'],'OtherObject')

class RowsTests(unittest.TestCase):
    def setUp(self):
        self.root,self.child=UUID(int=1),UUID(int=2)
        self.cert=dict(source_type='A',conditional=False,dedup_fields=[],memo_fields={},
            handlers=[dict(source_type='A'),dict(source_type='B')],rules=[
                dict(rule_id=0,source_type='A',hops=[['Edge','B',2]],predicates=[],traversal=True),
                dict(rule_id=1,source_type='B',hops=[['Edge','A',2]],predicates=[],traversal=True)])
        self.bindings={n:dict(module='app',fields={'key':'str'}) for n in ('A','B')}
        self.rows=[self.row(self.root,'A',0,self.child,'B'),self.row(self.child,'B',1)]
    def row(self,uid,typ,rid,target=None,target_type=None,ordinal=1,arity=1):
        props=lambda uid:{'archetype':{'key':str(uid)}}
        return [str(uid),str(target) if target else None,str(UUID(int=10)) if target else None,
                target_type,'app' if target else None,ordinal if target else None,arity if target else None,
                props(uid),props(target) if target else None,typ,'app',rid]
    def validate(self,rows=None):return validate_visit_rows(self.cert,self.rows if rows is None else rows,self.bindings,self.root,{},2048)
    def test_complete_different_types_and_explicit_empty(self):
        g,_=self.validate();self.assertEqual(len(g),2);self.assertEqual(g[(self.child,1)],())
    def test_pruned_conditional_origin_is_not_empty(self):
        self.cert['conditional']=True
        g,_=self.validate(self.rows[:1]);self.assertNotIn((self.child,1),g)
    def test_missing_deterministic_origin_rejects(self):
        with self.assertRaises(ValueError):self.validate(self.rows[:1])
    def test_partial_path_rejects(self):
        self.rows[0][6]=2
        with self.assertRaises(ValueError):self.validate()
    def test_foreign_disconnected_origin_rejects(self):
        self.rows.append(self.row(UUID(int=99),'B',1))
        with self.assertRaises(ValueError):self.validate()
    def test_wrong_module_rejects(self):
        self.rows[0][4]='other'
        with self.assertRaises(ValueError):self.validate()
    def test_duplicate_empty_rejects(self):
        with self.assertRaises(ValueError):self.validate(self.rows+[self.rows[1]])
    def test_wrong_arity_guard_rejects(self):
        self.cert['rules'][1]['exact_arity']=1
        with self.assertRaises(ValueError):self.validate()
    def test_nontraversal_access_does_not_justify_child_activation(self):
        self.cert['rules'][0]['traversal']=False
        with self.assertRaises(ValueError):self.validate()
    def test_source_target_identity_conflict_rejects(self):
        self.rows[1][7]['archetype']['key']='changed'
        with self.assertRaises(ValueError):self.validate()
    def test_guard_false_is_no_query_proof_not_empty(self):
        self.cert['origin_markers']=True
        self.cert['rules'][1]['source_guards']=[['compare','==',['node','key'],['constant','not-the-child-key']]]
        markers=[self.row(self.root,'A',-1),self.row(self.child,'B',-1)]
        groups,_=self.validate(markers+self.rows[:1])
        self.assertNotIn((self.child,1),groups)
        with self.assertRaises(ValueError):self.validate(markers+self.rows)

class FeedbackTests(unittest.TestCase):
    def trace(self):
        self.model=VisitCountModel(min_samples=1)
        return VisitRegionTrace(dict(source_digest='x',visits=[dict(rule_id=0,ability='a'),dict(rule_id=1,ability='b')]),self.model,'context')
    def test_different_templates_and_fanout_counts(self):
        t=self.trace();t.entry('a');t.inserted(3);t.confirm(0);t.entry('b');t.inserted(1);t.confirm(1);t.entry('b')
        self.assertEqual(t.finish(True)['trained'],3)
        self.assertEqual(self.model.estimate(t.key(0)).mean,3)
        self.assertEqual(self.model.estimate(t.key(1)).mean,.5)
        self.assertEqual(self.model.estimate(t.execution_key(0)).mean,1)
        self.assertEqual(self.model.estimate(t.execution_key(1)).mean,.5)
    def test_empty_executed_visit_is_not_a_conditional_skip(self):
        t=self.trace();t.entry('a');t.inserted(0);t.confirm(0);t.finish(True)
        self.assertEqual(self.model.estimate(t.key(0)).mean,0)
        self.assertEqual(self.model.estimate(t.execution_key(0)).mean,1)
    def test_failed_native_scope_does_not_train(self):
        t=self.trace();t.entry('a');t.inserted(2);t.confirm(0)
        self.assertTrue(t.finish(False)['censored']);self.assertEqual(self.model.estimate(t.key(0)).samples,0)
    def test_unconfirmed_insertion_censors(self):
        t=self.trace();t.entry('a');t.inserted(2);t.entry('b')
        self.assertTrue(t.finish(True)['censored'])
    def test_excessive_repeated_insertions_censor_without_raising(self):
        t=self.trace();t.entry('a');t.inserted(4096);t.confirm(0);t.inserted(1);t.confirm(0)
        self.assertTrue(t.finish(True)['censored']);self.assertEqual(self.model.estimate(t.key(0)).samples,0)

if __name__=='__main__':unittest.main()
