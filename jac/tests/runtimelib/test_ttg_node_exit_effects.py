"""Node exits cannot be skipped by homogeneous traversal effect proofs.

Proof checks must not execute a callback; native execution remains responsible
for its graph writes/queue effects. These regressions require no database.
"""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from jaclang.runtime.ttg_output_tree import validate_node_effects, resolve_output_tree
from jaclang.runtime.archetype import NodeArchetype


class NodeExitEffectTests(unittest.TestCase):
    def test_no_node_exits_accepts(self):
        class Plain:
            _jac_exit_funcs_ = []
        validate_node_effects(Plain)

    def test_matching_and_untyped_exits_decline_without_execution(self):
        calls = []
        def mutate(*args):
            calls.append(args)
            raise AssertionError('Proof executed native callback')
        for trigger in (None, object):
            node = type('ExitNode', (), {'_jac_exit_funcs_': [
                SimpleNamespace(name='mutate', trigger=trigger, func=mutate)]})
            with self.subTest(trigger=trigger), self.assertRaises(ValueError):
                validate_node_effects(node)
        self.assertEqual(calls, [])

    def test_inherited_node_exit_is_not_hidden(self):
        class Parent:
            _jac_exit_funcs_ = [SimpleNamespace(name='mutate')]
        class Child(Parent):
            pass
        with self.assertRaises(ValueError): validate_node_effects(Child)

    def test_actual_homogeneous_resolver_declines_before_graph_query_or_sql(self):
        calls = []
        def mutate(*args): calls.append(args)
        node = type('ExitNode', (NodeArchetype,), {'__jac_base__': True,
            '_jac_exit_funcs_': [SimpleNamespace(name='mutate', trigger=None, func=mutate)]})
        walker = type('Walker', (), {'_jac_exit_funcs_': []})()
        certificate = dict(source_type='ExitNode', hops=[['Edge', 'ExitNode', 2]],
                           ability='walk', exit_abilities=[], predicates=[])
        metrics = {}
        with patch('jaclang.runtime.ttg_continuation.continuation_type', return_value=node), \
             patch('jaclang.runtime.ttg_frontier.template_type_matches', return_value=True), \
             patch('jaclang.runtime.ttg_dependencies._trace_entry_handlers', return_value=['walk']), \
             patch('jaclang.runtime.ttg_dependencies._trace_node_effects'), \
             patch('jaclang.runtime.graph_query.GraphQuery', side_effect=AssertionError('Constructed query before exit proof')):
            result = resolve_output_tree(SimpleNamespace(), SimpleNamespace(), walker,
                None, 0, {'node_type': node}, [], None, 2048, metrics, None, certificate)
        self.assertIsNone(result)
        self.assertEqual(metrics['region_fallbacks'], 1)
        self.assertEqual(calls, [])


if __name__ == '__main__': unittest.main()
