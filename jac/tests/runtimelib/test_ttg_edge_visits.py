"""Typed passive edge visits preserve relation identity and endpoint closure."""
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

SOURCE = '''
node Dataset { has key: str; }
node Process { has key: str; }
edge Input { has guid: str; }
edge Output { has guid: str; }
walker Collect {
    has seen: set[str] = set(), relations: list[dict] = [];
    can dataset with Dataset entry {
        if here.key in self.seen { return; }
        self.seen.add(here.key);
        visit [edge <-:Input:<-];
    }
    can input with Input entry { self.relations.append({"guid": here.guid}); }
    can process with Process entry { visit [edge ->:Output:->]; }
    can output with Output entry { self.relations.append({"guid": here.guid}); }
}
'''


def compile_source(source):
    with TemporaryDirectory() as tmp:
        path=Path(tmp)/'edge_visit.jac';path.write_text(source)
        p=JacProgram();m=p.compile(str(path),no_cgen=True)
        if p.errors_had:raise AssertionError([str(e) for e in p.errors_had])
        return next(a for a in m.get_all_sub_nodes(u.Archetype) if a.name.value=='Collect')


class EdgeCompilerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.arch=compile_source(SOURCE)
    def test_passive_edges_and_untyped_endpoints_form_one_block(self):
        diagnostics=[];c=compile_visit_certificate(self.arch,diagnostics)
        self.assertIsNotNone(c,diagnostics)
        self.assertFalse(c['conditional'])
        self.assertEqual([h['source_type'] for h in c['handlers']],['Dataset','Process'])
        self.assertEqual([h['source_type'] for h in c['edge_handlers']],['Input','Output'])
        self.assertTrue(all(r['edge_visit'] and r['hops'][0][1] is None for r in c['rules']))
        plan=compile_checkpoint_plan(self.arch)
        self.assertEqual(len(plan['access_plan']['sql_blocks']),1)
        self.assertEqual(len(plan['access_plan']['sql_regions']),0)
        cert=next(v for v in plan['interability_regions']['regions'].values() if v.get('traversal')=='visit_dependencies')
        self.assertIn('e.props AS edge_props',cert['templates']['gated']['sql'])
        # Untyped endpoint semantics must not acquire an invented node filter.
        self.assertNotIn('h1nt',cert['native_rules']['gated']['0']['params'])
        self.assertEqual(compile_checkpoint_plan(self.arch)['access_plan']['sql_blocks'],plan['access_plan']['sql_blocks'])
    def test_edge_wait_uses_actual_native_sql_params(self):
        from jaclang.runtime.ttg_access_plan import _background_wait_keys
        from jaclang.runtime.graph_query import GraphQuery,QHop
        from jaclang.data.sqlcompile import compile_query
        from jaclang.data.query_planner import _query_cache_key
        plan=compile_checkpoint_plan(self.arch)
        cert=next(v for v in plan['interability_regions']['regions'].values() if v.get('traversal')=='visit_dependencies')
        actor=str(UUID(int=99));origin=UUID(int=1)
        job=dict(origin=str(origin),root=actor,actor=actor,source_type='Dataset',tree=cert,
                 graph_shapes={},tree_shape=None,walker={})
        keys=_background_wait_keys(job)
        q=GraphQuery([],hops=[QHop(dir=1,edge=type('Input',(object,),{}))],edges_only=True)
        q.from_visit=True
        compiled=compile_query(q,1,acl_root=actor)
        compiled.params['origin']=[str(origin)]
        key=_query_cache_key('pairs',compiled.sql,compiled.params,1)
        self.assertEqual(keys,{key:key})
    def rejects(self,old,new):
        a=compile_source(SOURCE.replace(old,new))
        self.assertIsNone(compile_visit_certificate(a))
    def test_edge_graph_write_is_not_passive(self):
        self.rejects('self.relations.append({"guid": here.guid});','here.guid = "changed";')
    def test_edge_can_not_control_future_reads(self):
        self.rejects('visit [edge ->:Output:->];','if len(self.relations) > 0 { visit [edge ->:Output:->]; }')
    def test_edge_output_can_not_read_private_state(self):
        self.rejects('{"guid": here.guid}','{"guid": self.seen}')
    def test_unknown_edge_handler_call_rejected(self):
        self.rejects('self.relations.append({"guid": here.guid});','print(here.guid);')
    def test_conditional_edge_traversal_stays_unsupported(self):
        self.rejects('visit [edge ->:Output:->];','if here.key == "x" { visit [edge ->:Output:->]; }')


class EdgeRowsTests(unittest.TestCase):
    def setUp(self):
        self.a,self.b=UUID(int=1),UUID(int=2)
        self.cert=dict(source_type='Dataset',conditional=False,dedup_fields=[],memo_fields={},
            handlers=[dict(source_type='Dataset'),dict(source_type='Process')],
            edge_handlers=[dict(source_type='Input'),dict(source_type='Output')],rules=[
                dict(rule_id=0,source_type='Dataset',hops=[['Input',None,1]],predicates=[],traversal=True,edge_visit=True),
                dict(rule_id=1,source_type='Process',hops=[['Output',None,2]],predicates=[],traversal=True,edge_visit=True)])
        self.bindings={n:dict(module='app',fields={'key':'str'} if n in ('Dataset','Process') else {'guid':'str'})
                       for n in ('Dataset','Process','Input','Output')}
        def row(s,st,t,tt,e,et,rid):
            return [str(s),str(t),str(e),tt,'app',1,1,{'archetype':{'key':str(s)}},
                {'archetype':{'key':str(t)}},st,'app',rid,et,'app',{'archetype':{'guid':str(e)}}]
        self.rows=[row(self.a,'Dataset',self.b,'Process',UUID(int=10),'Input',0),
                   row(self.b,'Process',self.a,'Dataset',UUID(int=11),'Output',1)]
    def validate(self):return validate_visit_rows(self.cert,self.rows,self.bindings,self.a,{},2048)
    def test_cycle_keeps_both_real_relationships(self):
        groups,sources=self.validate()
        self.assertEqual(len(sources),2)
        self.assertEqual(groups[(self.b,1)][0][:2],(self.a,UUID(int=11)))
    def test_unknown_endpoint_dispatch_rejects_whole_result(self):
        self.rows[0][3]='Foreign'
        with self.assertRaises(ValueError):self.validate()
    def test_wrong_edge_type_or_module_rejects(self):
        for index,value in [(12,'Output'),(13,'foreign')]:
            original=self.rows[0][index];self.rows[0][index]=value
            with self.assertRaises(ValueError):self.validate()
            self.rows[0][index]=original
    def test_bad_edge_property_rejects(self):
        self.rows[0][14]={'archetype':{'guid':False}}
        with self.assertRaises(ValueError):self.validate()
    def test_partial_result_never_becomes_empty(self):
        self.rows[0][6]=2
        with self.assertRaises(ValueError):self.validate()
    def test_parallel_edges_preserve_order_and_identity(self):
        self.rows[0][6]=2
        second=copy.deepcopy(self.rows[0]);second[2]=str(UUID(int=12));second[5]=2
        second[14]={'archetype':{'guid':str(UUID(int=12))}}
        self.rows.insert(1,second)
        groups,_=self.validate()
        self.assertEqual([p[1] for p in groups[(self.a,0)]],[UUID(int=10),UUID(int=12)])


if __name__=='__main__':unittest.main()
