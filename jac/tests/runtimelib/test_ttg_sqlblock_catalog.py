"""Real MixedInvoice/JDrive logical block catalogs, without application execution.

Exact business source copies and provenance live in fixtures/sqlblock_apps.
Native job/cache/SQL-stage evidence is a separate regression harness; these
tests never turn an expected count into runtime evidence.
"""
import unittest
from pathlib import Path

from jaclang.compiler.driver.program import JacProgram
from jaclang.compiler.frontend import unitree as u
from jaclang.runtime.ttg_access_plan import AccessCompiler
from jaclang.runtime.ttg_dependencies import compile_checkpoint_plan
from jaclang.runtime.ttg_output_tree import path_spec


class SQLBlockCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.apps = {}
        fixtures = Path(__file__).resolve().parent / 'fixtures' / 'sqlblock_apps'
        for app, walker in [('mixed', 'MixedInvoice'), ('jdrive', 'VisibleFolderTree')]:
            program = JacProgram()
            module = program.compile(str(fixtures / app / 'server.jac'), no_cgen=True)
            if program.errors_had:
                raise AssertionError([str(error) for error in program.errors_had])
            arch = next(a for a in module.get_all_sub_nodes(u.Archetype) if a.name.value == walker)
            cls.apps[app] = (program, arch, compile_checkpoint_plan(arch))

    def test_mixed_is_one_three_member_block_with_whole_sql_artifact(self):
        _, _, spec = self.apps['mixed']
        catalog = spec['access_plan']['sql_blocks']
        self.assertEqual(len(catalog), 1)
        block_id, block = next(iter(catalog.items()))
        self.assertEqual(block['block_id'], block_id)
        self.assertEqual(block['kind'], 'finite')
        self.assertEqual(block['member_ids'], ['0', '1', '2'])
        self.assertEqual(block['program_keys'], ['read:-1'])
        self.assertTrue(all(m['required'] for m in block['members']))
        self.assertEqual(len({m['native_shape_key'] for m in block['members']}), 3)
        actual = spec['access_plan']['background_sql']['programs']['read:-1']
        self.assertEqual(actual['sql_block_id'], block_id)
        self.assertEqual([d['id'] for d in actual['demands']], [0, 1, 2])
        self.assertEqual(actual['finite_block']['ids'], [0, 1, 2])
        for compiled in actual['finite_block']['templates'].values():
            self.assertEqual(compiled['sql'].count('UNION ALL'), 2)
            self.assertEqual(compiled['sql'].count('LIMIT 2049'), 3)
            self.assertTrue({'block_origin_0', 'block_origin_1', 'block_origin_2'} <=
                            {s[0] for s in compiled['slots']})

    def test_real_jdrive_loop_and_visit_share_one_tree_certificate(self):
        _, arch, spec = self.apps['jdrive']
        catalog = spec['access_plan']['sql_blocks']
        self.assertEqual(len(catalog), 1)
        block_id, block = next(iter(catalog.items()))
        self.assertEqual(block['kind'], 'output_tree')
        self.assertEqual(block['ability'], 'walk')
        self.assertTrue(block['certificate_key'])
        regions = [r for r in spec['interability_regions']['regions'].values() if r['kind'] == 'output_tree']
        self.assertEqual(len(regions), 1)
        tree = regions[0]
        self.assertEqual(tree['sql_block_id'], block_id)
        self.assertEqual(tree['predicates'], [['trashed', '==', False]])
        declaration = next(a for a in arch.get_methods() if a.py_resolve_name() == 'walk')
        locations = []
        for statement in AccessCompiler(arch).body(declaration):
            for node in statement.get_all_sub_nodes(u.EdgeRefTrailer):
                try:
                    matched = path_spec(node) == {k: tree[k] for k in ('hops', 'predicates')}
                except (ValueError, AttributeError, TypeError):
                    matched = False
                if matched:
                    locations.append((node.loc.first_line, node.loc.col_start))
        self.assertEqual(len(locations), 2)
        self.assertEqual({(m['line'], m['column']) for m in block['members']}, set(locations))
        self.assertEqual(len({m['native_shape_key'] for m in block['members']}), 1)
        self.assertTrue(all(spec['access_plan']['background_sql']['programs'][k]['sql_block_id'] == block_id
                            for k in block['program_keys']))
        self.assertIn('WITH RECURSIVE', tree['templates']['gated']['sql'])

    def test_catalog_identity_is_idempotent_on_actual_compiled_asts(self):
        for _, arch, spec in self.apps.values():
            repeated = compile_checkpoint_plan(arch)
            self.assertEqual(repeated['access_plan']['sql_blocks'], spec['access_plan']['sql_blocks'])


if __name__ == '__main__':
    unittest.main()
