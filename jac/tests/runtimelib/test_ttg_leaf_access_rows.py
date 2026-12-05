"""Leaf rows are complete native query results, never traversal origins."""
import copy
import importlib.util
from pathlib import Path
import unittest
from uuid import UUID

spec=importlib.util.spec_from_file_location('_leaf_rows_proof',Path(__file__).resolve().parents[2]/'jaclang/runtime/ttg_effect_graph.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)


class LeafRowsTests(unittest.TestCase):
    def setUp(self):
        self.cert=dict(source_type='Root',handlers=[dict(source_type='Root'),dict(source_type='Holding')],
            access_types={'Quote':['price']},rules=[
                dict(rule_id=0,source_type='Root',hops=[['Owns','Holding',2]],predicates=[]),
                dict(rule_id=1,source_type='Holding',hops=[['Quotes','Quote',2]],predicates=[],traversal=False)])
        self.bindings={name:dict(module='app',fields={'price':'int'} if name=='Quote' else {}) for name in ('Root','Holding','Quote')}
        self.root,self.a,self.b,self.q=[UUID(int=i) for i in range(1,5)]

    def row(self,source,name,rid,target=None,target_name=None,ordinal=1,arity=1,edge=10):
        return [str(source),str(target) if target else None,str(UUID(int=edge)) if target else None,
            target_name,'app' if target else None,ordinal if target else None,arity if target else None,
            {'archetype':{}},{'archetype':{'price':7}} if target_name=='Quote' else {'archetype':{}} if target else None,
            name,'app',rid]

    def rows(self):
        return [self.row(self.root,'Root',0,self.a,'Holding',1,2,10),
            self.row(self.root,'Root',0,self.b,'Holding',2,2,11),
            self.row(self.a,'Holding',1,self.q,'Quote',edge=12),
            self.row(self.b,'Holding',1,self.q,'Quote',edge=13)]

    def prove(self,rows):return module.validate_graph_rows(self.cert,rows,self.bindings,self.root,2048)

    def test_shared_leaf_does_not_require_a_quote_handler_or_origin_row(self):
        groups,types=self.prove(self.rows())
        self.assertEqual(types,{self.root:'Root',self.a:'Holding',self.b:'Holding'})
        self.assertEqual(groups[(self.a,1)][0][0],groups[(self.b,1)][0][0])
        self.assertEqual(len(groups),3)

    def test_missing_leaf_branch_is_not_an_empty_result(self):
        with self.assertRaises(ValueError):self.prove(self.rows()[:-1])

    def test_explicit_empty_leaf_preserves_complete_path(self):
        rows=self.rows();rows[-1]=self.row(self.b,'Holding',1)
        groups,_=self.prove(rows);self.assertEqual(groups[(self.b,1)],[])

    def test_leaf_cannot_manufacture_traversal_origin(self):
        with self.assertRaises((ValueError,KeyError)):
            self.prove(self.rows()+[self.row(self.q,'Quote',-1)])

    def test_partial_leaf_arity_or_wrong_primitive_rejects_all(self):
        for index,value in ((6,2),(8,{'archetype':{'price':True}}),(4,'foreign')):
            rows=self.rows();rows[-1][index]=value
            with self.subTest(index=index),self.assertRaises(ValueError):self.prove(rows)

    def test_parallel_leaf_edges_preserved(self):
        rows=self.rows();rows[-1][6]=2
        rows.append(self.row(self.b,'Holding',1,self.q,'Quote',2,2,14))
        groups,_=self.prove(rows);self.assertEqual(len(groups[(self.b,1)]),2)

    def test_same_leaf_cannot_have_conflicting_properties(self):
        rows=self.rows();rows[-1][8]={'archetype':{'price':8}}
        with self.assertRaises(ValueError):self.prove(rows)


if __name__=='__main__':unittest.main()
