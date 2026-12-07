"""Native labels for recursive helpers; SQL and cache state supply no labels."""
import unittest

from jaclang.runtime.ttg_call_prediction import NativeCallTrace
from jaclang.runtime.ttg_sqlregion import VisitCountModel


class NativeCallTraceTests(unittest.TestCase):
    def trace(self, target='activation', limit=4096):
        model = VisitCountModel(min_samples=1)
        return model, NativeCallTrace('source:helper:' + target, target, model, limit)

    def test_visited_return_is_zero_but_repeated_output_is_not_counted(self):
        model, trace = self.trace()
        trace.enter(1); trace.reached_read(1)
        trace.enter(2, 1); trace.reached_read(2)
        trace.enter(3, 2)  # A real recursive invocation returns at seen guard.
        result = trace.finish(True)
        self.assertEqual(result['recursive_calls'], 2)
        self.assertEqual(result['read_activations'], 2)
        self.assertEqual(model.estimate(trace.key).mean, 2 / 3)

    def test_continuation_counts_fanout_not_boolean(self):
        model, trace = self.trace('continuation')
        trace.enter(1); trace.reached_read(1)
        for token in (2, 3, 4):
            trace.enter(token, 1); trace.reached_read(token)
        trace.finish(True)
        self.assertEqual(model.estimate(trace.key).mean, 3 / 4)
        self.assertEqual(model.estimate(trace.key).samples, 4)

    def test_sequential_frame_reuse_retains_both_observations(self):
        model, trace = self.trace()
        trace.enter(1); trace.reached_read(1)
        trace.enter(2, 1); trace.reached_read(2)
        trace.enter(2, 1)  # Reused frame is a new call that is skipped.
        trace.finish(True)
        self.assertEqual(model.estimate(trace.key).samples, 3)
        self.assertEqual(model.estimate(trace.key).mean, 2 / 3)

    def test_outer_failure_and_observer_ambiguity_censor_all(self):
        for failure in ('outer', 'missing_parent', 'duplicate_read', 'overflow'):
            model, trace = self.trace(limit=1 if failure == 'overflow' else 4096)
            trace.enter(1); trace.reached_read(1)
            if failure == 'missing_parent': trace.enter(2, 99)
            if failure == 'duplicate_read': trace.reached_read(1)
            if failure == 'overflow': trace.enter(2, 1)
            result = trace.finish(failure != 'outer')
            self.assertTrue(result['censored'])
            self.assertEqual(model.estimate(trace.key).samples, 0)

    def test_close_is_idempotent_and_late_callbacks_do_not_train(self):
        model, trace = self.trace()
        trace.enter(1)
        first = trace.finish(True)
        trace.enter(2); trace.reached_read(2)
        self.assertIs(first, trace.finish(True))
        self.assertEqual(model.estimate(trace.key).samples, 1)


if __name__ == '__main__':
    unittest.main()
