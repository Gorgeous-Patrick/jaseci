"""Base/Adaptive ablation must change region expansion, not deterministic SQL."""
import copy
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import UUID

from jaclang.runtime.ttg_access_plan import background_program, _background_batch_demands


class ModeProjectionTests(unittest.TestCase):
    def test_base_never_falls_back_to_unprofiled_conditional_recursion(self):
        demand = dict(id=0, conditional_recurrence=True, recurrence=True,
                      linear={'sql': 'recursive'}, linear_profiled={}, region_templates={},
                      path={'origin': 'here'}, guards=[], templates={'native': 'unchanged'})
        original = dict(sql_region={'region_id': 'r'}, demands=[demand])
        saved = copy.deepcopy(original)
        base = background_program(original)
        self.assertNotIn('sql_region', base)
        for key in ('linear', 'linear_profiled', 'region_templates', 'recurrence'):
            self.assertNotIn(key, base['demands'][0])
        self.assertEqual(base['demands'][0]['templates'], demand['templates'])
        self.assertEqual(original, saved)
        self.assertIs(background_program(original, True), original)

    def test_deterministic_program_identity_and_old_conditional_artifact(self):
        deterministic = dict(demands=[dict(recurrence=True, linear={'sql': 'same'})])
        self.assertIs(background_program(deterministic), deterministic)
        self.assertIs(background_program(deterministic, True), deterministic)
        legacy = dict(demands=[dict(conditional_recurrence=True, recurrence=True, linear={})])
        self.assertNotIn('linear', background_program(legacy)['demands'][0])
        self.assertIsNone(background_program(None))

    def test_toml_defaults_and_explicit_opt_in(self):
        from jaclang.project.config import JacConfig
        self.assertFalse(JacConfig.from_toml_str('[run]\nttg_background_sql=true\n').run.ttg_sqlregion_prediction)
        for enabled in (False, True):
            cfg = JacConfig.from_toml_str('[run]\nttg_sqlregion_prediction=' + str(enabled).lower() + '\n')
            self.assertIs(cfg.run.ttg_sqlregion_prediction, enabled)


class CompiledModeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from jaclang.compiler.driver.program import JacProgram
        from jaclang.compiler.frontend import unitree as u
        from jaclang.runtime.ttg_dependencies import compile_checkpoint_plan
        compiler = JacProgram()
        module = compiler.compile(str(Path(__file__).parent / 'fixtures/ttg_sqlregion_list.jac'), no_cgen=True)
        if compiler.errors_had:
            raise AssertionError([str(e) for e in compiler.errors_had])
        arch = next(a for a in module.get_all_sub_nodes(u.Archetype) if a.name.value == 'ConditionalList')
        cls.plan = compile_checkpoint_plan(arch)['access_plan']

    def test_base_installs_no_native_learning_observer(self):
        from jaclang.runtime.ttg_access_plan import BackgroundSQLRun
        from jaclang.runtime.ttg_sqlregion import default_visit_model
        graph = SimpleNamespace(
            events=[SimpleNamespace(ability='step', kind='entry')],
            access_plan=self.plan, entries={}, interability_regions={'regions': {}},
            walker_name='ConditionalList')
        for enabled in (False, True):
            state = SimpleNamespace(ctx=SimpleNamespace(mem=SimpleNamespace()), fusion={},
                                    sqlregion_prediction=enabled, model=None)
            run = BackgroundSQLRun(state)
            scope = SimpleNamespace(disengaged=False, path=[SimpleNamespace(archetype=object())], wlk=object())
            # Stop before DB work, after actual native entry/trace selection.
            with patch('jaclang.runtime.ttg_continuation.continuation_type', return_value=None), \
                 patch.object(default_visit_model, 'observe', side_effect=AssertionError('Unexpected training')):
                run.enqueue(graph, scope, 0)
                self.assertEqual(bool(run.region_traces), enabled)
                self.assertEqual(hasattr(scope, 'ttg_visit_observer'), enabled)
                for trace in run.region_traces.values():
                    self.assertEqual(trace.finish(False)['trained'], 0)
            self.assertEqual(state.fusion['ttg_mode'], 'adaptive' if enabled else 'base')
            self.assertIs(state.fusion['region_prediction_enabled'], enabled)

    def test_actual_bound_sql_switch_and_shared_native_keys(self):
        original = self.plan['background_sql']['programs']['step:-1']
        before = copy.deepcopy(original)
        sql = {}
        for enabled in (False, True):
            program = background_program(original, enabled)
            job = dict(program=program, origin=str(UUID(int=1)), root=None, actor=None,
                       walker={}, node={}, locals={}, local_origins={}, source_type='RegionLink',
                       source_module='app', limit=64)
            if enabled:
                job.update(sql_region=program['sql_region'], transition_mean=.9, min_expected_visits=.2)
            items = _background_batch_demands(job, SimpleNamespace(id=UUID(int=1)), None)
            self.assertEqual(len(items), 1)
            sql[enabled] = items[0]['compiled'].sql
            self.assertEqual(items[0]['descriptors'], original['demands'][0]['templates']['open'])
        self.assertNotIn('WITH RECURSIVE', sql[False].upper())
        self.assertIn('WITH RECURSIVE', sql[True].upper())
        # Binding lazily caches CompiledSQL inside descriptors. It must not
        # alter any serialized plan field or remove Adaptive artifacts.
        def serialized(value):
            if isinstance(value, dict):
                return {k: serialized(v) for k, v in value.items() if k != '_compiled'}
            if isinstance(value, list):
                return [serialized(v) for v in value]
            return value
        self.assertEqual(serialized(original), before)
        self.assertEqual(len(self.plan['sql_blocks']), 1)
        self.assertEqual(len(self.plan['sql_regions']), 1)  # Capability is mode independent.


if __name__ == '__main__':
    unittest.main()
