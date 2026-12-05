"""Access SSA, ordered constant selection and whole-block compiler regression."""
import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from jaclang.compiler.driver.program import JacProgram
from jaclang.compiler.frontend import unitree as u
from jaclang.runtime.ttg_access_dependencies import compile_dependency_certificate, compile_dependency_templates
from jaclang.runtime.ttg_dependencies import compile_checkpoint_plan
from jaclang.runtime.ttg_templates import bind_template


class AccessDependencyCompilerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = (Path(__file__).parent / 'fixtures/access_dependencies/app.jac').read_text()
        cls.cert, cls.plan = cls.compile(cls.source, checkpoint=True)

    @staticmethod
    def compile(source, checkpoint=False):
        with TemporaryDirectory(prefix='access-dependency-') as directory:
            path = Path(directory) / 'app.jac'; path.write_text(source)
            p = JacProgram(); m = p.compile(str(path), no_cgen=True)
            if p.errors_had:
                raise AssertionError([str(e) for e in p.errors_had])
            arch = next(a for a in m.get_all_sub_nodes(u.Archetype) if a.name.value == 'ReadDocument')
            cert = compile_dependency_certificate(arch)
            if checkpoint:
                plan = compile_checkpoint_plan(arch)
                assert plan == compile_checkpoint_plan(arch), 'Non-idempotent dependency plan'
                return cert, plan
            return cert

    def test_one_block_five_reads_all_abilities(self):
        catalog = self.plan['access_plan']['sql_blocks']
        self.assertEqual(len(catalog), 1)
        block = next(iter(catalog.values()))
        self.assertEqual(block['member_ids'], ['0', '1', '2', '3', '4'])
        self.assertEqual(block['abilities'], ['start', 'document', 'version', 'body'])
        self.assertEqual(self.cert['traversal'], 'access_dependencies')
        regions = self.plan['interability_regions']['regions']
        self.assertEqual(len({id(regions[str(self.plan['entries'][a])]) for a in block['abilities']}), 1)

    def test_fields_are_upstream_dependencies_not_initial_walker_values(self):
        self.assertEqual(self.cert['rules'][3]['predicates'][0][2], ['field', 1, 'latest'])
        self.assertEqual(self.cert['rules'][4]['predicates'][0][2], ['field', 2, 'body_key'])
        self.assertNotIn('latest', self.cert['inputs'])
        self.assertNotIn('body_key', self.cert['inputs'])
        self.assertEqual([r['origin_stage'] for r in self.cert['rules']], [0, 0, 0, 1, 2])

    def test_nonzero_constant_selector_supported_on_unique_native_nodes(self):
        cert = self.compile(self.source.replace('documents[0]', 'documents[1]'))
        self.assertEqual(cert['handlers'][1]['parent']['index'], 1)
        sql = compile_dependency_templates(cert)['templates']['open']['sql']
        self.assertIn('DISTINCT ON (target_id)', sql)
        self.assertIn('ORDER BY ord LIMIT 1 OFFSET 1', sql)
        self.assertIn('target_id AS node_id', sql)
        self.assertNotIn("CAST(c.ctx->'", sql)

    def test_sql_is_static_parameterized_and_contains_all_independent_branches(self):
        compiled = compile_dependency_templates(self.cert)
        self.assertEqual(compiled['path_filtering'], 'sql')
        for mode in ('open', 'gated'):
            desc = compiled['templates'][mode]
            self.assertEqual(desc['sql'].count(' UNION ALL '), 4)
            self.assertEqual(len(compiled['native_rules'][mode]), 5)
            values = {'origin': __import__('uuid').UUID(int=1), 'row_limit': 2049}
            values.update({'input_' + n: json.dumps({'int': 42, 'str': "'; DROP TABLE x; --", 'bool': False}[t]) for n,t in self.cert['inputs'].items()})
            if mode == 'gated':
                values.update(actor_uuid=__import__('uuid').UUID(int=2), actor_text=str(__import__('uuid').UUID(int=2)))
            bound = bind_template(desc, values)
            self.assertNotIn('DROP TABLE', bound.sql)
            self.assertIn('CAST(:input_title AS jsonb)', bound.sql)
            self.assertIn("n.props->'archetype'", bound.sql)
            self.assertNotIn("target_id IS NOT NULL AND", bound.sql)

    def test_unsupported_effects_and_unproved_selectors_decline(self):
        variants = [
            self.source.replace('documents[0]', 'documents[self.key]'),
            self.source.replace('documents[0]', 'documents[-1]'),
            self.source.replace('documents[0]', 'documents[True]'),
            self.source.replace('self.latest = here.latest;', 'here.latest = 3; self.latest = here.latest;'),
            self.source.replace('self.latest = here.latest;', 'self.latest = -here.latest;'),
            self.source.replace('self.latest = here.latest;', 'self.latest = not here.latest;'),
            self.source.replace('visit [versions[0]];', 'if self.key > 0 { visit [versions[0]]; }'),
            self.source.replace('label = restriction.label;', 'self.document_key = restriction.document;'),
            self.source.replace('raise ValueError("Missing body")', 'raise RuntimeError("Missing body")'),
        ]
        for source in variants:
            with self.subTest(source=source):
                self.assertIsNone(self.compile(source))

    def test_local_alias_carries_same_dependency(self):
        source = self.source.replace('self.latest = here.latest;', 'latest_alias = here.latest; self.latest = latest_alias;')
        cert = self.compile(source)
        self.assertEqual(cert['rules'][3]['predicates'][0][2], ['field', 1, 'latest'])

    def test_loop_overwrite_cannot_leave_stale_local_dependency(self):
        source = self.source.replace('restrictions =', 'label = 1; restrictions =', 1).replace('label = restriction.label;', 'label = restriction.document;').replace('key == self.latest', 'key == label')
        self.assertIsNone(self.compile(source))


if __name__ == '__main__':
    unittest.main()
