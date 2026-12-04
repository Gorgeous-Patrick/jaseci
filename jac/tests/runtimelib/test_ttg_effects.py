"""Closed output-expression contracts: no Jac compilation or user execution."""
import unittest

from jaclang.runtime.ttg_effects import expression_summary


class EffectExpressionTests(unittest.TestCase):
    def test_flow_output_reads_are_explicit(self):
        result = expression_summary("{'key': here.key, 'level': here.level}")
        self.assertEqual(result['reads'], ['here.key', 'here.level'])
        self.assertEqual(result['calls'], [])

    def test_primitive_helpers_have_conditional_closed_contracts(self):
        result = expression_summary('max(self.maximum, here.level)')
        self.assertEqual(result['calls'], ['max'])
        self.assertEqual(result['reads'], ['here.level', 'self.maximum'])
        self.assertEqual(expression_summary('len(self.trace)')['calls'], ['len'])

    def test_private_map_get_is_recognized(self):
        self.assertIn('self.depths', expression_summary('self.depths.get(key, 0)')['reads'])

    def test_record_constructor_is_not_executed(self):
        self.assertEqual(expression_summary('Record(value=here.key)')['calls'], ['Record'])

    def test_unknown_calls_and_hidden_effects_are_rejected(self):
        for text in ['opaque()', 'opaque(self.trace)', 'here.write(1)', 'self.trace.pop()',
                     '(x := 1)', '[f(x) for x in xs]', '{**mapping}',
                     'self.alias.field', 'here.value / 0', 'self.trace[0]']:
            with self.subTest(text=text), self.assertRaises(ValueError):
                expression_summary(text)

    def test_nested_plain_report_has_all_walker_reads(self):
        result = expression_summary("{'trace': self.trace, 'metrics': {'total': self.total}, 'n': len(self.trace)}")
        self.assertEqual(result['reads'], ['self.total', 'self.trace'])


if __name__ == '__main__':
    unittest.main()
