"""Real Jac compilation: preserve traversal provenance through local read aliases."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from jaclang.compiler.driver.program import JacProgram
from jaclang.compiler.frontend import unitree as u
from jaclang.runtime.ttg_dependencies import compile_checkpoint_plan
from jaclang.runtime.ttg_output_tree import compile_effect_certificate, validate_effects, _text
from fixtures.ttg_region_walkers import OutputTree, OutputFolder


class OutputTreeAliasTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture = Path(__file__).parent / 'fixtures/ttg_region_walkers.jac'
        cls.original = fixture.read_text().split('node OutputFolder {', 1)[1]
        cls.original = 'node OutputFolder {' + cls.original
        cls.query = '[here->:OutputContains:->[?:OutputFolder, trashed==False]]'
        cls.source = cls.original.replace('for child in ' + cls.query,
            'children = ' + cls.query + ';\n        for child in children')
        cls.source = cls.source.replace('visit ' + cls.query + ';', 'visit children;')

    def compile(self, source, check=None):
        with TemporaryDirectory(prefix='visitweave-alias-') as directory:
            path = Path(directory) / 'app.jac'; path.write_text(source)
            program = JacProgram(); module = program.compile(str(path), no_cgen=True)
            self.assertFalse(program.errors_had, [str(e) for e in program.errors_had])
            arch = next(a for a in module.get_all_sub_nodes(u.Archetype) if a.name.value == 'OutputTree')
            before = _text(arch)
            cert = compile_effect_certificate(arch)
            self.assertEqual(_text(arch), before, 'Native program must not be rewritten')
            if check: check(arch, cert)
            return cert

    def test_reused_query_retains_output_and_runtime_effect_proof(self):
        original = self.compile(self.original)
        alias = self.compile(self.source)
        self.assertIsNotNone(alias)
        for key in ('kind', 'hops', 'predicates', 'effects', 'exits', 'node_fields', 'self_fields', 'calls'):
            self.assertEqual(alias[key], original[key], key)
        self.assertEqual(validate_effects(alias, OutputTree(), OutputFolder,
            SimpleNamespace(__mem__={}), None), {'name': 'str', 'trashed': 'bool'})

    def test_alias_checkpoint_is_one_recursive_block_not_finite_per_origin(self):
        def check(arch, cert):
            self.assertIsNotNone(cert)
            plan = compile_checkpoint_plan(arch)
            blocks = plan['access_plan']['sql_blocks']
            self.assertEqual(len(blocks), 1)
            block = next(iter(blocks.values()))
            self.assertEqual(block['kind'], 'output_tree')
            self.assertIsNotNone(block['certificate_key'])
            regions = plan['interability_regions']['regions']
            tree = next(iter(regions.values()))
            self.assertIn('WITH RECURSIVE', tree['templates']['open']['sql'])
            self.assertEqual(compile_checkpoint_plan(arch)['access_plan']['sql_blocks'], blocks)
        self.compile(self.source, check)

    def test_query_alias_without_output_loop(self):
        start = self.source.index('        for child in children')
        end = self.source.index('        visit children;', start)
        self.assertIsNotNone(self.compile(self.source[:start] + self.source[end:]))

    def test_rebinding_mutating_escaping_or_unknown_alias_declines(self):
        for statement in ('children = [];', 'children = ' + self.query + ';',
                          'children.append(here);', 'children.sort();',
                          'alias = children;', 'self.saved = children;',
                          'opaque(children);', 'children[0] = here;'):
            source = self.source.replace('visit children;', statement + ' visit children;')
            if statement.startswith('opaque'):
                source = 'def opaque(value: any) -> any { return value; }\n' + source
            if statement.startswith('self.saved'):
                source = source.replace('walker OutputTree {',
                    'walker OutputTree { has saved: list[OutputFolder] = [];')
            with self.subTest(statement=statement): self.assertIsNone(self.compile(source))
        self.assertIsNone(self.compile(self.source.replace('visit children;', 'visit missing;')))

    def test_conditional_definition_and_use_before_definition_decline(self):
        assignment = 'children = ' + self.query + ';'
        variants = [self.source.replace(assignment, 'if self.start_id { ' + assignment + ' }'),
                    self.source.replace(assignment, 'for child in children {} ' + assignment),
                    self.source.replace('visit children;', 'if self.start_id { visit children; }')]
        for source in variants:
            with self.subTest(source=source): self.assertIsNone(self.compile(source))

    def test_loop_graph_write_unknown_call_and_state_predicate_still_decline(self):
        variants = [self.source.replace('child_id = jid(child);', 'child.trashed = True;'),
                    self.source.replace('child_id = jid(child);', 'opaque(child);'),
                    self.source.replace('trashed==False', 'trashed==self.start_id')]
        for source in variants:
            source = 'def opaque(value: any) -> any { return value; }\n' + source
            with self.subTest(source=source): self.assertIsNone(self.compile(source))

    def test_loop_target_cannot_overwrite_query_alias(self):
        self.assertIsNone(self.compile(self.source.replace('visit children;',
            'for children in children {} visit children;')))


if __name__ == '__main__': unittest.main()
