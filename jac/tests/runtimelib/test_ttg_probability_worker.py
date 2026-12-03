"""Actual background worker finite-pair decoder, with a DB-free fake Store.

Compiler/SQL correctness is covered separately. These tests bind fake static
descriptors but execute the real _background_work and owner drain paths; malformed
or incomplete pair results must produce no path/payload publication.
"""
from concurrent.futures import Future
from threading import Event, RLock
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID
import sys
import unittest

from jaclang.runtime import ttg_access_plan as background


class ProbabilityWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not hasattr(sys, "_is_gil_enabled") or sys._is_gil_enabled():
            raise AssertionError("Run through the accepted GIL-off free-threaded wrapper")

    def setUp(self):
        self.left, self.right = UUID(int=1), UUID(int=2)
        self.a, self.b = UUID(int=11), UUID(int=12)
        self.ea, self.eb = UUID(int=21), UUID(int=22)
        self.calls, self.events = [], []

    def row(self, slot, target=None, edge=None, ordinal=1, arity=1, origin=None):
        origin = origin or (self.left if slot == 0 else self.right)
        if target is None:
            return (slot, str(origin), None, None, None, None, None, None)
        return (slot, str(origin), str(target), str(edge), "Node", "test", ordinal, arity)

    def execute(self, rows):
        calls = self.calls
        job = dict(job_id="pair:0", request_id="request:0", region=("reader",), actor=None,
                   snapshot="00000001-00000001-1", cancel=Event(), connection={},
                   isolation="serializable", excluded=(), origin=str(self.left), root=None,
                   walker={}, node={}, locals={}, local_origins={}, limit=2048,
                   profile_enabled=True,
                   shapes={1: ("left-shape",), 2: ("right-shape",)},
                   profile_pair=dict(ids=[1, 2], templates={"open": {"name": "FUSED_PAIR"}}))
        prepared = []
        for index, origin in enumerate((self.left, self.right), 1):
            demand = dict(id=index, access_kind="graph_query")
            prepared.append(dict(demand=demand, spec=dict(hops=[("Edge", "Node", 1)]),
                                 origin=origin, values={"origin": (str(origin),)},
                                 descriptors={"native": {"name": "NATIVE_"+str(index)}},
                                 compiled=SimpleNamespace(sql="SINGLE_"+str(index), params={})))
        job["program"] = dict(demands=[p["demand"] for p in prepared])

        class Reader:
            def __init__(self, **kwargs):
                calls.append(("open", kwargs))

            def rows_batch(self, statements, isolation=None):
                calls.append(("rows_batch", tuple(sql for sql, _ in statements)))
                result = []
                for sql, _ in statements:
                    if sql == "SELECT pg_backend_pid()":
                        result.append([(123,)])
                    elif sql == "FUSED_PAIR":
                        result.append(rows)
                    elif sql.startswith("SINGLE_"):
                        raise AssertionError("Selected pair was not actually fused")
                    else:
                        result.append([])
                return result

            def load_full(self, ids, _batch_end=False):
                calls.append(("load_full", tuple(ids), _batch_end))
                return {uid: ("full-row", str(uid)) for uid in ids}

            def _finish_read_batch(self, statements):
                calls.append(("finish", tuple(statements)))

            def close(self):
                calls.append(("close",))

        def bind(descriptor, values):
            return SimpleNamespace(sql=descriptor["name"], params=dict(values))

        with patch("jaclang.data.store.PgStore", Reader), \
             patch.object(background, "_background_batch_demands", return_value=prepared), \
             patch("jaclang.runtime.ttg_templates.bind_template", side_effect=bind), \
             patch.object(background, "background_job_event", self.events.append):
            result = background._background_work(job)
        self.assertEqual(self.calls[-2:], [("finish", ()), ("close",)])
        return result

    def drain(self, result):
        class Mem:
            def __init__(self):
                self._lock = RLock()
                self._query_cache, self.__raw_mem__, self.__mem__ = {}, {}, {}
                self.store = SimpleNamespace(in_txn=lambda: True)

            def query_cache_put(self, key, value):
                self._query_cache[key] = value

            def store_raw(self, key, value):
                self.__raw_mem__[key] = value

        mem = Mem()
        state = SimpleNamespace(ctx=SimpleNamespace(mem=mem), fusion={}, submitted=set(),
                                max_length=2048, errors=[])
        run = background.BackgroundSQLRun(state)
        future = Future(); future.set_result(result)
        run.pending[future] = dict(cancel=Event(), epoch=mem._query_cache,
                                   key=("region",), region=("reader",), job_id="pair:0")
        run.drain()
        return run, state, mem

    def assert_rejected(self, rows, message):
        result = self.execute(rows)
        self.assertIn(message, result["error"])
        self.assertNotIn("puts", result)
        self.assertNotIn("loaded", result)
        self.assertFalse(any(call[0] == "load_full" for call in self.calls))
        run, state, mem = self.drain(result)
        self.assertEqual(mem._query_cache, {})
        self.assertEqual(mem.__raw_mem__, {})
        self.assertEqual(state.submitted, set())
        self.assertEqual(run.counts["published_paths"], 0)
        self.assertEqual(run.counts["published_payloads"], 0)
        self.assertEqual(run.counts["worker_errors"], 1)
        # Native pair lookups remain cache misses: no fabricated empty proof.
        for slot, origin in enumerate((self.left, self.right), 1):
            shape = ("left-shape",) if slot == 1 else ("right-shape",)
            key = ("ttg_compiled_pairs_v1", (origin,), shape, None)
            self.assertIsNone(mem._query_cache.get(key))

    def test_complete_pair_decodes_and_owner_publishes_both_full_results(self):
        result = self.execute([self.row(0, self.a, self.ea), self.row(1, self.b, self.eb)])
        self.assertNotIn("error", result)
        self.assertIs(result["profile_merged"], True)
        self.assertEqual(result["path_count"], 2)
        self.assertEqual(set(result["loaded"]), {self.a, self.b})
        self.assertEqual(len(result["profile_paths"]), 2)
        self.assertTrue(all(p[1] == 0 for p in result["profile_paths"]))
        self.assertTrue(any(c[0] == "load_full" and c[2] is True for c in self.calls))
        run, state, mem = self.drain(result)
        self.assertEqual(run.counts["completed"], 1)
        self.assertEqual(len(mem._query_cache), 4)  # native and emitted alias per target
        self.assertEqual(state.submitted, {self.a, self.b})

    def test_correct_empty_marker_preserves_other_branch_and_empty_cache_hit(self):
        result = self.execute([self.row(0), self.row(1, self.b, self.eb)])
        self.assertNotIn("error", result)
        run, state, mem = self.drain(result)
        key = ("ttg_compiled_pairs_v1", (self.left,), ("left-shape",), None)
        self.assertEqual(mem._query_cache[key], ((), ()))
        self.assertEqual(state.submitted, {self.b})
        self.assertEqual(run.counts["published_paths"], 2)

    def test_two_explicit_empty_markers_are_valid_complete_results(self):
        result = self.execute([self.row(0), self.row(1)])
        self.assertNotIn("error", result)
        self.assertEqual(result["loaded"], {})
        self.assertEqual(result["path_count"], 2)

    def test_missing_whole_branch_is_error_not_cached_empty(self):
        self.assert_rejected([self.row(0, self.a, self.ea)], "Missing fused pair branch")

    def test_missing_both_branches_is_error_not_two_empty_results(self):
        self.assert_rejected([], "Missing fused pair branch")

    def test_wrong_origin_is_rejected_before_payload_or_publication(self):
        self.assert_rejected([self.row(0, self.a, self.ea),
                              self.row(1, self.b, self.eb, origin=UUID(int=999))], "provenance")

    def test_duplicate_ordinal_is_rejected(self):
        self.assert_rejected([self.row(0, self.a, self.ea, arity=2),
                              self.row(0, self.b, self.eb, ordinal=1, arity=2),
                              self.row(1)], "provenance/order")

    def test_skipped_ordinal_is_rejected(self):
        self.assert_rejected([self.row(0, self.a, self.ea, ordinal=2), self.row(1)], "provenance/order")

    def test_changed_arity_is_rejected(self):
        self.assert_rejected([self.row(0, self.a, self.ea, arity=2),
                              self.row(0, self.b, self.eb, ordinal=2, arity=3),
                              self.row(1)], "cardinality")

    def test_incomplete_nonempty_branch_is_rejected_not_published_partially(self):
        self.assert_rejected([self.row(0, self.a, self.ea, arity=2), self.row(1)], "Incomplete fused pair")

    def test_duplicate_empty_marker_is_rejected(self):
        self.assert_rejected([self.row(0), self.row(0), self.row(1)], "Invalid fused empty")

    def test_empty_marker_mixed_with_nonempty_is_rejected(self):
        self.assert_rejected([self.row(0), self.row(0, self.a, self.ea), self.row(1)], "provenance/order")

    def test_dirty_empty_marker_is_rejected(self):
        row = list(self.row(0)); row[3] = str(self.ea)
        self.assert_rejected([tuple(row), self.row(1)], "Invalid fused empty")

    def test_overflow_returns_decline_and_publishes_nothing(self):
        rows = [self.row(0, UUID(int=100+i), UUID(int=10000+i), ordinal=i+1, arity=2049)
                for i in range(2049)] + [self.row(1)]
        result = self.execute(rows)
        self.assertIs(result.get("overflow"), True)
        self.assertNotIn("puts", result)
        self.assertFalse(any(call[0] == "load_full" for call in self.calls))
        run, state, mem = self.drain(result)
        self.assertEqual(mem._query_cache, {})
        self.assertEqual(state.submitted, set())
        self.assertEqual(run.counts["native_declines"], 1)
        self.assertEqual(run.counts["published_paths"], 0)


if __name__ == "__main__":
    unittest.main()
