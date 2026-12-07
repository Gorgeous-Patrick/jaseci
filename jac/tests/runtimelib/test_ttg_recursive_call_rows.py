"""Focused pure tests for the recursive-call row decoder."""
from __future__ import annotations

import json
import unittest
from uuid import UUID

from jaclang.runtime.ttg_recursive_call_rows import validate_recursive_rows


def uid(n: int) -> str:
    return str(UUID(int=n))


def props(**fields):
    return json.dumps({'archetype': fields})


def row(src, dst, edge, target_type, target_module, ordinal, arity,
        source_props, target_props, source_type, source_module, rule_id):
    return (uid(src), None if dst is None else uid(dst),
            None if edge is None else uid(edge), target_type, target_module,
            ordinal, arity, props(**source_props),
            None if target_props is None else props(**target_props),
            source_type, source_module, rule_id)


CONCEPT_BINDINGS = {
    'Concept': {'module': 'openmrs', 'fields': {'is_set': 'bool'}},
    'Member': {'module': 'openmrs', 'fields': {'label': 'str'}},
}
CONCEPT_CERT = {
    'source_type': 'Concept',
    'successor_rule': 1,
    'successor_bool_field': 'is_set',
    'rules': [
        {'rule_id': 0, 'source_type': 'Concept', 'hops': [('HAS_MEMBER', 'Member', 1)]},
        {'rule_id': 1, 'source_type': 'Member', 'hops': [('MEMBER_CONCEPT', 'Concept', 1)],
         'origin_rule': 0},
    ],
}


def concept_rows():
    # Root -> Member -> Concept -> the same Member is a legal cycle/shared node.
    # The Concept child is present as an origin because is_set is true.
    return [
        row(1, 2, 10, 'Member', 'openmrs', 1, 2, {'is_set': True}, {'label': 'm'}, 'Concept', 'openmrs', 0),
        row(1, 2, 15, 'Member', 'openmrs', 2, 2, {'is_set': True}, {'label': 'm'}, 'Concept', 'openmrs', 0),
        row(2, 3, 11, 'Concept', 'openmrs', 1, 1, {'label': 'm'}, {'is_set': True}, 'Member', 'openmrs', 1),
        row(3, 2, 12, 'Member', 'openmrs', 1, 1, {'is_set': True}, {'label': 'm'}, 'Concept', 'openmrs', 0),
    ]


class RecursiveCallRowsTests(unittest.TestCase):
    def decode_concepts(self, rows):
        return validate_recursive_rows(CONCEPT_CERT, rows, CONCEPT_BINDINGS,
                                       uid(1), {}, 32, True)

    def test_recursive_cycle_shared_target_and_order_are_preserved(self):
        groups, source_types = self.decode_concepts(concept_rows())
        self.assertEqual([item[0] for item in groups[(UUID(int=1), 0)]],
                         [UUID(int=2), UUID(int=2)])
        self.assertEqual(groups[(UUID(int=3), 0)][0][0], UUID(int=2))
        self.assertEqual(source_types[UUID(int=2)], 'Member')
        self.assertEqual(source_types[UUID(int=3)], 'Concept')

    def test_all_member_targets_require_their_scoped_rule_even_when_nonset(self):
        rows = [row(1, 2, 10, 'Member', 'openmrs', 1, 1,
                    {'is_set': False}, {'label': 'm'}, 'Concept', 'openmrs', 0)]
        with self.assertRaisesRegex(ValueError, 'required recursive-call origin dependency'):
            self.decode_concepts(rows)

    def test_set_successor_origin_is_optional_but_nonset_successor_is_forbidden(self):
        rows = [
            row(1, 2, 10, 'Member', 'openmrs', 1, 1, {'is_set': True}, {'label': 'm'}, 'Concept', 'openmrs', 0),
            row(2, 3, 11, 'Concept', 'openmrs', 1, 1, {'label': 'm'}, {'is_set': True}, 'Member', 'openmrs', 1),
        ]
        self.decode_concepts(rows)
        rows[1] = row(2, 3, 11, 'Concept', 'openmrs', 1, 1, {'label': 'm'}, {'is_set': False}, 'Member', 'openmrs', 1)
        rows.append(row(3, None, None, None, None, None, None,
                        {'is_set': False}, None, 'Concept', 'openmrs', 0))
        with self.assertRaisesRegex(ValueError, 'pruned recursive-call origin'):
            self.decode_concepts(rows)

    def test_base_excludes_successor_origins_even_when_successor_guard_is_true(self):
        rows = concept_rows()
        with self.assertRaisesRegex(ValueError, 'pruned recursive-call origin'):
            validate_recursive_rows(CONCEPT_CERT, rows, CONCEPT_BINDINGS,
                                    uid(1), {}, 32, False)

    def test_missing_mandatory_member_origin_is_rejected_before_source_rows_exist(self):
        rows = [row(1, 2, 10, 'Member', 'openmrs', 1, 1,
                    {'is_set': True}, {'label': 'm'}, 'Concept', 'openmrs', 0)]
        with self.assertRaisesRegex(ValueError, 'Missing required recursive-call origin dependency'):
            self.decode_concepts(rows)

    def test_disconnected_cycle_is_rejected_even_when_each_origin_has_incoming_edges(self):
        rows = concept_rows() + [
            row(4, 5, 13, 'Concept', 'openmrs', 1, 1, {'label': 'x'}, {'is_set': True}, 'Member', 'openmrs', 1),
            row(5, 4, 14, 'Member', 'openmrs', 1, 1, {'is_set': True}, {'label': 'x'}, 'Concept', 'openmrs', 0),
        ]
        with self.assertRaisesRegex(ValueError, 'Disconnected recursive-call origin cycle'):
            self.decode_concepts(rows)

    def test_row_limit_is_enforced_before_validation(self):
        with self.assertRaisesRegex(ValueError, 'row budget'):
            validate_recursive_rows(CONCEPT_CERT, concept_rows(), CONCEPT_BINDINGS,
                                    uid(1), {}, 2, True)

    def test_conflicting_source_target_identity_for_same_uuid_is_rejected(self):
        rows = concept_rows() + [
            row(3, 2, 15, 'Member', 'openmrs', 2, 3,
                {'is_set': True}, {'label': 'different'}, 'Concept', 'openmrs', 0),
        ]
        with self.assertRaisesRegex(ValueError, 'Conflicting recursive-call node identity'):
            self.decode_concepts(rows)

    def test_emitted_row_failing_query_predicate_is_rejected_not_filtered(self):
        cert = {
            'rules': [{'rule_id': 0, 'source_type': 'Group', 'hops': [('HAS', 'Attribute', 1)],
                       'predicates': [['name', '==', ['input', 'wanted'], 'str']]}],
        }
        bindings = {
            'Group': {'module': 'keycloak', 'fields': {'name': 'str'}},
            'Attribute': {'module': 'keycloak', 'fields': {'name': 'str'}},
        }
        rows = [row(1, 2, 10, 'Attribute', 'keycloak', 1, 1,
                    {'name': 'g'}, {'name': 'other'}, 'Group', 'keycloak', 0)]
        with self.assertRaisesRegex(ValueError, 'fails certified query predicate'):
            validate_recursive_rows(cert, rows, bindings, uid(1), {'wanted': 'expected'}, 8, False)

    def test_keycloak_conditional_parent_null_marker_and_base_exclusion(self):
        cert = {
            'source_type': 'Group', 'successor_rule': 1,
            'rules': [
                {'rule_id': 0, 'source_type': 'Group', 'hops': [('HAS_ATTR', 'Attribute', 1)]},
                {'rule_id': 1, 'source_type': 'Group', 'hops': [('PARENT', 'Group', 1)],
                 'conditional_transition': True},
            ],
        }
        bindings = {
            'Group': {'module': 'keycloak', 'fields': {'parent_key': 'str | None'}},
            'Attribute': {'module': 'keycloak', 'fields': {'name': 'str'}},
        }
        adaptive_rows = [
            row(1, 2, 10, 'Attribute', 'keycloak', 1, 1, {'parent_key': None}, {'name': 'x'}, 'Group', 'keycloak', 0),
            row(1, None, None, None, None, None, None, {'parent_key': None}, None, 'Group', 'keycloak', 1),
        ]
        groups, _ = validate_recursive_rows(cert, adaptive_rows, bindings, uid(1), {}, 8, True)
        self.assertEqual(groups[(UUID(int=1), 1)], ())
        with self.assertRaisesRegex(ValueError, 'Conditional recursive transition cannot be an empty result'):
            validate_recursive_rows(cert, adaptive_rows, bindings, uid(1), {}, 8, False)

    def test_conditional_parent_absence_is_not_synthesized_and_child_needs_parent_path(self):
        cert = {
            'rules': [
                {'rule_id': 0, 'source_type': 'Group', 'hops': [('HAS_ATTR', 'Attribute', 1)]},
                {'rule_id': 1, 'source_type': 'Group', 'hops': [('PARENT', 'Group', 1)],
                 'conditional_transition': True},
            ],
        }
        bindings = {
            'Group': {'module': 'keycloak', 'fields': {'parent_key': 'str | None'}},
            'Attribute': {'module': 'keycloak', 'fields': {'name': 'str'}},
        }
        base = [row(1, 9, 10, 'Attribute', 'keycloak', 1, 1, {'parent_key': None}, {'name': 'x'}, 'Group', 'keycloak', 0)]
        validate_recursive_rows(cert, base, bindings, uid(1), {}, 8, False)
        child_without_parent = base + [
            row(2, 11, 11, 'Attribute', 'keycloak', 1, 1, {'parent_key': uid(3)}, {'name': 'y'}, 'Group', 'keycloak', 0),
        ]
        with self.assertRaisesRegex(ValueError, 'Foreign, unreachable, or pruned'):
            validate_recursive_rows(cert, child_without_parent, bindings, uid(1), {}, 8, True)

    def test_nullable_str_field_rejects_wrong_nonnull_type(self):
        bindings = {'Group': {'module': 'keycloak', 'fields': {'parent_key': 'str | None'}},
                    'Attribute': {'module': 'keycloak', 'fields': {'name': 'str'}}}
        cert = {'rules': [{'rule_id': 0, 'source_type': 'Group', 'hops': [('HAS', 'Attribute', 1)]}]}
        rows = [row(1, 2, 10, 'Attribute', 'keycloak', 1, 1,
                    {'parent_key': 7}, {'name': 'x'}, 'Group', 'keycloak', 0)]
        with self.assertRaisesRegex(ValueError, 'property type mismatch'):
            validate_recursive_rows(cert, rows, bindings, uid(1), {}, 8, False)

    def test_conditional_rule_can_be_absent_but_is_never_fabricated(self):
        cert = {'rules': [
            {'rule_id': 0, 'source_type': 'Group', 'hops': [('HAS', 'Attribute', 1)]},
            {'rule_id': 1, 'source_type': 'Group', 'hops': [('PARENT', 'Group', 1)], 'conditional_transition': True},
        ]}
        bindings = {'Group': {'module': 'keycloak', 'fields': {'parent_key': 'str | None'}},
                    'Attribute': {'module': 'keycloak', 'fields': {'name': 'str'}}}
        rows = [row(1, 2, 10, 'Attribute', 'keycloak', 1, 1,
                    {'parent_key': None}, {'name': 'x'}, 'Group', 'keycloak', 0)]
        groups, _ = validate_recursive_rows(cert, rows, bindings, uid(1), {}, 8, True)
        self.assertNotIn((UUID(int=1), 1), groups)

    def test_adaptive_child_group_origin_is_accepted_only_through_parent_rows(self):
        cert = {'rules': [
            {'rule_id': 0, 'source_type': 'Group', 'hops': [('HAS_ATTR', 'Attribute', 1)]},
            {'rule_id': 1, 'source_type': 'Group', 'hops': [('PARENT', 'Group', 1)],
             'conditional_transition': True},
        ]}
        bindings = {'Group': {'module': 'keycloak', 'fields': {'parent_key': 'str | None'}},
                    'Attribute': {'module': 'keycloak', 'fields': {'name': 'str'}}}
        rows = [
            row(1, 8, 10, 'Attribute', 'keycloak', 1, 1, {'parent_key': uid(2)}, {'name': 'root'}, 'Group', 'keycloak', 0),
            row(1, 2, 11, 'Group', 'keycloak', 1, 1, {'parent_key': uid(2)}, {'parent_key': None}, 'Group', 'keycloak', 1),
            row(2, 9, 12, 'Attribute', 'keycloak', 1, 1, {'parent_key': None}, {'name': 'parent'}, 'Group', 'keycloak', 0),
        ]
        groups, origins = validate_recursive_rows(cert, rows, bindings, uid(1), {}, 8, True)
        self.assertIn((UUID(int=2), 0), groups)
        self.assertEqual(origins[UUID(int=2)], 'Group')


if __name__ == '__main__':
    unittest.main()
