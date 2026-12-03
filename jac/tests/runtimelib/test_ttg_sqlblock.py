"""Pure semantic block identity/provenance tests; no compiler or DB."""
from dataclasses import FrozenInstanceError
import importlib.util
from pathlib import Path
import sys
import unittest
from uuid import UUID

path = Path(__file__).resolve().parents[2] / "jaclang/runtime/ttg_sqlblock.py"
spec = importlib.util.spec_from_file_location("_sqlblock_tests", path)
M = importlib.util.module_from_spec(spec); sys.modules[spec.name] = M; spec.loader.exec_module(M)


class SQLBlockTests(unittest.TestCase):
    def template(self, name="mixed", tree=False):
        members = tuple(M.BlockMember(str(i), "shape"+str(i)) for i in range(3))
        return M.SQLBlockTemplate("source", name, members,
                                  "output_tree" if tree else "finite", "certificate" if tree else None)

    def test_three_required_demands_are_one_immutable_template_and_binding(self):
        template = self.template(); registry = M.BlockBindings(); epoch = {}
        bound = registry.bind(template, UUID(int=1), None, epoch, "request")
        self.assertIs(registry.bind(template, str(UUID(int=1)), None, epoch, "request"), bound)
        self.assertEqual(template.member_ids, ("0", "1", "2"))
        self.assertTrue(all(template.member_need(m) is True for m in template.member_ids))
        self.assertEqual(len(registry.snapshot()['templates']), 1)
        self.assertEqual(len(registry.snapshot()['instances']), 1)
        self.assertIsInstance(bound.instance_id, str)
        with self.assertRaises(FrozenInstanceError):
            template.block_id = "changed"

    def test_runtime_provenance_is_not_reusable_statistics_identity(self):
        template = self.template(); registry = M.BlockBindings()
        a = registry.bind(template, UUID(int=1), UUID(int=20), {}, "a")
        b = registry.bind(template, UUID(int=2), UUID(int=21), {}, "b")
        self.assertNotEqual(a.instance_id, b.instance_id)
        self.assertEqual(a.template.stats_key, b.template.stats_key)

    def test_whole_tree_six_origins_one_instance_with_actual_activation_provenance(self):
        template = self.template(tree=True); registry = M.BlockBindings(); epoch = {}
        first = None
        for number in range(1, 7):
            bound = registry.bind(template, UUID(int=number), None, epoch, "walk")
            first = first or bound
            self.assertIs(bound, first)
            registry.record_activation(bound, UUID(int=number), template.member_ids)
        snapshot = registry.snapshot(); instance = snapshot['instances'][0]
        self.assertEqual(len(snapshot['instances']), 1)
        self.assertEqual({a['origin'] for a in instance['activations']}, {str(UUID(int=i)) for i in range(1, 7)})
        self.assertFalse(instance['coverage_known'])  # entry is not fetched/complete evidence
        registry.record_coverage(first, [UUID(int=i) for i in range(1, 7)])
        self.assertEqual(len(registry.snapshot()['instances'][0]['coverage_origins']), 6)

    def test_native_entries_are_not_binding_or_submission_counts(self):
        registry = M.BlockBindings(); template = self.template()
        bound = registry.bind(template, UUID(int=1), None, {}, "request")
        self.assertEqual(registry.snapshot()['instances'][0]['activations'], [])
        registry.record_activation(bound, UUID(int=1), ["0", "0"])
        self.assertEqual(registry.snapshot()['instances'][0]['activations'][0]['member_ids'], ["0"])

    def test_finite_origin_actor_epoch_and_scope_each_separate_instances(self):
        registry = M.BlockBindings(); template = self.template(); epoch = {}
        values = [(UUID(int=1), None, epoch, "r"), (UUID(int=2), None, epoch, "r"),
                  (UUID(int=1), UUID(int=3), epoch, "r"), (UUID(int=1), None, {}, "r"),
                  (UUID(int=1), None, epoch, "other")]
        self.assertEqual(len({registry.bind(template, *v).instance_id for v in values}), 5)

    def test_capacity_and_activation_truncation_are_explicit_not_eviction(self):
        registry = M.BlockBindings(limit=1, entry_limit=1); template = self.template()
        first = registry.bind(template, UUID(int=1), None, {}, "r")
        self.assertIsNone(registry.bind(template, UUID(int=2), None, {}, "r"))
        self.assertTrue(registry.record_activation(first, UUID(int=1), ["0"]))
        self.assertFalse(registry.record_activation(first, UUID(int=2), ["0"]))
        snapshot = registry.snapshot()
        self.assertTrue(snapshot['truncated'])
        self.assertEqual((snapshot['dropped_bindings'], snapshot['dropped_entries']), (1, 1))
        self.assertEqual(len(snapshot['instances'][0]['activations']), 1)

    def test_coverage_rejects_foreign_binding_and_keeps_bounded_previous_evidence(self):
        template = self.template(tree=True); registry = M.BlockBindings(coverage_limit=1)
        bound = registry.bind(template, UUID(int=1), None, {}, "r")
        registry.record_coverage(bound, [UUID(int=1)])
        self.assertFalse(registry.record_coverage(bound, [UUID(int=2)]))
        self.assertEqual(registry.snapshot()['instances'][0]['coverage_origins'], [str(UUID(int=1))])
        with self.assertRaises(ValueError):
            M.BlockBindings().record_coverage(bound, [])

    def test_unknown_member_necessity_is_not_false(self):
        template = M.SQLBlockTemplate("src", "guarded", (M.BlockMember("guard", "shape", False),))
        self.assertIsNone(template.member_need("guard"))
        with self.assertRaises(ValueError):
            template.member_need("absent")

    def test_transition_uses_actual_entries_and_explicit_eligible_opportunities(self):
        a, b, c = self.template("a"), self.template("b"), self.template("c")
        registry = M.BlockBindings(); epoch = {}
        entries = [registry.bind(t, UUID(int=i), None, epoch, "r") for i, t in enumerate((a, b), 1)]
        history = M.TransitionHistory()
        history.observe_native(entries, [(a, b)], complete=True)
        self.assertEqual(history.estimate(a, b)['entered'], 1)
        self.assertEqual(history.estimate(a, c)['known'], 0)  # no arbitrary negative candidates
        history.observe_native(entries[:1], [(a, b)], complete=False)
        self.assertEqual(history.estimate(a, b)['censored'], 1)
        history.observe_native(entries[:1], [(a, b)], complete=True)
        self.assertEqual(history.estimate(a, b)['absent'], 1)

    def test_transition_recursion_is_one_block_and_censor_never_negative(self):
        template = self.template(tree=True); registry = M.BlockBindings(); epoch = {}
        entries = [registry.bind(template, UUID(int=i), None, epoch, "r") for i in range(1, 7)]
        history = M.TransitionHistory(window=2)
        history.observe_native(entries, [(template, template)], complete=False)
        self.assertEqual(history.estimate(template, template)['censored'], 1)
        self.assertEqual(history.estimate(template, template)['entered'], 0)
        history.observe_native(entries, [(template, template)], complete=True, censored=True)
        self.assertEqual(history.estimate(template, template)['absent'], 0)


if __name__ == '__main__':
    unittest.main()
