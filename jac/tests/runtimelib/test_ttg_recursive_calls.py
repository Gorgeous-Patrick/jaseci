"""Compile unchanged business helpers; reject effects outside the certificate."""
import ast
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jaclang.compiler.driver.program import JacProgram
from jaclang.compiler.frontend import unitree as u
from jaclang.runtime.ttg_dependencies import compile_checkpoint_plan
from jaclang.runtime.ttg_recursive_calls import compile_recursive_call_certificate


FIXTURES = Path(__file__).parent / 'fixtures/recursive_calls'


class RecursiveCompilerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.examples = {}
        for file, walker, helper in (('openmrs', 'ConceptSetRead', 'expand'),
                                     ('keycloak', 'AttributeRead', 'group_values')):
            compiler = JacProgram()
            module = compiler.compile(str(FIXTURES / (file + '.jac')))
            if compiler.errors_had:
                raise AssertionError([str(e) for e in compiler.errors_had])
            arch = next(a for a in module.get_all_sub_nodes(u.Archetype) if a.name.value == walker)
            method = next(a for a in arch.get_methods() if a.py_resolve_name() == helper)
            cert = compile_recursive_call_certificate(arch, method)
            if cert is None:
                raise AssertionError('Actual business helper rejected: ' + file)
            cls.examples[file] = (module, arch, cert)

    def test_original_openmrs_has_one_block_and_region(self):
        _, arch, cert = self.examples['openmrs']
        plan = compile_checkpoint_plan(arch)['access_plan']
        self.assertEqual(len(plan['sql_blocks']), 1)
        self.assertEqual(len(plan['sql_regions']), 1)
        self.assertEqual(cert['forecast_target'], 'activation')
        self.assertEqual(cert['successor_bool_field'], 'is_set')
        self.assertEqual(cert['rules'][1]['origin_rule'], 0)
        self.assertFalse(cert['rules'][1]['conditional_transition'])

    def test_keycloak_parent_is_not_required_in_attribute_block(self):
        _, arch, cert = self.examples['keycloak']
        plan = compile_checkpoint_plan(arch)['access_plan']
        self.assertEqual(len(plan['sql_blocks']), 3)
        self.assertEqual(len(plan['sql_regions']), 1)
        self.assertEqual(cert['forecast_target'], 'continuation')
        self.assertTrue(cert['rules'][1]['conditional_transition'])
        self.assertEqual(cert['self_inputs'], {'attribute_name': 'str', 'aggregate': 'bool'})
        self.assertEqual(cert['primitive_fields']['Group']['parent_key'], 'str | None')

    def test_actual_generated_helpers_have_entry_then_read_hooks(self):
        for file, (module, arch, cert) in self.examples.items():
            tree = module.gen.py_ast[0]
            method = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
                          and n.name == cert['helper_name'])
            hooks = [n for n in ast.walk(method) if isinstance(n, ast.Call)
                     and isinstance(n.func, ast.Attribute) and n.func.attr == 'recursive_checkpoint']
            self.assertEqual(len(hooks), 2, file)
            self.assertEqual([n.args[-2].value for n in hooks], ['entry', 'read'])
            self.assertTrue(all(isinstance(n.args[1], ast.Name) and n.args[1].id == cert['origin_arg'] for n in hooks))
            self.assertTrue(module.gen.py_bytecode)

    def test_repeated_catalog_compilation_is_identical(self):
        for module, arch, cert in self.examples.values():
            left = compile_checkpoint_plan(arch)['access_plan']
            right = compile_checkpoint_plan(arch)['access_plan']
            self.assertEqual(left['sql_blocks'], right['sql_blocks'])
            self.assertEqual(left['sql_regions'], right['sql_regions'])

    def test_renaming_does_not_depend_on_application_names(self):
        source = (FIXTURES / 'openmrs.jac').read_text()
        for old, new in (('ConceptSetRead', 'OtherWalker'), ('expand', 'descend'),
                         ('ConceptMember', 'Membership'), ('Concept', 'Item'), ('is_set', 'can_expand')):
            source = source.replace(old, new)
        cert = self.compile_variant(source, 'OtherWalker', 'descend')
        self.assertIsNotNone(cert)
        self.assertEqual(cert['successor_bool_field'], 'can_expand')

    def compile_variant(self, source, walker, helper):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'app.jac'; path.write_text(source)
            compiler = JacProgram(); module = compiler.compile(str(path), no_cgen=True)
            self.assertFalse(compiler.errors_had, [str(e) for e in compiler.errors_had])
            arch = next(a for a in module.get_all_sub_nodes(u.Archetype) if a.name.value == walker)
            method = next(a for a in arch.get_methods() if a.py_resolve_name() == helper)
            return compile_recursive_call_certificate(arch, method)

    def test_mutating_graph_resetting_seen_and_changed_guard_decline(self):
        source = (FIXTURES / 'openmrs.jac').read_text()
        variants = [source.replace('self.seen.add(current.key);',
                                   'self.seen.add(current.key); current.key = "changed";'),
                    source.replace('self.seen.add(current.key);',
                                   'self.seen.add(current.key); self.seen.clear();'),
                    source.replace('if child.is_set', 'if not child.is_set')]
        for changed in variants:
            self.assertIsNone(self.compile_variant(changed, 'ConceptSetRead', 'expand'))

    def test_changed_query_predicate_declines_without_breaking_compilation(self):
        source = (FIXTURES / 'keycloak.jac').read_text().replace('name==self.attribute_name', 'name!=self.attribute_name')
        self.assertIsNone(self.compile_variant(source, 'AttributeRead', 'group_values'))


if __name__ == '__main__':
    unittest.main()
