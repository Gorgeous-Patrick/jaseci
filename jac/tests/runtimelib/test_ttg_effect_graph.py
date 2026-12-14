"""Pure complete-result proofs for cross-ability graph ID statements.

No compiler or database is used: rows model the public twelve-column SQL
contract. Negative cases must reject the whole result, never invent empty paths.
"""
import copy
import importlib.util
import json
from pathlib import Path
import unittest
from uuid import UUID


# Keep these row-proof tests runnable independently of Jac compilation/bootstrap.
_path = Path(__file__).resolve().parents[2] / 'jaclang/runtime/ttg_effect_graph.py'
_spec = importlib.util.spec_from_file_location('_ttg_effect_graph_rowproof', _path)
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)
validate_graph_rows = _module.validate_graph_rows


class EffectGraphRowProofTests(unittest.TestCase):
    def setUp(self):
        self.module = 'example.graph'
        self.root, self.part, self.child, self.material = [UUID(int=i) for i in range(1, 5)]
        self.cert = dict(source_type='Root', handlers=[dict(source_type=n) for n in ('Root', 'Part', 'Material')],
            rules=[
                dict(rule_id=0, source_type='Root', hops=[[None, 'Part', 2]], predicates=[['open', '==', True]]),
                dict(rule_id=1, source_type='Part', hops=[['Subassembly', 'Part', 2]], predicates=[['open', '==', True]]),
                dict(rule_id=2, source_type='Part', hops=[['Consumes', 'Material', 2]], predicates=[['available', '==', True]])])
        self.bindings = {
            'Root': dict(module=self.module, fields={}),
            'Part': dict(module=self.module, fields={'open': 'bool', 'level': 'int'}),
            'Material': dict(module=self.module, fields={'available': 'bool', 'mass': 'int'})}

    def props(self, kind, **changes):
        fields = {'Root': {}, 'Part': {'open': True, 'level': 1},
                  'Material': {'available': True, 'mass': 7}}[kind].copy()
        fields.update(changes)
        return {'archetype': fields}

    def row(self, source, source_type, rule, target=None, target_type=None, *,
            edge=101, ordinal=1, arity=1, source_props=None, target_props=None):
        return [str(source), str(target) if target is not None else None,
                str(UUID(int=edge)) if target is not None else None,
                target_type, self.module if target is not None else None,
                ordinal if target is not None else None, arity if target is not None else None,
                source_props if source_props is not None else self.props(source_type),
                target_props if target_props is not None else self.props(target_type) if target is not None else None,
                source_type, self.module, rule]

    def rows(self):
        return [self.row(self.root, 'Root', 0, self.part, 'Part'),
                self.row(self.part, 'Part', 1, self.child, 'Part', edge=102),
                self.row(self.part, 'Part', 2, self.material, 'Material', edge=103),
                self.row(self.child, 'Part', 1), self.row(self.child, 'Part', 2),
                self.row(self.material, 'Material', -1)]

    def validate(self, rows, limit=2048):
        return validate_graph_rows(self.cert, rows, self.bindings, self.root, limit)

    def rejected(self, rows):
        with self.assertRaises((ValueError, TypeError, KeyError, IndexError)):
            self.validate(rows)

    def test_complete_multi_type_graph_preserves_each_rule(self):
        groups, types = self.validate(self.rows())
        self.assertEqual(types, {self.root: 'Root', self.part: 'Part', self.child: 'Part', self.material: 'Material'})
        self.assertEqual(groups[(self.root, 0)][0][:2], (self.part, UUID(int=101)))
        self.assertEqual(groups[(self.part, 1)][0][0], self.child)
        self.assertEqual(groups[(self.part, 2)][0][0], self.material)
        self.assertEqual(groups[(self.material, -1)], [])

    def test_empty_seed_is_a_complete_empty_query(self):
        groups, types = self.validate([self.row(self.root, 'Root', 0)])
        self.assertEqual(groups, {(self.root, 0): []})
        self.assertEqual(types, {self.root: 'Root'})

    def test_source_json_and_structured_properties_both_supported(self):
        rows = self.rows()
        for row in rows:
            row[7] = json.dumps(row[7])
            if row[8] is not None:
                row[8] = json.dumps(row[8])
        self.assertEqual(self.validate(rows), self.validate(self.rows()))

    def test_filtered_out_candidate_needs_no_descendant_origin(self):
        row = self.row(self.root, 'Root', 0, self.part, 'Part', target_props=self.props('Part', open=False))
        groups, types = self.validate([row])
        self.assertEqual(groups, {(self.root, 0): []})
        self.assertEqual(types, {self.root: 'Root'})

    def test_shared_descendant_preserves_each_native_path(self):
        rows = self.rows()
        rows[4] = self.row(self.child, 'Part', 2, self.material, 'Material', edge=104)
        groups, _ = self.validate(rows)
        self.assertEqual(groups[(self.part, 2)][0][0], self.material)
        self.assertEqual(groups[(self.child, 2)][0][0], self.material)

    def test_parallel_edges_preserve_multiplicity(self):
        rows = self.rows()
        rows[0][6] = 2
        rows.insert(1, self.row(self.root, 'Root', 0, self.part, 'Part', edge=104, ordinal=2, arity=2))
        groups, _ = self.validate(rows)
        self.assertEqual([p[0] for p in groups[(self.root, 0)]], [self.part, self.part])
        self.assertEqual([p[1] for p in groups[(self.root, 0)]], [UUID(int=101), UUID(int=104)])

    def test_missing_whole_branch_is_not_empty(self):
        rows = self.rows(); del rows[4]
        self.rejected(rows)

    def test_missing_terminal_source_is_not_covered(self):
        self.rejected(self.rows()[:-1])

    def test_disconnected_extra_origin_is_rejected(self):
        self.rejected(self.rows() + [self.row(UUID(int=99), 'Material', -1)])

    def test_partial_arity_and_changed_arity_reject(self):
        rows = self.rows(); rows[0][6] = 2
        self.rejected(rows)
        rows.insert(1, self.row(self.root, 'Root', 0, self.part, 'Part', edge=104, ordinal=2, arity=3))
        self.rejected(rows)

    def test_duplicate_or_skipped_ordinal_reject(self):
        for ordinal in (1, 3):
            with self.subTest(ordinal=ordinal):
                rows = self.rows(); rows[0][6] = 2
                rows.insert(1, self.row(self.root, 'Root', 0, self.part, 'Part', edge=104, ordinal=ordinal, arity=2))
                self.rejected(rows)

    def test_invalid_and_duplicate_empty_markers_reject(self):
        rows = self.rows(); rows[3][2] = str(UUID(int=102))
        self.rejected(rows)
        rows = self.rows(); rows.append(copy.deepcopy(rows[3]))
        self.rejected(rows)
        rows = self.rows(); rows[3][8] = self.props('Part')
        self.rejected(rows)

    def test_empty_then_nonempty_same_branch_reject(self):
        rows = self.rows()
        rows.insert(1, self.row(self.root, 'Root', 0))
        self.rejected(rows)

    def test_unknown_rule_and_terminal_nonempty_reject(self):
        rows = self.rows(); rows[0][11] = 22
        self.rejected(rows)
        rows = self.rows(); rows[-1] = self.row(self.material, 'Material', -1, self.part, 'Part')
        self.rejected(rows)

    def test_wrong_target_dispatch_or_module_reject(self):
        rows = self.rows(); rows[0][3] = 'Material'; rows[0][8] = self.props('Material')
        self.rejected(rows)
        rows = self.rows(); rows[0][4] = 'foreign.module'
        self.rejected(rows)

    def test_wrong_source_module_and_field_type_reject(self):
        rows = self.rows(); rows[1][10] = 'foreign.module'
        self.rejected(rows)
        rows = self.rows(); rows[1][7] = self.props('Part', level=True)
        self.rejected(rows)

    def test_malformed_predicate_is_not_false(self):
        for value in (1, 'true', None):
            with self.subTest(value=value):
                rows = [self.row(self.root, 'Root', 0, self.part, 'Part', target_props=self.props('Part', open=value))]
                self.rejected(rows)

    def test_invalid_uuid_in_rejected_candidate_still_rejects(self):
        for column in (1, 2):
            with self.subTest(column=column):
                rows = [self.row(self.root, 'Root', 0, self.part, 'Part', target_props=self.props('Part', open=False))]
                rows[0][column] = 'not-a-uuid'
                self.rejected(rows)

    def test_cycle_preserves_each_rule_without_changing_native_traversal(self):
        rows = self.rows()
        rows[3] = self.row(self.child, 'Part', 1, self.part, 'Part', edge=104)
        before = copy.deepcopy(rows)
        groups, _ = self.validate(rows)
        self.assertEqual(rows, before)
        self.assertEqual(groups[(self.child, 1)][0][0], self.part)

    def test_self_loop_retains_native_edge(self):
        rows = self.rows()
        rows[3] = self.row(self.child, 'Part', 1, self.child, 'Part', edge=104)
        groups, _ = self.validate(rows)
        self.assertEqual(groups[(self.child, 1)][0][:2], (self.child, UUID(int=104)))

    def test_disconnected_cyclic_component_rejects(self):
        rows = self.rows()
        for a, b in ((UUID(int=8), UUID(int=9)), (UUID(int=9), UUID(int=8))):
            rows += [self.row(a, 'Part', 1, b, 'Part'), self.row(a, 'Part', 2)]
        self.rejected(rows)

    def test_noninteger_tags_and_ordinals_reject(self):
        for column, value in ((11, True), (11, '0'), (5, True), (6, '1')):
            with self.subTest(column=column, value=value):
                rows = self.rows(); rows[0][column] = value
                self.rejected(rows)

    def test_row_shape_and_budget_reject(self):
        self.rejected([])
        rows = self.rows(); rows[0].append('extra')
        self.rejected(rows)
        with self.assertRaises(ValueError):
            self.validate(self.rows(), limit=5)
        self.validate(self.rows(), limit=6)

    def test_target_and_later_source_dispatch_must_agree(self):
        rows = [self.row(self.root, 'Root', 0, self.part, 'Part'),
                self.row(self.part, 'Material', -1)]
        self.rejected(rows)

    def test_root_source_dispatch_must_match_bound_certificate(self):
        self.rejected([self.row(self.root, 'Material', -1)])

    def test_same_uid_source_target_and_branch_properties_agree(self):
        rows = self.rows(); rows[1][7] = self.props('Part', level=2)
        self.rejected(rows)
        rows = self.rows(); rows[2][7] = self.props('Part', level=2)
        self.rejected(rows)

    def test_filtered_target_identity_cannot_conflict_with_reached_source(self):
        rows = self.rows()
        # A second rule claims the already reached Part is closed. Even though
        # this candidate would be filtered out, one snapshot cannot have both.
        rows[3] = self.row(self.child, 'Part', 1, self.part, 'Part',
                           target_props=self.props('Part', open=False), edge=104)
        self.rejected(rows)


if __name__ == '__main__':
    unittest.main()
