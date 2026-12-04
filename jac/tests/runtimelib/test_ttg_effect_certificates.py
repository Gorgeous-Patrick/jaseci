"""Actual compiler certificates and nonexecuting runtime effect contracts."""
import copy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from jaclang.compiler.driver.program import JacProgram
from jaclang.compiler.frontend import unitree as u
from jaclang.runtime.ttg_output_tree import compile_effect_certificate, validate_graph_effects
from jaclang.runtime.archetype import Root
from fixtures.ttg_effect_walkers import FlowAudit, Reach


class EffectCertificateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = Path(__file__).parent / 'fixtures' / 'ttg_effect_walkers.jac'
        cls.source = cls.fixture.read_text()
        cls.cert = cls.compile(cls.source)

    @staticmethod
    def compile(source, *, checkpoints=False):
        with TemporaryDirectory(prefix='ttg-effect-test-') as directory:
            path = Path(directory) / 'app.jac'; path.write_text(source)
            program = JacProgram(); module = program.compile(str(path), no_cgen=True)
            if program.errors_had: raise AssertionError([str(e) for e in program.errors_had])
            arch = next(a for a in module.get_all_sub_nodes(u.Archetype) if a.name.value == 'FlowAudit')
            if checkpoints:
                from jaclang.runtime.ttg_dependencies import compile_checkpoint_plan
                first = compile_checkpoint_plan(arch)
                repeated = compile_checkpoint_plan(arch)
                return first, repeated
            return compile_effect_certificate(arch)

    def validate(self, walker=None, mem=None, certificate=None):
        return validate_graph_effects(certificate or self.cert, walker or FlowAudit(),
            {'Root': Root, 'Reach': Reach}, mem or SimpleNamespace(__mem__={}), None)

    def test_seed_and_recurrence_are_one_closed_dependency_graph(self):
        self.assertEqual(self.cert['traversal'], 'effect_graph')
        self.assertEqual([h['source_type'] for h in self.cert['handlers']], ['Root','Reach'])
        self.assertEqual([r['hops'][0] for r in self.cert['rules']], [[None,'Reach',2],['Feeds','Reach',2]])
        fields = self.validate()
        self.assertEqual(fields['Reach'], {'flow':'int','key':'str','level':'int','open':'bool'})

    def test_actual_checkpoint_shares_one_recursive_block_across_abilities(self):
        first, repeated = self.compile(self.source, checkpoints=True)
        catalog = first['access_plan']['sql_blocks']
        self.assertEqual(len(catalog), 1)
        block_id, block = next(iter(catalog.items()))
        self.assertEqual(block['abilities'], ['start', 'reach'])
        self.assertEqual(block['member_ids'], ['0', '1'])
        self.assertEqual({member['ability'] for member in block['members']}, {'start', 'reach'})
        programs = first['access_plan']['background_sql']['programs']
        for ability in ('start', 'reach'):
            self.assertEqual(programs[ability + ':-1']['sql_block_id'], block_id)
        regions = first['interability_regions']['regions']
        tree = regions[str(first['entries']['start'])]
        self.assertIs(regions[str(first['entries']['reach'])], tree)
        self.assertEqual(tree['sql_block_id'], block_id)
        self.assertEqual(tree['traversal'], 'effect_graph')
        self.assertEqual([rule['source_type'] for rule in tree['rules']], ['Root', 'Reach'])
        self.assertEqual([rule['rule_id'] for rule in tree['rules']], [0, 1])
        for mode in ('open', 'gated'):
            compiled = tree['templates'][mode]
            self.assertIn('WITH RECURSIVE', compiled['sql'])
            self.assertTrue({'origin', 'row_limit', 'module_0', 'module_1'} <=
                            {slot[0] for slot in compiled['slots']})
            self.assertEqual(set(tree['native_rules'][mode]), {'0', '1'})
        self.assertEqual(repeated['access_plan']['sql_blocks'], catalog)
        repeated_tree = repeated['interability_regions']['regions'][str(repeated['entries']['start'])]
        self.assertEqual(repeated_tree, tree)

    def test_graph_write_unknown_call_and_conditional_query_decline(self):
        visit = 'visit [->:Feeds:->[?:Reach, open==True]];'
        variants = [self.source.replace(visit, 'here.open = False; ' + visit),
            'def opaque(x: any) -> any { return x; }\n' + self.source.replace(visit, 'opaque(here); ' + visit),
            self.source.replace(visit, 'if self.high_flow_count > 0 { ' + visit + ' }'),
            self.source.replace(visit, 'visit [->:Feeds:->[?:Reach, open==self.threshold]];')]
        for source in variants:
            with self.subTest(source=source[-250:]): self.assertIsNone(self.compile(source))

    def test_private_alias_mutation_is_not_silently_discarded(self):
        source = self.source.replace('self.trace.append(', 'alias = self.trace; alias.append(', 1)
        self.assertIsNone(self.compile(source))

    def test_cross_type_output_loop_cannot_borrow_source_field_types(self):
        # Both paths use an explicitly typed edge, so path_spec accepts the
        # loop. The rejection must come from the different element class,
        # rather than the older untyped-edge restriction in output loops.
        visit = 'visit [->:Feeds:->[?:Leaf, open==True]];'
        base = self.source.replace('edge Feeds {}',
            'node Leaf { has level: int, open: bool; }\nedge Feeds {}')
        base = base.replace('visit [->:Feeds:->[?:Reach, open==True]];', visit)
        base = base.replace('can finish with Root exit {',
            'can leaf with Leaf entry {}\n    can finish with Root exit {')
        self.assertIsNotNone(self.compile(base))
        changed = base.replace(visit,
            'for child in [->:Feeds:->[?:Leaf, open==True]] { self.flow_total += child.level; } ' + visit)
        self.assertIsNone(self.compile(changed))

    def test_graph_and_unlisted_walker_aliases_decline(self):
        for container in ('graph', 'walker'):
            wlk = FlowAudit(); mem = SimpleNamespace(__mem__={})
            if container == 'graph': mem.__mem__['alias'] = {'output': wlk.trace}
            else: vars(wlk)['hidden_alias'] = wlk.trace
            with self.subTest(container=container), self.assertRaises(ValueError): self.validate(wlk, mem)

    def test_plain_dict_append_does_not_admit_graph_objects(self):
        cert = copy.deepcopy(self.cert)
        cert['handlers'][1]['effects'][0]['value'] = 'self.trace.append(here)'
        with self.assertRaises(ValueError): self.validate(certificate=cert)

    def test_shadowed_pure_builtin_is_not_executed(self):
        import sys
        calls = []
        def unsafe(*args): calls.append(args); raise AssertionError('Executed unknown helper')
        with patch.dict(vars(sys.modules[FlowAudit.__module__]), {'max': unsafe}):
            with self.assertRaises(ValueError): self.validate()
        self.assertEqual(calls, [])

    def test_custom_node_property_is_not_executed(self):
        calls = []
        def unsafe(obj): calls.append(obj); raise AssertionError('Executed descriptor')
        with patch.object(Reach, 'level', property(unsafe), create=True):
            with self.assertRaises(ValueError): self.validate()
        self.assertEqual(calls, [])


if __name__ == '__main__': unittest.main()
