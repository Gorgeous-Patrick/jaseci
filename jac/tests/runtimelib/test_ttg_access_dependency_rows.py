"""Independent pure replay tests for five acyclic dependent Access reads.

The first Access has duplicate edge matches. Native list indexing chooses the
second UNIQUE node, whose properties supply later predicates. A separate root
side read remains distinct from the selected node's own outgoing reads.
"""
import copy
import importlib.util
import json
from pathlib import Path
import unittest
from uuid import UUID


_path = Path(__file__).resolve().parents[2] / 'jaclang/runtime/ttg_access_dependencies.py'
_spec = importlib.util.spec_from_file_location('_ttg_access_dependency_rowproof', _path)
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)
validate_dependency_rows = _module.validate_dependency_rows


class DependencyRowsFixture:
    def __init__(self):
        self.module = 'example.dependencies'
        self.root, self.page_a, self.page_b, self.config, self.section, self.rejected_section, self.asset, self.line = [
            UUID(int=i) for i in (1, 10, 11, 20, 30, 31, 40, 50)]
        self.inputs = {'title': 'topic', 'selected_tag': 'uninitialized-default', 'bucket': 'wrong-default'}
        self.objects = {
            self.root: self.node(self.root, 'Root'),
            self.page_a: self.node(self.page_a, 'Page', title='topic', chosen_tag='first', bucket='first-bucket'),
            self.page_b: self.node(self.page_b, 'Page', title='topic', chosen_tag='chosen', bucket='second-bucket'),
            self.config: self.node(self.config, 'Config', group='global'),
            self.section: self.node(self.section, 'Section', tag='chosen', text_key='wanted-line'),
            self.rejected_section: self.node(self.rejected_section, 'Section', tag='other', text_key='other-line'),
            self.asset: self.node(self.asset, 'Asset', bucket='second-bucket'),
            self.line: self.node(self.line, 'Line', text='wanted-line', seq=5)}
        self.bindings = {name: dict(module=self.module, fields=fields) for name, fields in {
            'Root': {}, 'Page': {'title': 'str', 'chosen_tag': 'str', 'bucket': 'str'},
            'Config': {'group': 'str'}, 'Section': {'tag': 'str', 'text_key': 'str'},
            'Asset': {'bucket': 'str'}, 'Line': {'text': 'str', 'seq': 'int'}}.items()}
        self.cert = dict(traversal='access_dependencies', source_type='Root', inputs={'title': 'str'},
            handlers=[
                dict(source_type='Root', ability='start', parent=None),
                dict(source_type='Page', ability='page', parent=dict(rule=0, index=1, guards=[0, 1])),
                dict(source_type='Section', ability='section', parent=dict(rule=2, index=0, guards=[2])),
                dict(source_type='Line', ability='line', parent=dict(rule=4, index=0, guards=[4]))],
            rules=[
                dict(rule_id=0, stage=0, origin_stage=0, hops=[['Pages', 'Page', 2]], guards=[],
                     predicates=[['title', '==', ['input', 'title'], 'str']]),
                dict(rule_id=1, stage=0, origin_stage=0, hops=[['ConfigEdge', 'Config', 2]], guards=[],
                     predicates=[['group', '==', ['constant', 'global'], 'str']]),
                dict(rule_id=2, stage=1, origin_stage=1, hops=[['Sections', 'Section', 2]], guards=[],
                     predicates=[['tag', '==', ['field', 1, 'chosen_tag'], 'str']]),
                dict(rule_id=3, stage=1, origin_stage=0, hops=[['Assets', 'Asset', 2]], guards=[],
                     predicates=[['bucket', '==', ['field', 1, 'bucket'], 'str']]),
                dict(rule_id=4, stage=2, origin_stage=2, hops=[['Lines', 'Line', 2]], guards=[],
                     predicates=[['text', '==', ['field', 2, 'text_key'], 'str']])])

    def node(self, uid, kind, **props):
        return dict(id=str(uid), type=kind, module=self.module, props={'archetype': props})

    def context(self, stage):
        sources = (self.root, self.page_b, self.section, self.line)
        return {str(i): copy.deepcopy(self.objects[sources[i]]) for i in range(stage + 1)}

    def row(self, rid, target=None, *, edge=101, ordinal=1, arity=1, context=None):
        rule = self.cert['rules'][rid]
        context = copy.deepcopy(context) if context is not None else self.context(rule['stage'])
        obj = self.objects[target] if target is not None else None
        return [rid, context[str(rule['origin_stage'])]['id'],
                str(target) if obj is not None else None,
                str(UUID(int=edge)) if obj is not None else None,
                obj['type'] if obj is not None else None,
                obj['module'] if obj is not None else None,
                ordinal if obj is not None else None, arity if obj is not None else None,
                context, copy.deepcopy(obj['props']) if obj is not None else None]

    def rows(self):
        return [self.row(0, self.page_a, edge=101, ordinal=1, arity=3),
                self.row(0, self.page_a, edge=102, ordinal=2, arity=3),
                self.row(0, self.page_b, edge=103, ordinal=3, arity=3),
                self.row(1, self.config, edge=104),
                self.row(2, self.section, edge=105, ordinal=1, arity=2),
                self.row(2, self.rejected_section, edge=106, ordinal=2, arity=2),
                self.row(3, self.asset, edge=107), self.row(4, self.line, edge=108)]

    def sql_filtered_rows(self):
        """SQL windows count only matching rows; raw legacy fixture is intact."""
        rows = self.rows()
        del rows[5]  # The rejected Section never enters the SQL ID result.
        rows[4][6], rows[4][7] = 1, 1
        return rows

    def sql_filtered_certificate(self):
        cert = copy.deepcopy(self.cert)
        cert['path_filtering'] = 'sql'
        return cert

    def validate(self, rows, *, cert=None, inputs=None, limit=2048):
        return validate_dependency_rows(cert or self.cert, rows, self.bindings, self.root,
                                        self.inputs if inputs is None else inputs, limit)


class AccessDependencyRowsTests(unittest.TestCase):
    def setUp(self):
        self.f = DependencyRowsFixture()

    def reject(self, rows, **kwargs):
        with self.assertRaises((ValueError, KeyError, TypeError, IndexError)):
            self.f.validate(rows, **kwargs)

    def test_five_complete_reads_replay_actual_selected_properties(self):
        groups, contexts, types = self.f.validate(self.f.rows())
        self.assertEqual(set(groups), set(range(5)))
        self.assertEqual([p[0] for p in groups[0]], [self.f.page_a, self.f.page_a, self.f.page_b])
        self.assertEqual(contexts[1]['1']['id'], str(self.f.page_b))
        self.assertEqual([p[0] for p in groups[2]], [self.f.section])
        self.assertEqual([p[0] for p in groups[3]], [self.f.asset])
        self.assertEqual([p[0] for p in groups[4]], [self.f.line])
        self.assertEqual(types, {self.f.root: 'Root', self.f.page_b: 'Page',
                                 self.f.section: 'Section', self.f.line: 'Line'})

    def test_duplicate_edges_do_not_shift_indexed_unique_node(self):
        rows = self.f.rows()
        rows.insert(2, self.f.row(0, self.f.page_a, edge=109, ordinal=3, arity=4))
        rows[0][7] = rows[1][7] = rows[3][7] = 4
        rows[3][6] = 4
        groups, contexts, _ = self.f.validate(rows)
        self.assertEqual(len(groups[0]), 4)
        self.assertEqual(contexts[1]['1']['id'], str(self.f.page_b))

    def test_initial_self_defaults_cannot_replace_derived_field_values(self):
        inputs = dict(self.f.inputs, selected_tag='never-used', bucket='also-unused')
        self.assertEqual(self.f.validate(self.f.rows(), inputs=inputs), self.f.validate(self.f.rows()))

    def test_root_side_read_keeps_root_origin_at_later_stage(self):
        rows = self.f.rows()
        self.assertEqual(rows[6][1], str(self.f.root))
        rows[6][1] = str(self.f.page_b)
        self.reject(rows)

    def test_wrong_sql_selected_context_is_rejected(self):
        rows = self.f.rows()
        for row in rows:
            if '1' in row[8]:
                row[8]['1'] = copy.deepcopy(self.f.objects[self.f.page_a])
                if self.f.cert['rules'][row[0]]['origin_stage'] == 1:
                    row[1] = str(self.f.page_a)
        self.reject(rows)

    def test_wrong_selected_second_stage_context_is_rejected(self):
        rows = self.f.rows()
        rows[-1][8]['2'] = copy.deepcopy(self.f.objects[self.f.rejected_section])
        rows[-1][1] = str(self.f.rejected_section)
        self.reject(rows)

    def test_empty_parent_retains_sides_but_no_descendant_proof(self):
        groups, contexts, types = self.f.validate([self.f.row(0), self.f.row(1, self.f.config)])
        self.assertEqual(groups[0], [])
        self.assertEqual(set(groups), {0, 1})
        self.assertEqual(set(contexts), {0})
        self.assertEqual(types, {self.f.root: 'Root'})

    def test_filtered_empty_parent_does_not_fabricate_descendant(self):
        inputs = dict(self.f.inputs, title='no-matching-page')
        rows = self.f.rows()[:4]
        groups, _, types = self.f.validate(rows, inputs=inputs)
        self.assertEqual(groups[0], [])
        self.assertEqual(types, {self.f.root: 'Root'})
        self.reject(self.f.rows(), inputs=inputs)

    def test_empty_abort_guard_suppresses_selected_stage(self):
        rows = self.f.rows()[:3] + [self.f.row(1)]
        groups, _, types = self.f.validate(rows)
        self.assertEqual(groups[1], [])
        self.assertEqual(set(groups), {0, 1})
        self.assertEqual(types, {self.f.root: 'Root'})

    def test_index_out_of_range_does_not_synthesize_stage(self):
        rows = [self.f.row(0, self.f.page_a), self.f.row(1, self.f.config)]
        groups, _, types = self.f.validate(rows)
        self.assertEqual(set(groups), {0, 1})
        self.assertEqual(types, {self.f.root: 'Root'})

    def test_empty_middle_parent_retains_root_side_branch(self):
        rows = self.f.rows()[:4] + [self.f.row(2), self.f.row(3, self.f.asset)]
        groups, _, types = self.f.validate(rows)
        self.assertEqual(groups[2], [])
        self.assertEqual(set(groups), {0, 1, 2, 3})
        self.assertEqual(types, {self.f.root: 'Root', self.f.page_b: 'Page'})

    def test_missing_each_complete_read_rejects_whole_result(self):
        for rid in range(5):
            with self.subTest(rule=rid):
                self.reject([r for r in self.f.rows() if r[0] != rid])

    def test_missing_only_rejected_candidate_still_truncates_read(self):
        rows = self.f.rows(); del rows[5]
        self.reject(rows)

    def test_duplicate_or_skipped_ordinals_and_changed_arity_reject(self):
        for column, value in ((6, 1), (6, 3), (7, 4), (7, 0), (6, True), (7, True)):
            with self.subTest(column=column, value=value):
                rows = self.f.rows(); rows[1][column] = value
                self.reject(rows)

    def test_duplicate_empty_or_mixed_empty_read_rejects(self):
        rows = [self.f.row(0), self.f.row(0), self.f.row(1, self.f.config)]
        self.reject(rows)
        rows = self.f.rows(); rows.insert(0, self.f.row(0))
        self.reject(rows)

    def test_dirty_empty_marker_rejects(self):
        for column, value in ((3, str(UUID(int=9))), (6, 0), (9, {'archetype': {}})):
            with self.subTest(column=column):
                rows = [self.f.row(0), self.f.row(1, self.f.config)]
                rows[0][column] = value
                self.reject(rows)

    def test_malformed_target_uuid_and_edge_uuid_reject_even_filtered(self):
        for column in (2, 3):
            rows = self.f.rows(); rows[5][column] = 'not-a-uuid'
            self.reject(rows)

    def test_wrong_target_type_or_module_reject(self):
        for column, value in ((4, 'Asset'), (5, 'foreign.module')):
            rows = self.f.rows(); rows[4][column] = value
            self.reject(rows)

    def test_malformed_primitive_property_and_dynamic_input_reject(self):
        rows = self.f.rows(); rows[-1][9]['archetype']['seq'] = True
        self.reject(rows)
        self.reject(self.f.rows(), inputs=dict(self.f.inputs, title=1))

    def test_conflicting_identity_across_target_and_context_rejects(self):
        rows = self.f.rows(); rows[4][8]['1']['props']['archetype']['chosen_tag'] = 'changed'
        self.reject(rows)

    def test_context_missing_extra_wrong_root_or_stage_dispatch_reject(self):
        for mutation in ('missing', 'extra', 'root', 'dispatch'):
            with self.subTest(mutation=mutation):
                rows = self.f.rows()
                if mutation == 'missing':
                    del rows[-1][8]['1']
                elif mutation == 'extra':
                    rows[-1][8]['3'] = copy.deepcopy(self.f.objects[self.f.line])
                elif mutation == 'root':
                    rows[-1][8]['0']['id'] = str(UUID(int=999))
                else:
                    rows[-1][8]['1']['type'] = 'Section'
                self.reject(rows)

    def test_json_context_and_properties_match_structured(self):
        rows = self.f.rows()
        for row in rows:
            row[8] = json.dumps(row[8])
            row[9] = json.dumps(row[9])
        self.assertEqual(self.f.validate(rows), self.f.validate(self.f.rows()))

    def test_row_shape_unknown_rule_and_cap_boundaries(self):
        self.reject([])
        rows = self.f.rows(); rows[0].append('extra')
        self.reject(rows)
        for rid in (-1, 99, True, '0'):
            rows = self.f.rows(); rows[0][0] = rid
            self.reject(rows)
        self.reject(self.f.rows(), limit=7)
        self.f.validate(self.f.rows(), limit=8)

    def test_sql_filtered_complete_paths_replay_same_five_native_reads(self):
        expected, _, _ = self.f.validate(self.f.rows())
        actual, contexts, _ = self.f.validate(self.f.sql_filtered_rows(), cert=self.f.sql_filtered_certificate())
        self.assertEqual(actual, expected)
        self.assertEqual(contexts[1]['1']['id'], str(self.f.page_b))
        self.assertEqual(len(actual[0]), 3)  # Edge multiplicity survives filtering.

    def test_sql_filtered_cardinality_cannot_use_prefilter_arity(self):
        rows = self.f.sql_filtered_rows(); rows[4][7] = 2
        self.reject(rows, cert=self.f.sql_filtered_certificate())

    def test_sql_filtered_nonmatching_row_is_invalid_not_an_empty_proof(self):
        rows = self.f.rows()[:4] + [self.f.row(2, self.f.rejected_section), self.f.row(3, self.f.asset)]
        # Historical artifacts intentionally retain raw-candidate replay.
        legacy, _, _ = self.f.validate(rows)
        self.assertEqual(legacy[2], [])
        # A new SQL-filtered artifact promises these rows already matched.
        self.reject(rows, cert=self.f.sql_filtered_certificate())

    def test_sql_filtered_raw_candidate_result_is_rejected_wholesale(self):
        self.reject(self.f.rows(), cert=self.f.sql_filtered_certificate())

    def test_sql_filtered_empty_middle_keeps_only_reached_query_groups(self):
        rows = self.f.rows()[:4] + [self.f.row(2), self.f.row(3, self.f.asset)]
        groups, contexts, types = self.f.validate(rows, cert=self.f.sql_filtered_certificate())
        self.assertEqual(groups[2], [])
        self.assertEqual(set(groups), {0, 1, 2, 3})
        self.assertEqual(set(contexts), {0, 1})
        self.assertEqual(types, {self.f.root: 'Root', self.f.page_b: 'Page'})

    def test_sql_filtered_single_unique_parent_does_not_create_index_one(self):
        rows = [self.f.row(0, self.f.page_b), self.f.row(1, self.f.config)]
        groups, contexts, types = self.f.validate(rows, cert=self.f.sql_filtered_certificate())
        self.assertEqual(set(groups), {0, 1})
        self.assertEqual(set(contexts), {0})
        self.assertEqual(types, {self.f.root: 'Root'})

    def test_sql_filtered_duplicate_ord_or_missing_group_reject(self):
        rows = self.f.sql_filtered_rows(); rows[1][6] = 1
        self.reject(rows, cert=self.f.sql_filtered_certificate())
        self.reject([r for r in self.f.sql_filtered_rows() if r[0] != 3], cert=self.f.sql_filtered_certificate())

    def test_sql_filtered_empty_marker_cannot_coexist_with_match(self):
        rows = self.f.sql_filtered_rows(); rows.insert(4, self.f.row(2))
        self.reject(rows, cert=self.f.sql_filtered_certificate())


if __name__ == '__main__':
    unittest.main()
