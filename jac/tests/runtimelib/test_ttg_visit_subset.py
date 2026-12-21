"""Conservative filtered-visit proof. No application imports or DB needed."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jaclang.compiler.driver.program import JacProgram
from jaclang.compiler.frontend import unitree as u
from jaclang.runtime.ttg_visit_dependencies import compile_visit_certificate

SOURCE = """
node Item { has id: str, blocked: bool, tags: list[str]; }
edge Link {}
walker Browse {
    has enabled: bool, keys: list[str], state: dict[str, list[str] | None];
    def keep(item: Item, tags: list[str] | None) -> bool {
        if item.blocked and self.enabled { return False; }
        if tags is None { return True; }
        return any(t in self.keys for t in tags);
    }
    can read with Item entry {
        prev = self.state.pop(here.id);
        found = [->:Link:->[?:Item]];
        subset: list[Item] = [];
        for element in found {
            tags = element.tags if element.blocked else prev;
            if self.keep(element, tags) {
                self.state[element.id] = tags;
                subset.append(element);
            }
        }
        if not subset { return; }
        visit : 0 : subset;
    }
}
"""


class FilteredVisit(unittest.TestCase):
    def compile(self, src):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'example.jac'
            path.write_text(src)
            c = JacProgram()
            m = c.compile(str(path), no_cgen=True)
            self.assertFalse(c.errors_had, [str(e) for e in c.errors_had])
            arch = next(a for a in m.get_all_sub_nodes(u.Archetype) if a.name.value == 'Browse')
            return compile_visit_certificate(arch)

    def test_native_only(self):
        cert = self.compile(SOURCE)
        self.assertTrue(cert['conditional'])
        self.assertTrue(cert['visits'][0]['filtered_subset'])
        self.assertTrue(cert['visits'][0]['conditional'])
        self.assertEqual(cert['primitive_fields']['Item']['tags'], 'list[str]')
        self.assertEqual(cert['rules'][0]['source_guards'], [])
        self.assertEqual(cert['rules'][0]['predicates'], [])
        self.assertEqual(cert['native_predicates']['keep']['args'], ['self','item','tags'])
        self.assertIn('any',cert['builtins'])

    def test_unsafe_predicate(self):
        for change in ('item.blocked = True;', 'self.enabled = False;', 'tmp = [->:Link:->[?:Item]];'):
            with self.subTest(change=change):
                self.assertIsNone(self.compile(SOURCE.replace('if item.blocked', change+' if item.blocked')))

    def test_unsafe_subset(self):
        for replacement in ('subset.append(here);', 'subset.append(element); subset.append(element);',
                            'element = here; subset.append(element);', 'copy_list = subset; subset.append(element);'):
            with self.subTest(replacement=replacement):
                self.assertIsNone(self.compile(SOURCE.replace('subset.append(element);', replacement)))

    def test_modified_before_visit(self):
        for change in ('subset.pop();', 'other = subset;', 'subset = found;'):
            with self.subTest(change=change):
                self.assertIsNone(self.compile(SOURCE.replace('visit :', change+' visit :')))

    def test_no_borrowed_mutation(self):
        for change in ("if tags is not None { tags.pop(); }", "alias = self.state[element.id]; if alias is not None { alias.append('other'); }"):
            self.assertIsNone(self.compile(SOURCE.replace('subset.append', change + ' subset.append')))

    def test_arbitrary_callback(self):
        self.assertIsNone(self.compile(SOURCE.replace('t in self.keys','t.upper() in self.keys')))
