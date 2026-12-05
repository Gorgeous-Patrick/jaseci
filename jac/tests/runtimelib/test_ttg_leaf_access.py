"""Visit-spine certificates with non-dispatching terminal graph reads."""
import copy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from jaclang.compiler.driver.program import JacProgram
from jaclang.compiler.frontend import unitree as u
from jaclang.runtime.ttg_output_tree import compile_effect_certificate, validate_graph_effects
from jaclang.runtime.ttg_dependencies import compile_checkpoint_plan
from jaclang.runtime.archetype import Root
from fixtures.ttg_leaf_access import PortfolioRead, Holding, Quote


class LeafAccessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source=(Path(__file__).parent/'fixtures/ttg_leaf_access.jac').read_text()
        cls.cert,cls.plan=cls.compile(cls.source,True)

    @staticmethod
    def compile(source,plan=False):
        with TemporaryDirectory(prefix='ttg-leaf-') as d:
            p=Path(d)/'app.jac';p.write_text(source)
            compiler=JacProgram();m=compiler.compile(str(p),no_cgen=True)
            if compiler.errors_had:raise AssertionError([str(e) for e in compiler.errors_had])
            arch=next(a for a in m.get_all_sub_nodes(u.Archetype) if a.name.value=='PortfolioRead')
            cert=compile_effect_certificate(arch)
            return (cert,compile_checkpoint_plan(arch)) if plan else cert

    def validate(self,cert=None):
        return validate_graph_effects(cert or self.cert,PortfolioRead(),
            {'Root':Root,'Holding':Holding,'Quote':Quote},SimpleNamespace(__mem__={}),None)

    def test_actual_portfolio_is_one_block_without_quote_visit(self):
        self.assertIsNotNone(self.cert)
        self.assertEqual([h['source_type'] for h in self.cert['handlers']],['Root','Holding'])
        self.assertEqual([r.get('traversal',True) for r in self.cert['rules']],[True,False])
        blocks=self.plan['access_plan']['sql_blocks'];self.assertEqual(len(blocks),1)
        block=next(iter(blocks.values()))
        self.assertEqual(block['member_ids'],['0','1'])
        self.assertEqual(block['abilities'],['get_holdings','get_quote'])
        self.assertEqual(set(self.cert['access_types']),{'Quote'})

    def test_leaf_fields_are_checked_against_quote_not_holding(self):
        fields=self.validate()
        self.assertEqual(fields['Quote']['price_cents'],'int')
        self.assertEqual(fields['Quote']['symbol'],'str')
        self.assertNotIn('price_cents',fields['Holding'])
        with patch.object(Quote,'price_cents',property(lambda self: self.fail('executed')),create=True):
            with self.assertRaises(ValueError):self.validate()

    def test_shadowed_native_abort_not_called(self):
        import sys
        calls=[]
        def custom(*args):calls.append(args);raise AssertionError('called')
        with patch.dict(vars(sys.modules[PortfolioRead.__module__]),{'ValueError':custom}):
            with self.assertRaises(ValueError):self.validate()
        self.assertEqual(calls,[])

    def test_missing_query_binding_cannot_be_selected(self):
        c=copy.deepcopy(self.cert)
        c['handlers'][1]['effects']=[e for e in c['handlers'][1]['effects'] if e['kind']!='read']
        with self.assertRaises(ValueError):self.validate(c)

    def test_unsafe_conditional_mutating_and_opaque_reads_decline(self):
        query='quotes = [->:QuotedBy:->[?:Quote]];'
        variants=[
            self.source.replace(query,'if self.total_basis_cents > 0 { '+query+' }'),
            self.source.replace(query,'here.quantity = 3; '+query),
            self.source.replace('quote = quotes[0];','quote = quotes[self.total_basis_cents];'),
            self.source.replace('quote = quotes[0];','quote = quotes[-1];'),
            self.source.replace('quote = quotes[0];','quote = quotes[True];'),
            self.source.replace('raise ValueError("Quote foreign key mismatch")','raise RuntimeError("Quote foreign key mismatch")'),
            self.source.replace('self.total_value_cents += here.quantity * quote.price_cents;',
                                'quote.price_cents = 0;'),
        ]
        for source in variants:
            with self.subTest(source=source[-300:]):self.assertIsNone(self.compile(source))

    def test_native_nonvisit_and_visit_descriptor_sql_matches(self):
        from jaclang.runtime.graph_query import GraphQuery,QHop
        from jaclang.data.sqlcompile import compile_query
        tree=self.plan['interability_regions']['regions'][str(self.plan['entries']['get_holdings'])]
        for r in tree['rules']:
            et,nt,di=r['hops'][0]
            query=GraphQuery([],hops=[QHop(dir=di,edge=type(et,(object,),{}),nd=type(nt,(object,),{}))])
            if r.get('traversal') is not False:query=query.visit()
            actual=compile_query(query,1,include_type=False)
            self.assertEqual(tree['native_rules']['open'][str(r['rule_id'])]['pairs']['sql'],actual.sql)


if __name__=='__main__':unittest.main()
