#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for scripts/run_tests.py runner modes, balancing, env guards, and ruff pre-gate."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(ROOT_DIR, "scripts")
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (SCRIPTS_DIR, TESTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import helpers
import run_tests as rt


class TestRunTestsRunner(unittest.TestCase):
    def test_default_jobs_scaling(self) -> None:
        with mock.patch.object(os, "cpu_count", return_value=20):
            self.assertEqual(rt._default_jobs("fast", 52), 10)
            self.assertEqual(rt._default_jobs("all", 60), 6)
            self.assertEqual(rt._default_jobs("ocr", 4), 4)
        with mock.patch.object(os, "cpu_count", return_value=4):
            self.assertEqual(rt._default_jobs("fast", 52), 3)
            self.assertEqual(rt._default_jobs("all", 60), 2)
        with mock.patch.object(os, "cpu_count", return_value=12):
            self.assertEqual(rt._default_jobs("fast", 52), 6)
            self.assertEqual(rt._default_jobs("all", 60), 6)

    def test_child_env_limits_threads_and_respects_existing_values(self) -> None:
        base = {"OMP_NUM_THREADS": "3", "PATH": "/bin"}
        env_fast = rt._build_child_env(skip_real_ocr=True, base_env=base)
        self.assertEqual(env_fast["OMP_NUM_THREADS"], "3")
        self.assertEqual(env_fast["OPENBLAS_NUM_THREADS"], "1")
        self.assertEqual(env_fast["MKL_NUM_THREADS"], "1")
        self.assertEqual(env_fast["NUMEXPR_NUM_THREADS"], "1")
        self.assertEqual(env_fast["LQSN_SKIP_REAL_OCR"], "1")

        env_ocr = rt._build_child_env(skip_real_ocr=False, base_env=base)
        self.assertEqual(env_ocr["LQSN_SKIP_REAL_OCR"], "0")

    def test_partition_balances_heavy_files_and_uses_temp_cache(self) -> None:
        files = [
            "tests/test_blizzard_ev.py",
            "tests/test_win_launcher_readiness.py",
            "tests/test_roster_detail_parser.py",
            "tests/test_dashboard_api.py",
            "tests/test_dashboard_compat.py",
            "tests/test_gacha_visual_parser.py",
            "tests/test_a.py",
            "tests/test_b.py",
        ]
        shards = rt._partition_files(files, 4, weights=dict(rt.ESTIMATED_WEIGHT_SEC))
        self.assertEqual(len(shards), 4)
        flat = sorted(x for sh in shards for x in sh)
        self.assertEqual(flat, sorted(files))
        # 最重单文件不应与第二重单文件同片
        for sh in shards:
            if "tests/test_blizzard_ev.py" in sh:
                self.assertNotIn("tests/test_win_launcher_readiness.py", sh)
                self.assertNotIn("tests/test_roster_detail_parser.py", sh)

        with tempfile.TemporaryDirectory() as td:
            cache_path = os.path.join(td, "weights.json")
            with mock.patch.object(rt, "_WEIGHT_CACHE_PATH", cache_path):
                rt._update_cached_weights(
                    [(["tests/test_blizzard_ev.py"], 18.0)],
                    dict(rt.ESTIMATED_WEIGHT_SEC),
                )
                self.assertTrue(os.path.isfile(cache_path))
                with open(cache_path, "r", encoding="utf-8") as cf:
                    loaded = json.loads(cf.read())
                expected_blz = 0.5 * rt.ESTIMATED_WEIGHT_SEC["test_blizzard_ev.py"] + 0.5 * 18.0
                self.assertAlmostEqual(loaded["fast"]["test_blizzard_ev.py"], expected_blz, places=2)
                self.assertEqual(loaded["ocr"], {})
                w = rt._load_cached_weights(skip_real_ocr=True)
                self.assertAlmostEqual(w["test_blizzard_ev.py"], expected_blz, places=2)

                # OCR 模式不得被 fast 桶覆盖，且 _REAL_OCR_EXTRA_WEIGHT_SEC 仍生效
                w_ocr = rt._load_cached_weights(skip_real_ocr=False)
                self.assertAlmostEqual(
                    w_ocr["test_roster_detail_parser.py"],
                    rt.ESTIMATED_WEIGHT_SEC["test_roster_detail_parser.py"]
                    + rt._REAL_OCR_EXTRA_WEIGHT_SEC["test_roster_detail_parser.py"],
                    places=2,
                )

                # 回写 ocr 桶不应污染 fast 桶
                rt._update_cached_weights(
                    [(["tests/test_roster_detail_parser.py"], 14.0)],
                    w_ocr,
                    skip_real_ocr=False,
                )
                w_fast_after = rt._load_cached_weights(skip_real_ocr=True)
                w_ocr_after = rt._load_cached_weights(skip_real_ocr=False)
                self.assertAlmostEqual(
                    w_fast_after["test_roster_detail_parser.py"],
                    rt.ESTIMATED_WEIGHT_SEC["test_roster_detail_parser.py"],
                    places=2,
                )
                self.assertAlmostEqual(w_ocr_after["test_roster_detail_parser.py"], 13.5, places=2)

            # 旧版扁平缓存回退：仅加载至 fast，不覆盖 ocr 加权
            flat_cache = os.path.join(td, "flat_weights.json")
            with open(flat_cache, "w", encoding="utf-8") as cf:
                json.dump({"test_roster_detail_parser.py": 4.0}, cf)
            with mock.patch.object(rt, "_WEIGHT_CACHE_PATH", flat_cache):
                self.assertAlmostEqual(rt._load_cached_weights(skip_real_ocr=True)["test_roster_detail_parser.py"], 4.0, places=2)
                self.assertAlmostEqual(
                    rt._load_cached_weights(skip_real_ocr=False)["test_roster_detail_parser.py"],
                    rt.ESTIMATED_WEIGHT_SEC["test_roster_detail_parser.py"]
                    + rt._REAL_OCR_EXTRA_WEIGHT_SEC["test_roster_detail_parser.py"],
                    places=2,
                )

            # 写入异常时清理临时文件
            err_cache = os.path.join(td, "err_weights.json")
            tmp_expected = f"{err_cache}.{os.getpid()}.tmp"
            with (
                mock.patch.object(rt, "_WEIGHT_CACHE_PATH", err_cache),
                mock.patch.object(rt.os, "replace", side_effect=OSError("disk full")),
            ):
                rt._update_cached_weights([(["tests/test_a.py"], 1.0)], {"test_a.py": 1.0}, skip_real_ocr=True)
                self.assertFalse(os.path.exists(tmp_expected))

    def test_resolve_ocr_test_files(self) -> None:
        ocr_files = rt.resolve_ocr_test_files()
        self.assertEqual(
            ocr_files,
            [
                "tests/test_roster_detail_parser.py",
                "tests/test_gacha_visual_parser.py",
                "tests/test_note_auto_capture.py",
                "tests/test_roster_visual_scanner.py",
            ],
        )

    def test_changed_file_mapping(self) -> None:
        avail = [
            "tests/test_ev_zero_drift.py",
            "tests/test_blizzard_ev.py",
            "tests/test_nogami_and_gacha_chain.py",
            "tests/test_non_training_archetypes.py",
            "tests/test_win_launcher_readiness.py",
            "tests/test_win_hud_interactions.py",
            "tests/test_v0120_stranger_friendly.py",
            "tests/test_engineering_guards.py",
            "tests/test_profile_store.py",
            "tests/test_profile_cloud_sync.py",
            "tests/test_profile_hud_and_scanners.py",
            "tests/test_dashboard_api.py",
            "tests/test_dashboard_compat.py",
            "tests/test_run_tests_runner.py",
            "tests/test_public_packaging.py",
        ]
        ev_sel, ev_fb = rt.map_changed_files_to_tests(["src/ev/weekend_dp.py"], avail)
        self.assertFalse(ev_fb)
        self.assertEqual(
            ev_sel,
            [
                "tests/test_blizzard_ev.py",
                "tests/test_ev_zero_drift.py",
                "tests/test_nogami_and_gacha_chain.py",
                "tests/test_non_training_archetypes.py",
            ],
        )

        wl_sel, wl_fb = rt.map_changed_files_to_tests(["src/win_launcher.py"], avail)
        self.assertFalse(wl_fb)
        self.assertEqual(
            wl_sel,
            [
                "tests/test_engineering_guards.py",
                "tests/test_v0120_stranger_friendly.py",
                "tests/test_win_hud_interactions.py",
                "tests/test_win_launcher_readiness.py",
            ],
        )

        pf_sel, pf_fb = rt.map_changed_files_to_tests(["src/profile_store.py"], avail)
        self.assertFalse(pf_fb)
        self.assertEqual(
            pf_sel,
            [
                "tests/test_profile_cloud_sync.py",
                "tests/test_profile_hud_and_scanners.py",
                "tests/test_profile_store.py",
            ],
        )

        doc_sel, doc_fb = rt.map_changed_files_to_tests(["docs/foo.md", "ai/notes.md"], avail)
        self.assertFalse(doc_fb)
        self.assertEqual(doc_sel, [])

        core_sel, core_fb = rt.map_changed_files_to_tests(["pyproject.toml"], avail)
        self.assertTrue(core_fb)
        self.assertGreater(len(core_sel), 0)

        self_sel, self_fb = rt.map_changed_files_to_tests(["tests/test_dashboard_api.py"], avail)
        self.assertFalse(self_fb)
        self.assertEqual(self_sel, ["tests/test_dashboard_api.py"])

    def test_expand_heavy_test_targets_splits_blizzard_ev_classes(self) -> None:
        files = ["tests/test_blizzard_ev.py", "tests/test_win_launcher_readiness.py", "tests/test_daily_tracker.py"]
        self.assertEqual(rt._expand_heavy_test_targets(files, jobs=2), files)
        expanded = rt._expand_heavy_test_targets(files, jobs=8)
        self.assertIn("tests/test_daily_tracker.py", expanded)
        self.assertNotIn("tests/test_blizzard_ev.py", expanded)
        self.assertNotIn("tests/test_win_launcher_readiness.py", expanded)
        self.assertNotIn("test_blizzard_ev.TestSnowfieldTrainingShopEvThreeKnives", expanded)
        blz = [t for t in expanded if t.startswith("test_blizzard_ev.")]
        self.assertGreaterEqual(len(blz), 10)
        self.assertIn(
            "test_blizzard_ev.TestSnowfieldTrainingShopEvThreeKnives.test_ch6_training_keep_gold_cross_week_monotone_concave_and_diner_deduct",
            blz,
        )
        wl = [t for t in expanded if t.startswith("test_win_launcher_readiness.TestWinLauncherReadiness.")]
        self.assertGreaterEqual(len(wl), 15)
        self.assertEqual(len(expanded), len(set(expanded)))

    def test_ruff_pre_gate_skips_when_absent_and_fails_on_error(self) -> None:
        with mock.patch.object(rt.shutil, "which", return_value=None):
            self.assertEqual(rt._run_ruff_pre_gate(), 0)

        fake_proc = mock.Mock(returncode=1, stdout="src/x.py:1:1: F821 undefined", stderr="")
        with (
            mock.patch.object(rt.shutil, "which", return_value="/usr/bin/ruff"),
            mock.patch.object(rt.subprocess, "run", return_value=fake_proc) as m_run,
        ):
            rc = rt._run_ruff_pre_gate()
            self.assertEqual(rc, 1)
            self.assertEqual(m_run.call_args[0][0][0], "/usr/bin/ruff")

    def test_run_shard_subprocess_wraps_xvfb_when_bypassing_main(self) -> None:
        fake_proc = mock.Mock(returncode=0, stdout="", stderr="Ran 2 tests in 0.1s\nOK\n")
        host_env = {
            "PATH": "/usr/bin",
            "DISPLAY": ":1",
            "WAYLAND_DISPLAY": "wayland-1",
            "GDK_BACKEND": "wayland,x11",
            "QT_QPA_PLATFORM": "wayland;xcb",
        }
        with (
            mock.patch.object(rt.sys, "platform", "linux"),
            mock.patch.dict(os.environ, host_env, clear=True),
            mock.patch.object(rt.shutil, "which", return_value="/usr/bin/xvfb-run"),
            mock.patch.object(rt.subprocess, "run", return_value=fake_proc) as m_run,
        ):
            rc, ran, skipped, _out = rt._run_shard_subprocess(["tests/test_daily_tracker.py"], False, skip_real_ocr=True)
            self.assertEqual((rc, ran, skipped), (0, 2, 0))
            cmd = m_run.call_args.args[0]
            env = m_run.call_args.kwargs["env"]
            self.assertEqual(cmd[0], "/usr/bin/xvfb-run")
            self.assertIn("unittest", cmd)
            self.assertNotIn("WAYLAND_DISPLAY", env)
            self.assertEqual(env["GDK_BACKEND"], "x11")
            self.assertEqual(env["QT_QPA_PLATFORM"], "xcb")
            self.assertEqual(env["HOOPCOACH_XVFB_ACTIVE"], "1")

        # 已在 Xvfb 隔离下（正常走 main）或显式放行宿主屏幕时，不得重复套 xvfb-run
        for flag in ("HOOPCOACH_XVFB_ACTIVE", "OFFSCREEN_UI_ACTIVE", "HOOPCOACH_ALLOW_HOST_DISPLAY"):
            with (
                mock.patch.object(rt.sys, "platform", "linux"),
                mock.patch.dict(os.environ, {**host_env, flag: "1"}, clear=True),
                mock.patch.object(rt.shutil, "which", return_value="/usr/bin/xvfb-run"),
                mock.patch.object(rt.subprocess, "run", return_value=fake_proc) as m_run,
            ):
                rt._run_shard_subprocess(["tests/test_daily_tracker.py"], False, skip_real_ocr=True)
                cmd = m_run.call_args.args[0]
                self.assertEqual(cmd[0], sys.executable)

    def test_apply_background_priority_linux_and_opt_out(self) -> None:
        # 非 Linux 平台或显式关闭/仅 --list 时不触发
        with mock.patch.object(rt.sys, "platform", "win32"):
            self.assertFalse(rt._apply_background_priority(argv=["--fast"], env={}))

        with mock.patch.object(rt.sys, "platform", "linux"):
            self.assertFalse(rt._apply_background_priority(argv=["--list"], env={}))
            self.assertFalse(rt._apply_background_priority(argv=["--fast"], env={"LQSN_TEST_LOW_PRIORITY": "0"}))
            self.assertFalse(
                rt._apply_background_priority(argv=["--fast"], env={"HOOPCOACH_LOW_PRIORITY_ACTIVE": "1"})
            )

            env: dict[str, str] = {}
            fake_ok = mock.Mock(returncode=0)
            with (
                mock.patch.object(rt.os, "PRIO_PROCESS", 0, create=True),
                mock.patch.object(rt.os, "SCHED_BATCH", 3, create=True),
                mock.patch.object(rt.os, "sched_param", side_effect=lambda p: ("param", p), create=True),
                mock.patch.object(rt.os, "getpriority", return_value=0, create=True),
                mock.patch.object(rt.os, "setpriority", create=True) as m_setprio,
                mock.patch.object(rt.os, "sched_setscheduler", create=True) as m_sched,
                mock.patch.object(rt.shutil, "which", return_value="/usr/bin/ionice"),
                mock.patch.object(rt.subprocess, "run", return_value=fake_ok) as m_run,
            ):
                self.assertTrue(rt._apply_background_priority(argv=["--fast"], env=env))
                m_setprio.assert_called_once_with(0, 0, rt._LOW_PRIORITY_NICE)
                m_sched.assert_called_once_with(0, 3, ("param", 0))
                self.assertEqual(m_run.call_args.args[0][:3], ["/usr/bin/ionice", "-c", "3"])
                self.assertEqual(env.get("HOOPCOACH_LOW_PRIORITY_ACTIVE"), "1")

            # ionice -c 3 失败时自动回退到 best-effort 最低级 (-c 2 -n 7)
            env_fb: dict[str, str] = {}
            with (
                mock.patch.object(rt.os, "PRIO_PROCESS", 0, create=True),
                mock.patch.object(rt.os, "SCHED_BATCH", 3, create=True),
                mock.patch.object(rt.os, "sched_param", side_effect=lambda p: ("param", p), create=True),
                mock.patch.object(rt.os, "getpriority", side_effect=OSError("denied"), create=True),
                mock.patch.object(rt.os, "sched_setscheduler", side_effect=OSError("denied"), create=True),
                mock.patch.object(rt.shutil, "which", return_value="/usr/bin/ionice"),
                mock.patch.object(
                    rt.subprocess,
                    "run",
                    side_effect=[mock.Mock(returncode=1), mock.Mock(returncode=0)],
                ) as m_run_fb,
            ):
                self.assertTrue(rt._apply_background_priority(argv=["--fast"], env=env_fb))
                self.assertEqual(m_run_fb.call_count, 2)
                self.assertEqual(m_run_fb.call_args_list[1].args[0][:5], ["/usr/bin/ionice", "-c", "2", "-n", "7"])
                self.assertEqual(env_fb.get("HOOPCOACH_LOW_PRIORITY_ACTIVE"), "1")

    def test_helpers_ensure_offscreen_tk_display_guards(self) -> None:
        with (
            mock.patch.object(helpers.sys, "platform", "linux"),
            mock.patch.dict(os.environ, {"HOOPCOACH_XVFB_ACTIVE": "1"}, clear=True),
            mock.patch.object(helpers.subprocess, "Popen") as m_popen,
        ):
            self.assertTrue(helpers.ensure_offscreen_tk_display())
            m_popen.assert_not_called()

        with (
            mock.patch.object(helpers.sys, "platform", "linux"),
            mock.patch.dict(os.environ, {"DISPLAY": ":1"}, clear=True),
            mock.patch.object(helpers, "_OFFSCREEN_XVFB_PROC", None),
            mock.patch.object(helpers, "_OFFSCREEN_XVFB_DISPLAY", None),
            mock.patch.object(helpers.shutil, "which", return_value=None),
        ):
            self.assertFalse(helpers.ensure_offscreen_tk_display())


if __name__ == "__main__":
    unittest.main()
