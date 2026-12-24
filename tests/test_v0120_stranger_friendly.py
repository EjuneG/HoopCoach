#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_v0120_stranger_friendly.py — v0.12.0 陌生人友好体验、快捷自动报错与作战室改版回归测试
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (SRC_DIR, TESTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import bootstrap
from helpers import (
    DummyRoot as _DummyRoot,
    DummyVar as _DummyVar,
    isolated_dashboard_env,
    isolated_dashboard_server,
)
import issue_reporter
import live_coach as lc
import platform_compat as pc
import win_launcher


class TestAutoErrorReporting(unittest.TestCase):
    def test_issue_markdown_includes_reporter_note_and_crash_category(self) -> None:
        md = issue_reporter.build_issue_markdown(
            "crash",
            "测试自动报错",
            "堆栈摘要",
            diag_info={"version": "v0.12.0", "os": "Windows 11"},
            reporter_note="QQ: 12345 / 昵称测试",
        )
        self.assertIn("程序异常自动上报", md)
        self.assertIn("联系方式 / 昵称", md)
        self.assertIn("昵称测试", md)

    def _make_stub_app(self) -> win_launcher.LQSNCoachDesktopApp:
        app = object.__new__(win_launcher.LQSNCoachDesktopApp)
        app._closing = False
        app._logged_runtime_errors = set()
        app._mute_runtime_error_prompts = False
        app._last_error_prompt_ts = 0.0
        app._error_prompt_cooldown_sec = 60.0
        app._active_runtime_error = None
        app._error_banner_frame = None
        app.var_error_banner = _DummyVar("")
        app.var_live_preview = _DummyVar("")
        app.root = _DummyRoot()
        return app

    def test_runtime_error_dedup_cooldown_foreground_and_mute(self) -> None:
        app = self._make_stub_app()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(pc, "BASE_DIR", tmp):
            # 1. 游戏在前台：亮红条但不主动弹窗
            with mock.patch.object(app, "_is_game_in_foreground", return_value=True):
                app._record_runtime_error("场景渲染", ValueError("boom1"))
                self.assertEqual(len(app.root.after_calls), 0)
                self.assertIn("场景渲染", app.var_error_banner.get())

            # 2. 相同异常去重，不重复弹窗也不重复写入
            with mock.patch.object(app, "_is_game_in_foreground", return_value=False):
                app._record_runtime_error("场景渲染", ValueError("boom1"))
                self.assertEqual(len(app.root.after_calls), 0)

                # 3. 新异常且游戏不在前台：触发轻弹
                app._record_runtime_error("日志轮询", KeyError("k2"))
                self.assertEqual(len(app.root.after_calls), 1)

                # 4. 冷却时间内（<60s）再出新异常：仅更新横幅，不重复弹窗
                app._record_runtime_error("笔记解析", RuntimeError("r3"))
                self.assertEqual(len(app.root.after_calls), 1)

                # 5. 勾选「本次不再提示」后即使过冷却也不弹且不亮横幅
                app._last_error_prompt_ts = 0.0
                app._on_mute_runtime_error_prompts(True)
                app.var_error_banner.set("")
                app._record_runtime_error("技能解析", TypeError("t4"))
                self.assertEqual(len(app.root.after_calls), 1)
                self.assertEqual(app.var_error_banner.get(), "")


class TestLauncherOnboardingAndPersistence(unittest.TestCase):
    def test_hud_config_persists_strategy_and_follow_focus(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            orig_cfg_dir = lc.CONFIG_DIR
            orig_cfg_file = lc.HUD_CONFIG_FILE
            lc.CONFIG_DIR = tmp
            lc.HUD_CONFIG_FILE = os.path.join(tmp, "hud_config.json")
            try:
                cfg = lc.get_default_hud_config()
                self.assertEqual(cfg["strategy_name"], "training_flow")
                self.assertTrue(cfg["follow_game_focus"])

                cfg["strategy_name"] = "store_flow"
                cfg["follow_game_focus"] = False
                lc.save_hud_config(cfg)

                reloaded = lc.load_hud_config()
                self.assertEqual(reloaded["strategy_name"], "store_flow")
                self.assertFalse(reloaded["follow_game_focus"])
            finally:
                lc.CONFIG_DIR = orig_cfg_dir
                lc.HUD_CONFIG_FILE = orig_cfg_file

    def test_wrong_dir_shows_guidance_not_silent(self) -> None:
        app = object.__new__(win_launcher.LQSNCoachDesktopApp)
        app.root = None
        app.var_scan_status = _DummyVar("")
        app.docs_dir = ""
        app.log_dir = ""

        warn_calls = []
        with mock.patch.object(
            pc,
            "choose_game_dir_with_status",
            return_value=(None, "/tmp/wrong_folder", "未在所选目录中找到游戏日志文件夹"),
        ), mock.patch.object(win_launcher, "messagebox") as mb:
            mb.showwarning.side_effect = lambda title, msg, **kw: warn_calls.append((title, msg))
            app._on_choose_game_dir()

        self.assertEqual(len(warn_calls), 1)
        self.assertIn("打开文件所在的位置", warn_calls[0][1])
        self.assertIn("无效", app.var_scan_status.get())

    def test_first_bind_auto_triggers_background_scan(self) -> None:
        app = object.__new__(win_launcher.LQSNCoachDesktopApp)
        app._closing = False
        app._scanning_runs = False
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = os.path.join(tmp, "Logs")
            os.makedirs(log_dir, exist_ok=True)
            with open(os.path.join(log_dir, "11_28___10_00_00___log.txt"), "w", encoding="utf-8") as f:
                f.write("[EDU_MODEL] dummy\n")
            app.log_dir = log_dir
            app.docs_dir = tmp
            scan_called = []
            with mock.patch.object(pc, "BASE_DIR", tmp), mock.patch.object(
                app, "_on_scan_runs", side_effect=lambda auto_triggered=False: scan_called.append(auto_triggered)
            ):
                app._maybe_auto_scan_on_first_bind(force=False)
            self.assertEqual(scan_called, [True])


class TestDashboardV0120Revamp(unittest.TestCase):
    def test_dashboard_cold_start_and_scan_endpoint(self) -> None:
        import urllib.request

        with isolated_dashboard_server(prefix="hc_v0120_cold_") as srv:
            url = srv.url
            with urllib.request.urlopen(f"{url}/api/overview", timeout=5) as r:
                ov = json.loads(r.read().decode("utf-8"))
            self.assertIn("sync_status", ov)
            self.assertIn("char_records", ov)
            self.assertEqual(ov["sync_status"]["runs_count"], 0)
            self.assertEqual(ov["char_records"], [])

            with urllib.request.urlopen(f"{url}/api/plans", timeout=5) as r:
                pl = json.loads(r.read().decode("utf-8"))
            # 即使是空 docs 目录，也应至少回退加载 quickstart_guide.md（或公开仓导出后的 docs/quickstart_guide.md）
            plan_ids = [p["id"] for p in pl.get("plans", [])]
            self.assertIn("quickstart_guide", plan_ids)

            req = urllib.request.Request(f"{url}/api/scan", data=b"", method="POST")
            with urllib.request.urlopen(req, timeout=5) as r:
                scan_res = json.loads(r.read().decode("utf-8"))
            self.assertIn("sync_status", scan_res)
            self.assertIn("message", scan_res)

    def test_dashboard_plans_data_dir_and_legacy_fallback(self) -> None:
        import dashboard_server

        with isolated_dashboard_env(prefix="hc_v0120_plans_") as env:
            with open(os.path.join(env.plans_dir, "my_training_plan.md"), "w", encoding="utf-8") as f:
                f.write("# 新目录个人计划\n正文内容\n")
            with open(os.path.join(env.plans_dir, "s_rank_goal.md"), "w", encoding="utf-8") as f:
                f.write("# 无后缀也识别为计划\n正文\n")
            # 同名旧路径应被新目录覆盖不重复；不同名旧路径仍兼容收录
            with open(os.path.join(env.docs_dir, "my_training_plan.md"), "w", encoding="utf-8") as f:
                f.write("# 旧目录同名计划\n不应覆盖新目录\n")
            with open(os.path.join(env.docs_dir, "legacy_plan.md"), "w", encoding="utf-8") as f:
                f.write("# 旧目录兼容计划\n兼容内容\n")

            engine = dashboard_server.DashboardEngine()
            res = engine.get_plans()
            by_id = {p["id"]: p for p in res.get("plans", [])}

            self.assertIn("my_training_plan", by_id)
            self.assertEqual(by_id["my_training_plan"]["rel_path"], "data/plans/my_training_plan.md")
            self.assertEqual(by_id["my_training_plan"]["title"], "新目录个人计划")
            self.assertEqual(by_id["my_training_plan"]["kind"], "plan")

            self.assertIn("s_rank_goal", by_id)
            self.assertEqual(by_id["s_rank_goal"]["rel_path"], "data/plans/s_rank_goal.md")
            self.assertEqual(by_id["s_rank_goal"]["kind"], "plan")

            self.assertIn("legacy_plan", by_id)
            self.assertEqual(by_id["legacy_plan"]["rel_path"], "docs/legacy_plan.md")
            self.assertEqual(by_id["legacy_plan"]["kind"], "plan")

            # 确保同名文件未重复出现
            ids = [p["id"] for p in res.get("plans", [])]
            self.assertEqual(ids.count("my_training_plan"), 1)


if __name__ == "__main__":
    unittest.main()
