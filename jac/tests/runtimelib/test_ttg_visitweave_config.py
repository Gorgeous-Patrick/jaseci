"""Check the compact selector against the December 28 execution profiles."""

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jaclang.project.config import JacConfig
from jaclang.runtime.ttg_dependency_prefetch import configured_dependency_prefetch
from jaclang.runtime.ttg_access_plan import BackgroundSQLRun


def config(mode):
    return JacConfig.from_toml_str(f'[run]\nvisitweave = "{mode}"\n')


class VisitWeaveConfigTests(unittest.TestCase):
    def test_effective_profiles(self):
        for mode, policy, enabled, predict, estimator in [
            ("off", "none", False, False, "learned"),
            ("base", "ttg_dependency", True, False, "learned"),
            ("adaptive", "ttg_dependency", True, True, "learned"),
            ("assume_one", "ttg_dependency", True, True, "constant_one"),
        ]:
            with self.subTest(mode=mode):
                cfg = config(mode)
                run = cfg.run
                self.assertEqual(cfg.get_section("run"), {"visitweave": mode})
                self.assertEqual(run.visitweave, mode)
                self.assertEqual(run.prefetching, policy)
                self.assertEqual(run.prefetch_limit, 16384)
                self.assertEqual(run.prefetch_workers, 1)
                self.assertEqual(run.async_prefetch, "thread")
                self.assertEqual(run.ttg_prefetch_model, "always")
                self.assertIs(run.ttg_fused_sql, enabled)
                self.assertIs(run.ttg_background_sql, enabled)
                self.assertIs(run.ttg_block_wait, enabled)
                self.assertIs(run.ttg_sqlregion_prediction, predict)
                self.assertEqual(run.ttg_sqlregion_estimator, estimator)

    def test_profile_and_file_merges(self):
        cfg = JacConfig.from_toml_str(
            '[run]\nvisitweave="off"\ncache=false\n'
            '[environments.a.run]\nvisitweave="assume_one"\n'
            '[environments.b]\ninherits="a"\n[environments.b.run]\nvisitweave="base"'
        )
        cfg.apply_profile("b")
        self.assertFalse(cfg.run.cache)
        self.assertTrue(cfg.run.ttg_fused_sql)
        self.assertFalse(cfg.run.ttg_sqlregion_prediction)
        self.assertEqual(cfg.run.ttg_sqlregion_estimator, "learned")
        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp) / "jac.local.toml"
            local.write_text('[run]\nvisitweave="adaptive"')
            cfg.merge_from_toml_file(local)
            self.assertTrue(cfg.run.ttg_sqlregion_prediction)
            local.write_text("[run]\nprefetch_workers=2")
            with self.assertRaisesRegex(ValueError, "prefetch_workers"):
                cfg.merge_from_toml_file(local)
            self.assertEqual(cfg.run.prefetch_workers, 1)

    def test_invalid_or_mixed_controls(self):
        for arg in ['"typo"', '""', 'true', '["off"]']:
            with self.assertRaisesRegex(ValueError, "visitweave"):
                JacConfig.from_toml_str(f"[run]\nvisitweave={arg}")
        for key in ("ttg_block_wait", "ttg_prefetch_model", "prefetch_limit",
                    "async_prefetch", "prefetching", "topology_index", "cross_root_resolve"):
            with self.assertRaisesRegex(ValueError, key):
                JacConfig.from_toml_str(f'[run]\nvisitweave="base"\n{key}=false')
        for key, value in (("JAC_QUERY_CACHE_BY_ORIGIN", "1"), ("JAC_QUERY_CACHE", "0"),
                           ("JAC_DB_POOL", "0"), ("JAC_BIND_LOGIN_ROOT", "0")):
            with patch.dict(os.environ, {key: value}), self.assertRaisesRegex(ValueError, key):
                config("off")

    def test_legacy_configuration_does_not_select_an_experiment(self):
        cfg = JacConfig.from_toml_str('[run]\nprefetch_limit=64\nasync_prefetch="process"')
        self.assertEqual(cfg.run.visitweave, "")
        self.assertEqual(cfg.run.prefetch_limit, 64)
        self.assertEqual(cfg.run.async_prefetch, "process")

    def test_worker_receives_resolved_settings(self):
        from threading import RLock

        for mode in ("off", "base", "adaptive", "assume_one"):
            mem = SimpleNamespace(_raw_lock=RLock(), __raw_mem__={}, _prefetch_threads=[])
            ctx = SimpleNamespace(mem=mem)
            with patch.object(BackgroundSQLRun, "close"), configured_dependency_prefetch(
                ctx, config(mode)
            ) as state:
                if mode == "off":
                    self.assertIsNone(state)
                    continue
                self.assertEqual((state.max_length, state.workers), (16384, 1))
                self.assertTrue(state.fused_sql)
                self.assertTrue(state.background_run.block_wait)
                self.assertEqual(state.background_run.region_prediction, mode != "base")
                self.assertEqual(
                    state.background_run.region_estimator,
                    "constant_one" if mode == "assume_one" else "learned",
                )
