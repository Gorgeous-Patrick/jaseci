"""Native visit count learning and SQL-controlled block boundaries."""
import copy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import UUID
from jaclang.runtime.ttg_sqlregion import VisitCountModel, VisitTrace, decode_region_rows, validate_parameters


class VisitCountTests(unittest.TestCase):
    def test_expected_count_is_not_probability(self):
        m = VisitCountModel(min_samples=1)
        for x in (0, 10, 10, 10): m.observe('A-B', x)
        self.assertEqual(m.estimate('A-B').mean, 7.5)
        self.assertIsNone(m.estimate('B-C').mean)

    def test_rolling_sum_and_key_eviction(self):
        m = VisitCountModel(window=2, max_keys=1, min_samples=1)
        for x in (10, 0, 2): m.observe('x', x)
        self.assertEqual(m.estimate('x').mean, 1)
        m.observe('y', 3)
        self.assertEqual(m.estimate('x').samples, 0)

    def test_native_branch_false_and_empty_are_real_zero(self):
        m = VisitCountModel(min_samples=1); t = VisitTrace(m)
        t.entry('x'); t.inserted(3); t.confirm()
        t.entry('x')  # native branch never entered
        t.entry('x'); t.inserted(0); t.confirm()  # true condition, empty successor
        self.assertEqual(t.finish(True)['trained'], 3)
        self.assertEqual(m.estimate('x').mean, 1)

    def test_failure_pending_unknown_and_capacity_are_censored(self):
        for mode in ('exception', 'pending', 'overflow', 'unarmed'):
            m = VisitCountModel(min_samples=1); t = VisitTrace(m, limit=1)
            t.entry('x')
            if mode == 'pending': t.inserted(1)
            if mode == 'overflow': t.entry('x')
            if mode == 'unarmed': t.confirm()
            self.assertEqual(t.finish(mode != 'exception')['trained'], 0)
            self.assertEqual(m.estimate('x').samples, 0)

    def test_invalid_counts_and_parameters_rejected(self):
        m = VisitCountModel()
        for x in (-1, True, None, 1.5, 4097):
            with self.assertRaises(ValueError): m.observe('x', x)
        for x in (-1, float('nan'), float('inf'), 4097):
            with self.assertRaises(ValueError): validate_parameters(x, .2)
        self.assertEqual(validate_parameters(7.5, .2), (7.5, .2))

    def test_actual_native_queue_counts_filtered_targets_and_empty(self):
        from jaclang.runtime import osp_kernel as kernel
        model=VisitCountModel(min_samples=1);trace=VisitTrace(model)
        scope=kernel.WalkScope(wlk=None,path=[],next=[],ignores=[2],reports=[],ttg_visit_observer=trace)
        kernel._walk_stack.append(scope)
        try:
            trace.entry('x')
            self.assertTrue(kernel.osp_visit([1,2,3]))
            trace.confirm()
            self.assertEqual(scope.next,[1,3])
            trace.entry('x')
            self.assertFalse(kernel.osp_visit([2]))
            trace.confirm()
            trace.finish(True)
            self.assertEqual(model.estimate('x').mean,1)
        finally:
            self.assertIs(kernel._walk_stack.pop(),scope)


class RegionRowsTests(unittest.TestCase):
    def row(self, depth, source, target=None, edge=100, ordinal=1, arity=1):
        return (0, depth, str(UUID(int=source)), *(
            (None,)*6 if target is None else (str(UUID(int=target)),str(UUID(int=edge)),'RegionLink','app',ordinal,arity)))

    def decode(self, rows): return decode_region_rows(rows, UUID(int=1), 'RegionLink', 'app', 32)

    def test_pruned_descendant_is_not_empty(self):
        out = self.decode([self.row(0, 1, 2)])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0][0], UUID(int=1))
        self.assertNotIn(UUID(int=2), [r[0] for r in out])

    def test_actual_empty_and_full_boundary_fanout(self):
        self.assertEqual(self.decode([self.row(0,1)])[0][1], ())
        rows=[self.row(0,1,2,arity=2), self.row(0,1,3,edge=101,ordinal=2,arity=2)]
        self.assertEqual(len(self.decode(rows)[0][1]), 2)
        with self.assertRaises(ValueError): self.decode(rows+[self.row(1,2)])

    def test_incomplete_wrong_origin_gap_or_duplicate_reject(self):
        for rows in ([], [self.row(0,2)], [self.row(0,1,2,arity=2)],
                     [self.row(0,1),self.row(0,1)],
                     [self.row(0,1,2),self.row(2,2)],
                     [self.row(0,1,2),self.row(1,3)]):
            with self.assertRaises(ValueError): self.decode(rows)


class RegionCompilerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from jaclang.compiler.driver.program import JacProgram
        from jaclang.compiler.frontend import unitree as u
        from jaclang.runtime.ttg_dependencies import compile_checkpoint_plan
        p=Path(__file__).parent/'fixtures/ttg_sqlregion_list.jac'
        compiler=JacProgram(); module=compiler.compile(str(p), no_cgen=True)
        if compiler.errors_had: raise AssertionError([str(e) for e in compiler.errors_had])
        arch=next(a for a in module.get_all_sub_nodes(u.Archetype) if a.name.value=='ConditionalList')
        cls.plan=compile_checkpoint_plan(arch)

    def test_one_region_one_reusable_block_conditional_self_transition(self):
        p=self.plan['access_plan']
        self.assertEqual(len(p['sql_regions']), 1)
        self.assertEqual(len(p['sql_blocks']), 1)
        region=next(iter(p['sql_regions'].values()))
        self.assertEqual(region['transitions'][0]['source'], region['transitions'][0]['target'])
        self.assertTrue(next(iter(p['sql_blocks'].values()))['conditional_entry'])

    def test_sql_accumulates_expectation_not_python_survival_vector(self):
        from jaclang.runtime.ttg_templates import bind_template
        d=self.plan['access_plan']['background_sql']['programs']['step:-1']['demands'][0]
        compiled=bind_template(d['region_templates']['open'], dict(origin=UUID(int=1),
            source_type='RegionLink',source_module='app',max_depth=32,row_limit=2049,
            transition_mean=.99,min_expected_visits=.2))
        self.assertIn('WITH RECURSIVE', compiled.sql)
        self.assertIn(' * ', compiled.sql)
        self.assertIn(' >= ', compiled.sql)
        self.assertNotIn('profile_survival', compiled.sql)

    def test_existing_deterministic_tree_keeps_one_block_no_region(self):
        from jaclang.compiler.driver.program import JacProgram
        from jaclang.compiler.frontend import unitree as u
        from jaclang.runtime.ttg_dependencies import compile_checkpoint_plan
        source=(Path(__file__).parent/'fixtures/ttg_sqlregion_list.jac').read_text().replace(
            'if here.continue_walk {\n            visit [->:RegionNext:->[?:RegionLink]];\n        }',
            'visit [->:RegionNext:->[?:RegionLink]];')
        with TemporaryDirectory() as tmp:
            p=Path(tmp)/'app.jac';p.write_text(source)
            c=JacProgram();module=c.compile(str(p),no_cgen=True)
            self.assertFalse(c.errors_had)
            arch=next(a for a in module.get_all_sub_nodes(u.Archetype) if a.name.value=='ConditionalList')
            plan=compile_checkpoint_plan(arch)['access_plan']
            self.assertEqual(len(plan['sql_blocks']),1)
            self.assertFalse(plan['sql_regions'])


if __name__ == '__main__': unittest.main()
