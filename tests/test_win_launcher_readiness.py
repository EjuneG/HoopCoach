#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_win_launcher_readiness.py — Windows 首版发版前 P0/P1 成熟度与空池冷启动回归测试

覆盖范围：
1. AST 静态调用审计：校验 win_launcher.py 对 lc / analyzer / dashboard_server / pc / updater / issue_reporter / bootstrap 的全部属性调用均真实存在；
2. 零个人数据池（无 note_pool.json / equip_pool.json / runs/）端到端模拟渲染五大高频场景：
   - initactor 选人配装（笔记通用最优 + 毕业 5 器材优雅降级）
   - skill_choice 选技能三选一
   - story_choice 剧情分支
   - weekend 周末与商店
   - train 平日 6 选 1 与商店小贴士
   断言 0 异常、runtime_error.log 不产生、HUD 渲染回调与预览文案全部非空；
3. _record_runtime_error 去重写入 runtime_error.log 与状态栏提示；
4. bootstrap.detect_archive_temp_run 压缩包直跑防呆与正常路径放行；
5. packaging/assets/hoopcoach.ico 多尺寸完整性；
6. dashboard_server.DashboardEngine 在零战绩与空池下全部核心接口 0 异常且返回完整通用规划数据。
"""

from __future__ import annotations

import ast
import json
import os
import sys
import tempfile
import types
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (SRC_DIR, TESTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import analyzer
import bootstrap
import daily_tracker
import dashboard_server
import equipment_advisor as ea
import glob
from helpers import DummyHUD as _DummyHUD, DummyVar as _DummyVar, FakeTk, ensure_offscreen_tk_display
import issue_reporter
import launcher
import live_coach as lc
import note_advisor as na
import platform_compat as pc
import storage_io
import updater
import win_launcher


def _make_sample_train_cmds() -> list[dict]:
    cmds = []
    for i in range(1, 7):
        gains = {100 + i: 42}
        cmds.append({
            "idx": i,
            "gains": gains,
            "total_stat_gain": 42,
            "mate_extra_gains": 8 if i == 1 else 0,
            "sup_cards": [],
            "sup_count": 0,
            "gold_count": 0,
            "rainbow_count": 0,
            "mate_ids": [1001] if i == 1 else [],
            "mate_count": 1 if i == 1 else 0,
            "is_manager": False,
            "fail_rate": 0,
            "ps": -20,
            "pt": 15,
        })
    return cmds


class TestWinLauncherReadiness(unittest.TestCase):
    @staticmethod
    def _iter_launcher_source_files() -> list[tuple[str, str]]:
        files = [("win_launcher.py", os.path.join(SRC_DIR, "win_launcher.py"))]
        pkg_dir = os.path.join(SRC_DIR, "launcher")
        if os.path.isdir(pkg_dir):
            for fp in sorted(glob.glob(os.path.join(pkg_dir, "*.py"))):
                rel = os.path.relpath(fp, SRC_DIR).replace("\\", "/")
                files.append((rel, fp))
        return files

    def test_win_launcher_ast_module_calls_exist(self) -> None:
        module_map = {
            "lc": lc,
            "analyzer": analyzer,
            "dashboard_server": dashboard_server,
            "daily_tracker": daily_tracker,
            "pc": pc,
            "storage_io": storage_io,
            "updater": updater,
            "issue_reporter": issue_reporter,
            "bootstrap": bootstrap,
        }

        missing: list[str] = []
        checked = 0
        for rel, src_path in self._iter_launcher_source_files():
            with open(src_path, "r", encoding="utf-8") as f:
                tree = ast.parse(f.read(), filename=src_path)

            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                    alias = node.value.id
                    if alias in module_map:
                        checked += 1
                        if not hasattr(module_map[alias], node.attr):
                            missing.append(f"{rel}:{node.lineno} {alias}.{node.attr}")

        self.assertGreater(checked, 20, "AST 审计应覆盖至少 20 处跨模块属性访问")
        self.assertEqual(missing, [], f"launcher 模块群存在指向不存在属性的调用: {missing}")

        # 校验启动契约与子包公开/兼容门面符号一致
        self.assertTrue(callable(getattr(win_launcher, "LQSNCoachDesktopApp", None)))
        self.assertTrue(callable(getattr(win_launcher, "main", None)))
        for pub_name, legacy_name in (
            ("PreviewDummyHUD", "_PreviewDummyHUD"),
            ("PillButton", "_PillButton"),
            ("ToggleSwitch", "_ToggleSwitch"),
            ("CustomDropdown", "_CustomDropdown"),
            ("ROUNDED_PIL_CACHE", "_ROUNDED_PIL_CACHE"),
        ):
            self.assertTrue(hasattr(launcher, pub_name), f"launcher 子包缺少公开导出 {pub_name}")
            self.assertIs(getattr(win_launcher, legacy_name), getattr(launcher, pub_name))
        for dlg_fn in (
            "open_crowd_dict_optin_dialog",
            "open_crowd_audit_dialog",
            "open_quickstart_legend_dialog",
        ):
            self.assertTrue(callable(getattr(launcher, dlg_fn, None)), f"launcher 子包缺少弹窗函数 {dlg_fn}")
            self.assertIs(getattr(win_launcher, dlg_fn), getattr(launcher, dlg_fn))

    def test_render_all_five_scenes_empty_user_pool(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hoopcoach_empty_pool_") as tmp_dir:
            orig_pc_base = pc.BASE_DIR
            orig_ea_pool = ea.EQUIP_POOL_FILE
            pc.BASE_DIR = tmp_dir
            ea.EQUIP_POOL_FILE = os.path.join(tmp_dir, "data", "equip_pool.json")
            ea.load_equip_data(force_reload=True)
            try:
                app = object.__new__(win_launcher.LQSNCoachDesktopApp)
                app.strategy_name = "training_flow"
                app.strategy = lc.load_strategy("training_flow")
                app.hud_cfg = {"recommendations": {}, "focus": {"stat": None, "bonus": 1.15}}
                app.hud = _DummyHUD()
                app.var_live_preview = _DummyVar("")
                app._last_rendered_sig = ""
                app._note_static_db = None
                app._note_pool_cache = {}
                app._note_pool_mtime = -2.0
                app._event_db = None
                app._logged_runtime_errors = set()

                mirror = types.SimpleNamespace(state=lc.make_initial_state(), last_train_cmds=[])
                app.mirror = mirror

                # 1. initactor 选人配装（空笔记池 + 空器材池优雅降级）
                st1 = lc.make_initial_state()
                st1["active_ui_views"] = {"initactor"}
                st1["pre_edu_char_id"] = 1002
                mirror.state = st1
                app._render_current_state(force=True)

                note_calls = [c for c in app.hud.calls if c[0] == "render_note_selection"]
                self.assertEqual(len(note_calls), 1)
                adv_note = note_calls[0][1][0]
                self.assertTrue(adv_note.get("is_empty_pool"))
                self.assertGreaterEqual(len(adv_note.get("generic_combos") or []), 2)
                markup = na.format_character_note_advice_hud_markup(adv_note, "")
                self.assertIn("通用推荐", markup)
                self.assertIn("暂未同步个人笔记池", markup)
                self.assertEqual(len(adv_note.get("equip_icon_items") or []), 5)
                self.assertIn("通用毕业 5 卡推荐", adv_note.get("hud_tip_markup", ""))
                self.assertNotIn("空冲分均衡", adv_note.get("hud_tip_markup", ""))
                self.assertIn("选人配装", app.var_live_preview.get())

                # 2. skill_choice 选技能三选一
                app.hud.calls.clear()
                st2 = lc.make_initial_state()
                st2["main_char_id"] = 1002
                st2["exp_round"] = 5
                st2["round"] = 4
                st2["edu_state_id"] = 22
                st2["active_ui_views"] = {"education_skill_choice_view_v2"}
                st2["cur_skill_choices"] = [
                    {"id": 200101, "lv": 1},
                    {"id": 200201, "lv": 1},
                    {"id": 200301, "lv": 1},
                ]
                mirror.state = st2
                app._render_current_state(force=True)

                skill_calls = [c for c in app.hud.calls if c[0] == "render_skill_choice"]
                self.assertEqual(len(skill_calls), 1)
                evals = skill_calls[0][1][1]
                self.assertEqual(len(evals), 3)
                self.assertIn("技能三选一", app.var_live_preview.get())

                # 3. story_choice 剧情分支
                app.hud.calls.clear()
                st3 = lc.make_initial_state()
                st3["main_char_id"] = 1002
                st3["exp_round"] = 4
                st3["round"] = 3
                st3["ps"] = 85
                st3["gold"] = 120
                st3["in_story_choice"] = True
                st3["cur_story"] = ("40", "合宿事件")
                mirror.state = st3
                app._render_current_state(force=True)

                story_calls = [c for c in app.hud.calls if c[0] == "render_story_choice"]
                self.assertEqual(len(story_calls), 1)
                adv_story = story_calls[0][1][1]
                self.assertTrue(adv_story.get("recommendation"))
                self.assertIn("事件", app.var_live_preview.get())

                # 4. weekend 周末与商店
                app.hud.calls.clear()
                st4 = lc.make_initial_state()
                st4["main_char_id"] = 1002
                st4["exp_round"] = 6
                st4["round"] = 5
                st4["round_type"] = 2
                st4["weekend_day"] = 1
                st4["ps"] = 65
                st4["gold"] = 180
                st4["active_ui_views"] = {"weekend_map"}
                st4["gashapon_list"] = [{"idx": 1, "cfg_id": 82, "price": 20, "mates": 1}]
                mirror.state = st4
                app._render_current_state(force=True)

                wk_calls = [c for c in app.hud.calls if c[0] == "render_weekend_advice"]
                self.assertEqual(len(wk_calls), 1)
                self.assertIn("EV", app.var_live_preview.get())

                # 5. train 平日 6 选 1 + 平日商店提示
                app.hud.calls.clear()
                st5 = lc.make_initial_state()
                st5["main_char_id"] = 1002
                st5["exp_round"] = 3
                st5["round"] = 3
                st5["round_type"] = 1
                st5["ps"] = 100
                st5["gold"] = 160
                st5["active_ui_views"] = {"ycjm01"}
                st5["store_items"] = [{"id": 1101, "price": 0, "num": 1}]
                mirror.state = st5
                mirror.last_train_cmds = _make_sample_train_cmds()
                app._render_current_state(force=True)

                turn_calls = [c for c in app.hud.calls if c[0] == "render_turn"]
                self.assertEqual(len(turn_calls), 1)
                scored = turn_calls[0][1][1]
                self.assertGreaterEqual(len(scored), 6)
                self.assertIn("第03/28训", app.var_live_preview.get())

                # 全程 0 运行时异常，不生成 runtime_error.log
                self.assertEqual(app._logged_runtime_errors, set())
                self.assertFalse(os.path.exists(os.path.join(tmp_dir, "runtime_error.log")))
            finally:
                pc.BASE_DIR = orig_pc_base
                ea.EQUIP_POOL_FILE = orig_ea_pool
                ea.load_equip_data(force_reload=True)

    def test_runtime_error_logged_and_deduplicated(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hoopcoach_errlog_") as tmp_dir:
            orig_pc_base = pc.BASE_DIR
            pc.BASE_DIR = tmp_dir
            try:
                app = object.__new__(win_launcher.LQSNCoachDesktopApp)
                app.var_live_preview = _DummyVar("")
                app._logged_runtime_errors = set()

                for _ in range(3):
                    try:
                        raise ValueError("boom-once")
                    except ValueError as e:
                        app._record_runtime_error("测试分支", e)

                log_path = os.path.join(tmp_dir, "runtime_error.log")
                self.assertTrue(os.path.isfile(log_path))
                with open(log_path, "r", encoding="utf-8") as f:
                    content = f.read()
                self.assertEqual(content.count("[测试分支] ValueError: boom-once"), 1)
                self.assertIn("runtime_error.log", app.var_live_preview.get())
            finally:
                pc.BASE_DIR = orig_pc_base

    def test_detect_archive_temp_run(self) -> None:
        bad_paths = [
            r"C:\Users\Alice\AppData\Local\Temp\Rar$EXa12345.678\HoopCoach",
            r"C:\Users\Alice\AppData\Local\Temp\7zO9A8B1234\HoopCoach",
            r"C:\Users\Alice\AppData\Local\Temp\Temp1_HoopCoach-Windows-v1.0.0.zip\HoopCoach",
            r"C:\Users\Alice\AppData\Local\Temp\BNZ.65ab1234\HoopCoach",
        ]
        for p in bad_paths:
            hit, _ = bootstrap.detect_archive_temp_run(p, temp_root=r"C:\Users\Alice\AppData\Local\Temp")
            self.assertTrue(hit, f"应命中压缩包临时目录防呆: {p}")

        good_paths = [
            r"D:\Games\HoopCoach",
            r"C:\Users\Alice\Desktop\HoopCoach",
            "/home/user/Games/HoopCoach",
        ]
        for p in good_paths:
            hit, _ = bootstrap.detect_archive_temp_run(p, temp_root=r"C:\Users\Alice\AppData\Local\Temp")
            self.assertFalse(hit, f"普通解压路径不应误报: {p}")

    def test_hoopcoach_ico_has_multi_sizes(self) -> None:
        ico_path = os.path.join(ROOT_DIR, "packaging", "assets", "hoopcoach.ico")
        self.assertTrue(os.path.isfile(ico_path), "缺少程序图标 packaging/assets/hoopcoach.ico")
        self.assertGreater(os.path.getsize(ico_path), 1024)
        try:
            from PIL import Image
            with Image.open(ico_path) as im:
                sizes = set(im.info.get("sizes") or ())
            for expected in ((16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)):
                self.assertIn(expected, sizes)
        except ImportError:
            pass

    def test_dashboard_engine_empty_pool_zero_runs(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hoopcoach_dash_empty_") as tmp_dir:
            orig_attrs = {
                "DETAILED_RUNS_FILE": dashboard_server.DETAILED_RUNS_FILE,
                "NOTE_POOL_FILE": dashboard_server.NOTE_POOL_FILE,
                "EQUIP_POOL_FILE": dashboard_server.EQUIP_POOL_FILE,
                "DAILY_QUEUE_FILE": dashboard_server.DAILY_QUEUE_FILE,
                "ARCHIVE_DIR": dashboard_server.ARCHIVE_DIR,
                "ACCOUNT_STATE_MD": dashboard_server.ACCOUNT_STATE_MD,
            }
            orig_ea_pool = ea.EQUIP_POOL_FILE
            dashboard_server.DETAILED_RUNS_FILE = os.path.join(tmp_dir, "detailed_runs.json")
            dashboard_server.NOTE_POOL_FILE = os.path.join(tmp_dir, "note_pool.json")
            dashboard_server.EQUIP_POOL_FILE = os.path.join(tmp_dir, "equip_pool.json")
            dashboard_server.DAILY_QUEUE_FILE = os.path.join(tmp_dir, "daily_queue.json")
            dashboard_server.ARCHIVE_DIR = os.path.join(tmp_dir, "archive")
            dashboard_server.ACCOUNT_STATE_MD = os.path.join(tmp_dir, "account_state.md")
            ea.EQUIP_POOL_FILE = os.path.join(tmp_dir, "equip_pool.json")
            ea.load_equip_data(force_reload=True)
            try:
                eng = dashboard_server.DashboardEngine()
                ov = eng.get_overview()
                self.assertEqual(ov["kpi"]["total_runs"], 0)
                self.assertEqual(len(ov["positions"]), 5)
                self.assertEqual(ov["runs"], [])

                box = eng.get_box()
                self.assertGreater(len(box["characters"]), 30)
                self.assertEqual(box["own_notes"], [])
                self.assertEqual(box["owned_equips"], [])

                plan = eng.get_planner(1002)
                self.assertTrue(plan["notes"]["is_empty_pool"])
                self.assertGreaterEqual(len(plan["notes"]["generic_combos"]), 3)
                self.assertEqual(len(plan["equipments"]["bis_loadout"]), 5)
                self.assertGreaterEqual(len(plan["equipments"]["pvp_22_loadout"]), 5)
            finally:
                for k, v in orig_attrs.items():
                    setattr(dashboard_server, k, v)
                ea.EQUIP_POOL_FILE = orig_ea_pool
                ea.load_equip_data(force_reload=True)

    @staticmethod
    def _is_valid_hex(val: object) -> bool:
        s = str(val or "")
        return len(s) == 7 and s[0] == "#" and all(c in "0123456789ABCDEFabcdef" for c in s[1:])

    @staticmethod
    def _rel_luminance(hex_color: str) -> float:
        h = hex_color.lstrip("#")
        chans = []
        for i in (0, 2, 4):
            c = int(h[i : i + 2], 16) / 255.0
            chans.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
        return 0.2126 * chans[0] + 0.7152 * chans[1] + 0.0722 * chans[2]

    @classmethod
    def _contrast_ratio(cls, h1: str, h2: str) -> float:
        l1, l2 = sorted((cls._rel_luminance(h1), cls._rel_luminance(h2)), reverse=True)
        return (l1 + 0.05) / (l2 + 0.05)

    def test_bright_anime_theme_tokens_and_copy_redline(self) -> None:
        theme = win_launcher.THEME
        for key in ("bg", "surface", "ink", "blue", "primary", "gold", "hud_on_bg", "berry"):
            self.assertIn(key, theme)
            self.assertTrue(self._is_valid_hex(theme[key]), f"THEME[{key}] 色值非法: {theme[key]}")
        self.assertGreater(self._rel_luminance(theme["bg"]), 0.80, "亮色主题背景应保持高亮度")
        self.assertGreater(self._rel_luminance(theme["surface"]), self._rel_luminance(theme["bg"]))
        self.assertLess(self._rel_luminance(theme["ink"]), 0.08, "亮色主题文字墨色应足够深")
        self.assertGreater(self._contrast_ratio(theme["surface"], theme["ink"]), 7.0)
        self.assertGreater(self._contrast_ratio(theme["bg"], theme["blue"]), 3.0)
        self.assertNotEqual(theme["primary"].upper(), theme["blue"].upper())
        self.assertNotEqual(theme["hud_on_bg"].upper(), theme["berry"].upper())

        self.assertEqual(win_launcher.APP_TITLE, "HoopCoach · 实时军师")
        forbidden_tokens = ("纯只读", "零侵入", "Win32 分层", "免命令行", "🏀", "👑", "📒", "🎯", "📖", "🌴", "⏳", "⚠️")
        for rel, src_path in self._iter_launcher_source_files():
            with open(src_path, "r", encoding="utf-8") as f:
                src = f.read()
            for forbidden in forbidden_tokens:
                self.assertNotIn(forbidden, src, f"{rel} 不应再包含旧术语或易出豆腐块 Emoji: {forbidden}")

    def test_mascot_sticker_discovery_render_and_fallback(self) -> None:
        items = win_launcher.discover_mascot_stickers(ROOT_DIR)
        self.assertGreaterEqual(len(items), 10)
        self.assertEqual(items[0]["char_id"], 1001)
        self.assertEqual(items[0]["name"], "澪奈")

        # 缺失图片路径必须静默降级返回 None，不抛异常
        self.assertIsNone(win_launcher.render_mascot_sticker_image("/nonexistent/q_head.png"))

        # 有 Pillow 时应成功渲染圆角硬边贴纸（含 2px 漫画阴影）
        try:
            import PIL  # noqa: F401
            has_pil = True
        except ImportError:
            has_pil = False

        rendered = win_launcher.render_mascot_sticker_image(items[0]["path"], size=44)
        if has_pil:
            self.assertIsNotNone(rendered)
            self.assertEqual(rendered.size, (46, 46))
        else:
            self.assertIsNone(rendered)

        # 空目录静默降级 + 轮换持久化验证
        with tempfile.TemporaryDirectory(prefix="hoopcoach_mascot_") as tmp_dir:
            self.assertEqual(win_launcher.discover_mascot_stickers(tmp_dir), [])

            orig_base = pc.BASE_DIR
            pc.BASE_DIR = tmp_dir
            try:
                app = object.__new__(win_launcher.LQSNCoachDesktopApp)
                app._mascot_items = items[:3]
                app._mascot_index = 0
                app._mascot_btn = None
                app._mascot_quip_bubble = None
                app._mascot_quip_after_id = None
                app.root = None
                app.var_mascot_name = _DummyVar("")
                app.var_mascot_quip = _DummyVar("")

                app._on_rotate_mascot()
                self.assertEqual(app._mascot_index, 1)
                self.assertIn(items[1]["name"], app.var_mascot_name.get())
                self.assertIn(items[1]["quip"], app.var_mascot_quip.get())
                prefs = win_launcher.load_launcher_ui_prefs(tmp_dir)
                self.assertEqual(prefs.get("mascot_char_id"), items[1]["char_id"])
            finally:
                pc.BASE_DIR = orig_base

    def test_pil_to_tk_photo_fallback_without_imagetk(self) -> None:
        """缺少 PIL.ImageTk 时（如旧版 rt1 壳热更）应回退 Tk 原生 base64 PNG PhotoImage。"""
        try:
            from PIL import Image
        except ImportError:
            return

        fake_tk = FakeTk()

        import PIL

        img = Image.new("RGBA", (8, 8), (255, 81, 38, 255))
        orig_tk = win_launcher.tk
        orig_imagetk = sys.modules.get("PIL.ImageTk")
        has_pil_attr = hasattr(PIL, "ImageTk")
        orig_pil_attr = getattr(PIL, "ImageTk", None)
        win_launcher.tk = fake_tk
        sys.modules["PIL.ImageTk"] = None  # type: ignore[assignment]
        if has_pil_attr:
            delattr(PIL, "ImageTk")
        try:
            photo = win_launcher._pil_to_tk_photo(img)
            self.assertIsNotNone(photo)
            captured_data = fake_tk.captured.get("data")
            self.assertTrue(isinstance(captured_data, str) and len(captured_data) > 20)
        finally:
            win_launcher.tk = orig_tk
            if has_pil_attr:
                setattr(PIL, "ImageTk", orig_pil_attr)
            if orig_imagetk is None:
                sys.modules.pop("PIL.ImageTk", None)
            else:
                sys.modules["PIL.ImageTk"] = orig_imagetk

    def test_preview_mode_and_motion_primitives(self) -> None:
        """校验桌面控制台动效原语（色阶插值/缓动）与 --preview 隔离零写盘。"""
        self.assertEqual(win_launcher._lerp_hex("#000000", "#FFFFFF", 0.0), "#000000")
        self.assertEqual(win_launcher._lerp_hex("#000000", "#FFFFFF", 1.0), "#FFFFFF")
        self.assertEqual(win_launcher._lerp_hex("#000000", "#FFFFFF", 0.5), "#808080")
        self.assertAlmostEqual(win_launcher._ease_out_cubic(0.0), 0.0, places=4)
        self.assertAlmostEqual(win_launcher._ease_out_cubic(1.0), 1.0, places=4)
        self.assertGreater(win_launcher._ease_out_back(0.65), 1.0)

        dummy_hud = win_launcher._PreviewDummyHUD(diegetic_mode=True)
        self.assertTrue(dummy_hud.set_diegetic_mode(True))
        self.assertFalse(dummy_hud.set_diegetic_mode(False))
        dummy_hud.set_user_enabled(False)
        self.assertFalse(dummy_hud.user_enabled)

        with tempfile.TemporaryDirectory(prefix="hoopcoach_preview_iso_") as tmp_dir:
            orig_base = pc.BASE_DIR
            pc.BASE_DIR = tmp_dir
            try:
                app = object.__new__(win_launcher.LQSNCoachDesktopApp)
                app._preview_mode = True
                app.hud_cfg = {"skill_mode": "combat"}
                saved = app._save_hud_cfg()
                self.assertEqual(saved["skill_mode"], "combat")
                self.assertFalse(os.path.exists(os.path.join(tmp_dir, "config", "hud_config.json")))

                items = win_launcher.discover_mascot_stickers(ROOT_DIR)
                if len(items) >= 2:
                    app._mascot_items = items[:2]
                    app._mascot_index = 0
                    app._mascot_btn = None
                    app._mascot_quip_bubble = None
                    app._mascot_quip_after_id = None
                    app.root = None
                    app.var_mascot_name = _DummyVar("")
                    app.var_mascot_quip = _DummyVar("")
                    app._on_rotate_mascot()
                    self.assertFalse(os.path.exists(os.path.join(tmp_dir, "config", "launcher_ui.json")))
            finally:
                pc.BASE_DIR = orig_base

    def test_experimental_strategy_options_and_warning_metadata(self) -> None:
        """校验控制台自适应+四流派选项（含小游戏流）、成熟度标注与实验流派警示元数据闭环。"""
        opts = dict(win_launcher.STRATEGY_OPTIONS)
        self.assertEqual(
            set(opts.keys()),
            {"auto", "training_flow", "store_flow", "gacha_flow", "minigame_flow"},
        )
        self.assertEqual(win_launcher.STRATEGY_OPTIONS[0][0], "auto")
        self.assertIn("自适应", opts["auto"])
        self.assertFalse(lc.is_experimental_strategy("auto"))
        self.assertFalse(lc.is_experimental_strategy(lc.load_strategy("auto")))
        for stable_key in ("training_flow", "store_flow"):
            self.assertIn("已实测", opts[stable_key])
            self.assertNotIn("实验", opts[stable_key])
            strat = lc.load_strategy(stable_key)
            self.assertFalse(lc.is_experimental_strategy(strat))
            self.assertFalse(lc.is_experimental_strategy(stable_key))
        for exp_key in ("gacha_flow", "minigame_flow"):
            self.assertIn("实验", opts[exp_key])
            self.assertIn("实验版", opts[exp_key])
            strat = lc.load_strategy(exp_key)
            self.assertTrue(lc.is_experimental_strategy(strat))
            self.assertTrue(lc.is_experimental_strategy(exp_key))

    def test_tkinter_font_sizes_are_strict_integers(self) -> None:
        """防止 Tcl/Tk 因浮点字号触发启动崩溃（Issue #22）：静态审计（含 launcher 子包）+ _font 兜底校验。"""
        bad_float_fonts: list[str] = []
        audit_files = self._iter_launcher_source_files() + [
            ("win_floating_hud.py", os.path.join(SRC_DIR, "win_floating_hud.py")),
        ]
        for rel, fpath in audit_files:
            with open(fpath, "r", encoding="utf-8") as f:
                tree = ast.parse(f.read(), filename=fpath)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    fn = node.func
                    if isinstance(fn, ast.Attribute) and fn.attr == "_font" and node.args:
                        arg0 = node.args[0]
                        if isinstance(arg0, ast.Constant) and isinstance(arg0.value, float):
                            bad_float_fonts.append(f"{rel}:{node.lineno} _font({arg0.value})")
                    for kw in node.keywords:
                        if kw.arg == "font" and isinstance(kw.value, ast.Tuple):
                            for elt in kw.value.elts:
                                if isinstance(elt, ast.Constant) and isinstance(elt.value, float):
                                    bad_float_fonts.append(f"{rel}:{node.lineno} font tuple float {elt.value}")

        self.assertEqual(bad_float_fonts, [], f"发现禁止向 Tkinter 传入的浮点字号: {bad_float_fonts}")

        app = object.__new__(win_launcher.LQSNCoachDesktopApp)
        for bold_cjk in (True, False):
            app._use_bold_cjk = bold_cjk
            for raw_size in (8, 8.5, 9.2, 0, -3):
                spec = app._font(raw_size, bold=True)
                self.assertIsInstance(spec[1], int)
                self.assertGreaterEqual(spec[1], 1)

    _tk_probe_checked: bool = False
    _tk_probe_error: str | None = None
    _tk_orig_scaling: float | None = None

    @classmethod
    def _ensure_tk_display_ready(cls, test_case: unittest.TestCase, *, require_tkfont: bool = False) -> None:
        """类级只探活一次真实 Tk 显示器，避免每个测试重复创建销毁探测窗；无显示器时显式 skipTest 而非静默 return。"""
        tk_mod = win_launcher.tk
        if tk_mod is None or (require_tkfont and win_launcher.tkfont is None):
            test_case.skipTest("当前 Python 环境未安装 tkinter / tkfont")
        if not cls._tk_probe_checked:
            cls._tk_probe_checked = True
            ensure_offscreen_tk_display()
            try:
                probe = tk_mod.Tk()
                probe.withdraw()
                cls._tk_orig_scaling = float(probe.tk.call("tk", "scaling"))
                probe.destroy()
            except Exception as exc:
                cls._tk_probe_error = f"当前环境无可用 Tk 显示器: {exc}"
        if cls._tk_probe_error:
            test_case.skipTest(cls._tk_probe_error)

    def test_preview_ui_real_tk_boot_smoke(self) -> None:
        """有可用 Tk 显示环境时真实启动 --preview 控制台并切换实验流派提示条，拦截 UI 初始化 TclError。"""
        self._ensure_tk_display_ready(self)

        app = win_launcher.LQSNCoachDesktopApp(preview_mode=True)
        try:
            app.root.withdraw()
            app.root.update_idletasks()
            # 验证已转正商店流不弹实验暖黄卡，实验流派扭蛋流正常展开，切回训练流正常收起
            store_lbl = dict(win_launcher.STRATEGY_OPTIONS)["store_flow"]
            app.var_strategy.set(store_lbl)
            app._on_strategy_changed()
            app.root.update_idletasks()
            self.assertEqual(app.strategy_name, "store_flow")
            self.assertFalse(bool(app._strategy_warn_frame.winfo_manager()))

            gacha_lbl = dict(win_launcher.STRATEGY_OPTIONS)["gacha_flow"]
            app.var_strategy.set(gacha_lbl)
            app._on_strategy_changed()
            app.root.update_idletasks()
            self.assertEqual(app.strategy_name, "gacha_flow")
            self.assertTrue(bool(app._strategy_warn_frame.winfo_manager()))

            app._on_reset_to_training_flow()
            app.root.update_idletasks()
            self.assertEqual(app.strategy_name, "training_flow")
            self.assertFalse(bool(app._strategy_warn_frame.winfo_manager()))

            # 圣诞窗口期内验证顶栏版本胶囊保持纯净静态，且系统页开关零位移切换圣诞氛围
            if getattr(app, "_xmas_in_window", False):
                prev_xmas = bool(app._xmas_active)
                self.assertIn("xmas_festival", app._settings_toggles)
                self.assertFalse(hasattr(app, "_xmas_badge_icon_canvas"))
                self.assertEqual(bool(app.var_xmas_festival.get()), prev_xmas)
                hdr_h_before = app._header_shell.winfo_reqheight()
                ver_w_before = app._ver_wrap.winfo_reqwidth()

                # 1) 在系统页关闭/切换圣诞氛围，状态与变量同步且零位移
                app._settings_toggles["xmas_festival"].toggle()
                app.root.update_idletasks()
                self.assertEqual(app._xmas_active, not prev_xmas)
                self.assertEqual(bool(app.var_xmas_festival.get()), not prev_xmas)
                self.assertEqual(app._header_shell.winfo_reqheight(), hdr_h_before)
                self.assertEqual(app._ver_wrap.winfo_reqwidth(), ver_w_before)

                # 2) 再次拨回，状态同步恢复
                app._settings_toggles["xmas_festival"].toggle()
                app.root.update_idletasks()
                self.assertEqual(app._xmas_active, prev_xmas)
                self.assertEqual(bool(app.var_xmas_festival.get()), prev_xmas)
                self.assertEqual(app._header_shell.winfo_reqheight(), hdr_h_before)
                self.assertEqual(app._ver_wrap.winfo_reqwidth(), ver_w_before)
        finally:
            try:
                app._on_close(force_quit=True)
            except Exception:
                app._closing = True
                try:
                    app._cleanup_tk_resources()
                except Exception:
                    pass
            del app
            import gc
            gc.collect()

    def test_christmas_festival_window_prefs_hat_and_dashboard_assets(self):
        """验证圣诞氛围日期窗口、年度收起记忆、看板娘圣诞帽渲染与作战室静默挂载。"""
        from datetime import datetime
        from unittest import mock

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HOOPCOACH_FESTIVAL", None)
            self.assertTrue(win_launcher.XMAS_FESTIVAL_AUTO_ENABLED)
            self.assertFalse(win_launcher.is_christmas_festival_window(datetime(2026, 12, 16, 23, 59)))
            self.assertTrue(win_launcher.is_christmas_festival_window(datetime(2026, 12, 17, 0, 0)))
            self.assertTrue(win_launcher.is_christmas_festival_window(datetime(2026, 12, 25, 12, 0)))
            self.assertTrue(win_launcher.is_christmas_festival_window(datetime(2026, 12, 26, 23, 59)))
            self.assertFalse(win_launcher.is_christmas_festival_window(datetime(2026, 12, 27, 0, 0)))
            with mock.patch.object(win_launcher, "XMAS_FESTIVAL_AUTO_ENABLED", False):
                self.assertFalse(win_launcher.is_christmas_festival_window(datetime(2026, 12, 25, 12, 0)))

        with mock.patch.dict(os.environ, {"HOOPCOACH_FESTIVAL": "christmas"}):
            self.assertTrue(win_launcher.is_christmas_festival_window(datetime(2026, 6, 1)))
            self.assertFalse(
                win_launcher.is_christmas_dismissed_in_prefs(
                    {"xmas_dismissed_year": "2026"}, datetime(2026, 12, 20)
                )
            )

        with mock.patch.dict(os.environ, {"HOOPCOACH_FESTIVAL": "off"}):
            self.assertFalse(win_launcher.is_christmas_festival_window(datetime(2026, 12, 25)))

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HOOPCOACH_FESTIVAL", None)
            self.assertTrue(
                win_launcher.is_christmas_dismissed_in_prefs(
                    {"xmas_dismissed_year": "2026"}, datetime(2026, 12, 24)
                )
            )
            self.assertFalse(
                win_launcher.is_christmas_dismissed_in_prefs(
                    {"xmas_dismissed_year": "2025"}, datetime(2026, 12, 24)
                )
            )

        # 看板娘 2× 超采样圣诞帽：尺寸保持不变，且画面确有圣诞帽绘制像素差异
        items = win_launcher.discover_mascot_stickers(ROOT_DIR)
        if items:
            im_plain = win_launcher.render_mascot_sticker_image(
                items[0]["path"], size=40, hover=False, bg_hex="#FFFFFF", santa_hat=False
            )
            im_hat = win_launcher.render_mascot_sticker_image(
                items[0]["path"], size=40, hover=False, bg_hex="#FFFFFF", santa_hat=True
            )
            self.assertIsNotNone(im_plain)
            self.assertIsNotNone(im_hat)
            self.assertEqual(im_plain.size, im_hat.size)
            self.assertNotEqual(im_plain.tobytes(), im_hat.tobytes())

        # 作战室前端圣诞氛围资产齐全并已正确接线
        idx_html = os.path.join(ROOT_DIR, "dashboard", "index.html")
        xmas_css = os.path.join(ROOT_DIR, "dashboard", "css", "festival_christmas.css")
        xmas_js = os.path.join(ROOT_DIR, "dashboard", "js", "festival.js")
        snow_cap = os.path.join(ROOT_DIR, "dashboard", "assets", "xmas_snow_cap.png")
        self.assertTrue(os.path.isfile(xmas_css))
        self.assertTrue(os.path.isfile(xmas_js))
        self.assertTrue(os.path.isfile(snow_cap))
        with open(idx_html, "r", encoding="utf-8") as f:
            html_text = f.read()
        with open(xmas_css, "r", encoding="utf-8") as f:
            css_text = f.read()
        self.assertIn("css/festival_christmas.css", html_text)
        self.assertIn("lqsn_dash_xmas_dismissed_year_v1", html_text)
        self.assertIn("../assets/xmas_snow_cap.png", css_text)

    def test_scoreboard_header_rounded_card_and_dashboard_live_summary(self) -> None:
        # 1) 亮白通透顶栏 + 漫画圆角浮卡描边与阴影存在性/亮度层次契约
        for key in ("header_bg", "card_border", "card_shadow"):
            self.assertIn(key, win_launcher.THEME)
            self.assertTrue(self._is_valid_hex(win_launcher.THEME[key]), f"THEME[{key}] 非法")
        self.assertGreater(self._rel_luminance(win_launcher.THEME["header_bg"]), 0.85)
        self.assertGreater(
            self._rel_luminance(win_launcher.THEME["card_shadow"]),
            self._rel_luminance(win_launcher.THEME["card_border"]),
        )

        with tempfile.TemporaryDirectory(prefix="hoopcoach_dash_sum_") as tmp_dir:
            # 2) 冷启动未绑定有效目录且无补记：回退引导语且 is_live=False
            info0 = win_launcher.load_daily_memo_structured(log_dir=None, base_dir=tmp_dir, preview_mode=False)
            self.assertFalse(info0["is_live"])
            t0, s0 = win_launcher.load_daily_memo_summary(log_dir=None, base_dir=tmp_dir, preview_mode=False)
            self.assertEqual(t0, win_launcher.DASHBOARD_SUMMARY_DEFAULT_TITLE)
            self.assertEqual(s0, win_launcher.DASHBOARD_SUMMARY_DEFAULT_SUB)

            # 3) preview_mode 零写盘演示态（含结构化进度：模拟战未满、竞技场打满）
            infop = win_launcher.load_daily_memo_structured(log_dir=None, base_dir=tmp_dir, preview_mode=True)
            self.assertTrue(infop["is_live"])
            self.assertEqual(infop["hm_done"], 2)
            self.assertEqual(infop["ar_done"], 5)
            tp, sp = win_launcher.load_daily_memo_summary(log_dir=None, base_dir=tmp_dir, preview_mode=True)
            self.assertEqual(tp, win_launcher.PREVIEW_DAILY_SUMMARY_TITLE)
            self.assertEqual(sp, win_launcher.PREVIEW_DAILY_SUMMARY_SUB)
            self.assertFalse(os.path.exists(os.path.join(tmp_dir, "data", "daily_status.json")))

            # 4) 真实日志目录 + daily_tracker 手动补记（含完成态自动亮 ✓）
            logs_dir = os.path.join(tmp_dir, "Logs")
            os.makedirs(logs_dir, exist_ok=True)
            cache_file = os.path.join(tmp_dir, "data", "daily_status.json")
            import daily_tracker

            daily_tracker.adjust_daily_progress("holy_mountain", "inc", logs_dir=logs_dir, cache_file=cache_file)
            daily_tracker.adjust_daily_progress("holy_mountain", "inc", logs_dir=logs_dir, cache_file=cache_file)
            daily_tracker.adjust_daily_progress("holy_mountain", "inc", logs_dir=logs_dir, cache_file=cache_file)
            daily_tracker.adjust_daily_progress("arena", "inc", logs_dir=logs_dir, cache_file=cache_file)
            daily_tracker.adjust_daily_progress("equip_friend", "inc", logs_dir=logs_dir, cache_file=cache_file)
            daily_tracker.adjust_daily_progress("note_guild", "inc", logs_dir=logs_dir, cache_file=cache_file)

            t1, s1 = win_launcher.load_daily_memo_summary(log_dir=logs_dir, base_dir=tmp_dir, preview_mode=False)
            self.assertEqual(t1, "模拟战 3/3✓ · 竞技场 1/5")
            self.assertEqual(s1, "训练 0 局 · 借器材 1/6 · 笔记 1/6")

    def test_v2_console_ux_chips_toggle_and_missing_dir_prompt(self) -> None:
        """校验新版交互闭环：偏科一键胶囊+倍率显隐、HUD 模块胶囊切换、已连接隐藏低频目录按钮。"""
        self._ensure_tk_display_ready(self)

        app = win_launcher.LQSNCoachDesktopApp(preview_mode=True)
        try:
            app.root.withdraw()
            app.root.update_idletasks()

            # 1) 偏科胶囊切换：选「偏投射」展开倍率二段器，切回「不偏科」收起
            app._select_focus_stat("偏投射")
            app.root.update_idletasks()
            self.assertEqual(app.hud_cfg["focus"]["stat"], 101)
            self.assertEqual(app._focus_bonus_track.winfo_manager(), "pack")

            app._select_focus_bonus("强力 1.30×")
            app.root.update_idletasks()
            self.assertAlmostEqual(float(app.hud_cfg["focus"]["bonus"]), 1.30, places=2)

            app._select_focus_stat("不偏科")
            app.root.update_idletasks()
            self.assertIsNone(app.hud_cfg["focus"]["stat"])
            self.assertEqual(app._focus_bonus_track.winfo_manager(), "")

            # 2) 已连接态自动隐藏低频目录引导按钮；未定位目录态自动亮出
            self.assertEqual(app._btn_dir_missing.winfo_manager(), "")
            app.log_dir = ""
            app._set_connection_status("warn", "未定位游戏目录")
            app.root.update_idletasks()
            self.assertEqual(app._btn_dir_missing.winfo_manager(), "pack")
            app._set_connection_status("ok", "已连接")
            app.root.update_idletasks()
            self.assertEqual(app._btn_dir_missing.winfo_manager(), "")

            # 2b) 游戏窗口在跑但附着日志已退出 → 琥珀「检测到旧日志」+ 亮出选择目录；日志恢复活动后回绿灯
            from unittest import mock

            orig_mirror = app.mirror
            cls = win_launcher.LQSNCoachDesktopApp
            try:
                app.mirror = types.SimpleNamespace(log_path=os.path.join(tempfile.gettempdir(), "old_game.txt"))
                with mock.patch.object(cls, "_probe_log_staleness", return_value="quit"), mock.patch.object(
                    cls, "_is_game_window_running", return_value=False
                ):
                    app._maybe_check_stale_log(force=True)
                self.assertFalse(app._stale_log_active)
                with mock.patch.object(cls, "_probe_log_staleness", return_value="quit"), mock.patch.object(
                    cls, "_is_game_window_running", return_value=True
                ):
                    app._maybe_check_stale_log(force=True)
                app.root.update_idletasks()
                self.assertTrue(app._stale_log_active)
                self.assertEqual(app._status_level, "warn")
                self.assertEqual(app.var_status_badge.get(), "检测到旧日志")
                self.assertEqual(app._btn_dir_missing.winfo_manager(), "pack")
                app._maybe_check_stale_log(had_activity=True)
                app.root.update_idletasks()
                self.assertFalse(app._stale_log_active)
                self.assertEqual(app._status_level, "ok")
                self.assertEqual(app._btn_dir_missing.winfo_manager(), "")
            finally:
                app.mirror = orig_mirror

            # 2c) 育成流派下拉框独占整行，目录/重扫收进下拉底部动作项
            footer_labels = [lbl for lbl, _cb in app.cb_strategy._footer_actions]
            self.assertEqual(footer_labels, ["打开策略目录…", "重新扫描策略"])
            self.assertFalse(hasattr(app, "btn_custom_strategy_dir"))

            # 3) Tab 2 模块胶囊一键开关与恢复全开
            first_key = next(iter(app.var_recs))
            app._toggle_rec_module(first_key)
            self.assertFalse(app.var_recs[first_key].get())
            app._on_enable_all_recs()
            self.assertTrue(all(v.get() for v in app.var_recs.values()))
        finally:
            try:
                app._on_close(force_quit=True)
            except Exception:
                app._closing = True
                try:
                    app._cleanup_tk_resources()
                except Exception:
                    pass
            del app
            import gc
            gc.collect()

    def test_probe_log_staleness_quit_marker_and_idle(self) -> None:
        """旧日志探测只读尾部：含 OnApplicationQuit → quit；长时间无写入 → idle；新鲜日志 → 空串。"""
        probe = win_launcher.LQSNCoachDesktopApp._probe_log_staleness
        with tempfile.TemporaryDirectory() as td:
            fresh = os.path.join(td, "fresh.txt")
            with open(fresh, "w", encoding="utf-8") as f:
                f.write("x" * (win_launcher.STALE_LOG_TAIL_BYTES + 100) + "\nEDU_MODEL ...\n")
            self.assertEqual(probe(fresh), "")
            quit_p = os.path.join(td, "quit.txt")
            with open(quit_p, "w", encoding="utf-8") as f:
                f.write("EDU_MODEL ...\n[Unity] OnApplicationQuit\n")
            self.assertEqual(probe(quit_p), "quit")
            old_ts = os.path.getmtime(fresh) - win_launcher.STALE_LOG_IDLE_SEC - 60
            os.utime(fresh, (old_ts, old_ts))
            self.assertEqual(probe(fresh), "idle")
            self.assertEqual(probe(os.path.join(td, "missing.txt")), "")
            self.assertEqual(probe(""), "")

    def test_dark_theme_tri_state_palette_persistence_and_live_switch(self) -> None:
        """校验桌面控制台夜间模式三态（跟随系统/浅色/深色）、持久化与零重启实时换肤。"""
        from unittest import mock

        # 1) 亮/暗调色板 Token 键集合必须完全对齐，合法 #RRGGBB 且明暗亮度关系显著分离
        self.assertEqual(set(win_launcher.THEME_LIGHT.keys()), set(win_launcher.THEME_DARK.keys()))
        light_bg = win_launcher.THEME["bg"].upper()
        dark_bg = win_launcher.THEME_DARK["bg"].upper()
        dark_hdr = win_launcher.THEME_DARK["header_bg"].upper()
        for key in ("bg", "header_bg", "card_border", "ink", "surface"):
            self.assertTrue(self._is_valid_hex(win_launcher.THEME_LIGHT[key]), f"LIGHT[{key}] 非法")
            self.assertTrue(self._is_valid_hex(win_launcher.THEME_DARK[key]), f"DARK[{key}] 非法")
        self.assertGreater(self._rel_luminance(light_bg), 0.75)
        self.assertLess(self._rel_luminance(dark_bg), 0.08)
        self.assertLess(self._rel_luminance(dark_hdr), 0.12)
        self.assertGreater(self._contrast_ratio(dark_bg, win_launcher.THEME_DARK["ink"]), 7.0)
        self.assertGreater(
            self._rel_luminance(win_launcher.THEME_DARK["card_border"]),
            self._rel_luminance(dark_bg),
        )

        # 2) 三态规范化与解析（含环境变量覆盖）
        self.assertEqual(win_launcher.normalize_theme_mode("light"), "light")
        self.assertEqual(win_launcher.normalize_theme_mode("DARK"), "dark")
        self.assertEqual(win_launcher.normalize_theme_mode("system"), "system")
        self.assertEqual(win_launcher.normalize_theme_mode("unknown"), "system")
        self.assertEqual(win_launcher.resolve_effective_theme_mode("system", system_is_dark=True), "dark")
        self.assertEqual(win_launcher.resolve_effective_theme_mode("system", system_is_dark=False), "light")
        self.assertEqual(win_launcher.resolve_effective_theme_mode("light", system_is_dark=True), "light")
        self.assertEqual(win_launcher.resolve_effective_theme_mode("dark", system_is_dark=False), "dark")
        with mock.patch.dict(os.environ, {"HOOPCOACH_THEME": "dark"}):
            self.assertTrue(win_launcher.detect_system_theme_is_dark())
        with mock.patch.dict(os.environ, {"HOOPCOACH_THEME": "light"}):
            self.assertFalse(win_launcher.detect_system_theme_is_dark())

        # 3) 持久化写入 config/launcher_ui.json 与 --preview 隔离零写盘
        with tempfile.TemporaryDirectory(prefix="hoopcoach_theme_prefs_") as tmp_dir:
            orig_base = pc.BASE_DIR
            pc.BASE_DIR = tmp_dir
            try:
                app_stub = object.__new__(win_launcher.LQSNCoachDesktopApp)
                app_stub._preview_mode = False
                app_stub._theme_mode = "system"
                app_stub._effective_theme = "light"
                app_stub._is_dark_theme = False
                app_stub._theme = dict(win_launcher.THEME_LIGHT)
                app_stub._theme_hooks = []
                app_stub._theme_mode_buttons = {}
                app_stub._tab_frames = {}
                app_stub._tab_buttons = {}
                app_stub._mode_buttons = {}
                app_stub._skill_mode_buttons = {}
                app_stub._focus_chip_buttons = {}
                app_stub._focus_bonus_buttons = {}
                app_stub._rec_chip_buttons = {}
                app_stub._mascot_items = []
                app_stub._xmas_in_window = False
                app_stub.cb_strategy = None
                app_stub.root = None
                app_stub.var_theme_mode = _DummyVar("system")
                app_stub.var_diegetic_mode = _DummyVar("diegetic")
                app_stub.var_skill_mode = _DummyVar("score")
                app_stub.var_focus_stat = _DummyVar("不偏科")
                app_stub.var_focus_bonus = _DummyVar("轻度 1.15×")
                app_stub.var_recs = {}
                app_stub.var_mascot_name = _DummyVar("")

                app_stub._select_theme_mode("dark")
                self.assertEqual(app_stub._effective_theme, "dark")
                self.assertTrue(app_stub._is_dark_theme)
                self.assertEqual(app_stub._theme["bg"].upper(), dark_bg)
                prefs = win_launcher.load_launcher_ui_prefs(tmp_dir)
                self.assertEqual(prefs.get("theme_mode"), "dark")
                # 模块级 THEME 必须未被污染
                self.assertEqual(win_launcher.THEME["bg"].upper(), light_bg)
            finally:
                pc.BASE_DIR = orig_base

        # 4) 真实 Tk 实机实时切肤：light -> dark -> system -> light 零 TclError
        self._ensure_tk_display_ready(self)

        app = win_launcher.LQSNCoachDesktopApp(preview_mode=True, theme_override="light")
        try:
            app.root.withdraw()
            app.root.update_idletasks()
            self.assertFalse(app._is_dark_theme)
            self.assertEqual(set(app._theme_mode_buttons.keys()), {"system", "light", "dark"})

            app._select_theme_mode("dark")
            app.root.update_idletasks()
            self.assertTrue(app._is_dark_theme)
            self.assertEqual(str(app.root.cget("bg")).upper(), dark_bg)
            self.assertEqual(str(app._header_shell.cget("bg")).upper(), dark_hdr)

            app._switch_tab("settings", animate=False)
            app.root.update_idletasks()
            app._select_theme_mode("light")
            app.root.update_idletasks()
            self.assertFalse(app._is_dark_theme)
            self.assertEqual(str(app.root.cget("bg")).upper(), light_bg)
            self.assertEqual(win_launcher.THEME["bg"].upper(), light_bg)
        finally:
            try:
                app._on_close(force_quit=True)
            except Exception:
                app._closing = True
                try:
                    app._cleanup_tk_resources()
                except Exception:
                    pass
            del app
            import gc
            gc.collect()

    def test_initial_window_height_tracks_home_tab_only(self) -> None:
        """初始窗高只贴合高频「实时护航」首屏，不被「偏好与工具」多选项反向撑出首页底部空洞。"""
        from unittest import mock

        self._ensure_tk_display_ready(self)

        with (
            mock.patch.dict(os.environ, {"HOOPCOACH_FESTIVAL": "christmas"}),
            mock.patch.object(
                win_launcher.lc,
                "load_hud_config",
                return_value=win_launcher.lc.normalize_hud_config_dict({"strategy_name": "training_flow"}),
            ),
        ):
            app = win_launcher.LQSNCoachDesktopApp(preview_mode=True, theme_override="dark")
            try:
                app.root.withdraw()
                app.root.update_idletasks()
                geom = app.root.geometry()
                init_h = int(geom.split("+", 1)[0].split("x", 1)[1])
                home_h = app._tab_frames["home"].winfo_reqheight()
                settings_h = app._tab_frames["settings"].winfo_reqheight()
                bottom_pad = app._s(12)
                scroll_pad = app._s(12)
                chrome_h = (
                    (app._accent_bar.winfo_reqheight() if app._accent_bar is not None else app._s(3))
                    + (app._header_shell.winfo_reqheight() if app._header_shell is not None else app._s(64))
                    + ((app._bottom_wrap.winfo_reqheight() + bottom_pad) if app._bottom_wrap is not None else app._s(36))
                    + scroll_pad
                    + app._s(8)
                )
                expected_home_h = chrome_h + home_h
                self.assertGreater(settings_h, home_h, "圣诞态设置页应高于首页以构成回归场景")
                self.assertLessEqual(
                    abs(init_h - expected_home_h),
                    4,
                    f"初始窗高 {init_h} 应紧贴首页高度 {expected_home_h}，不应被设置页（{chrome_h + settings_h}）撑大",
                )
            finally:
                try:
                    app._on_close(force_quit=True)
                except Exception:
                    app._closing = True
                    try:
                        app._cleanup_tk_resources()
                    except Exception:
                        pass
                del app
                import gc
                gc.collect()

    def test_hidpi_pill_height_focus_header_and_card3_status_no_overlap(self) -> None:
        """回归：1.0×/1.5×/1.75× HiDPI 下全页胶囊永不压字、偏科头零裁切零抖动、卡片 3 长提示零撞车。"""
        from unittest import mock

        tk_mod = win_launcher.tk
        tkfont_mod = win_launcher.tkfont
        self._ensure_tk_display_ready(self, require_tkfont=True)
        orig_scaling = self._tk_orig_scaling if self._tk_orig_scaling is not None else 1.0

        long_msg = "检测到刚抽卡 · 可打开游戏「器材库」2 秒自动核验或点扫描"

        try:
            for scale in (1.0, 1.5, 1.75):
                with mock.patch.dict(os.environ, {"HOOPCOACH_FESTIVAL": "christmas"}):
                    app = win_launcher.LQSNCoachDesktopApp(
                        preview_mode=True,
                        theme_override="light",
                        dpi_scale_override=scale,
                    )
                    try:
                        app.root.withdraw()
                        app.root.update_idletasks()
                        self.assertAlmostEqual(app._dpi_scale, scale, delta=0.05)

                        # 1) 即使直接传固定 1× 矮高度，_PillButton 也不得小于实测字体 linespace + 2*pady
                        raw_btn = win_launcher._PillButton(
                            app.root,
                            text="扫描战绩",
                            font=app._font(8, bold=True),
                            height=20,
                            pady=2,
                            border="#CBD8F0",
                        )
                        raw_ls = int(tkfont_mod.Font(root=app.root, font=raw_btn._font).metrics("linespace"))
                        self.assertGreaterEqual(
                            int(raw_btn.winfo_reqheight()),
                            raw_ls + 4,
                            f"scale={scale} 下固定 height=20 仍不得压扁字高 {raw_ls}",
                        )
                        raw_btn.destroy()

                        # 2) 遍历收集整页所有 _PillButton（含 _CustomDropdown），逐一断言不小于字高 + 2*pady
                        pills: list = []

                        def _collect(w) -> None:
                            if isinstance(w, win_launcher._PillButton):
                                pills.append(w)
                            for ch in w.winfo_children():
                                _collect(ch)

                        _collect(app.root)
                        self.assertGreaterEqual(len(pills), 20)
                        for pb in pills:
                            ls = int(tkfont_mod.Font(root=app.root, font=pb._font).metrics("linespace"))
                            req_h = int(pb.winfo_reqheight())
                            min_need = max(ls, pb._icon_size if pb._icon else 0) + pb._pady * 2
                            self.assertGreaterEqual(
                                req_h,
                                min_need,
                                f"scale={scale} 控件 '{pb._text}' 高度 {req_h} < 最小需求 {min_need} (linespace={ls}, pady={pb._pady})",
                            )

                        # 3) row_focus_hdr 展开倍率二段器不裁切，且切换偏科前后零高度抖动
                        hdr_h_off = int(app._row_focus_hdr.winfo_reqheight())
                        app._select_focus_stat("偏投射")
                        app.root.update_idletasks()
                        hdr_h_on = int(app._row_focus_hdr.winfo_reqheight())
                        track_h = int(app._focus_bonus_track.winfo_reqheight())
                        self.assertEqual(hdr_h_off, hdr_h_on, f"scale={scale} 切换偏科时 row_focus_hdr 不应抖动")
                        self.assertGreaterEqual(
                            hdr_h_on,
                            track_h,
                            f"scale={scale} row_focus_hdr 高度 {hdr_h_on} 小于倍率胶囊高度 {track_h}",
                        )

                        # 4) 高倍率下非文字视觉元素（开关 / 看板娘 / 彩灯）按比例放大
                        if scale >= 1.5:
                            self.assertGreater(app._hud_toggle_switch._sw_h, 23)
                            self.assertGreater(app._mascot_sticker_size(), 40)
                            self.assertGreater(app._xmas_garland_h, win_launcher._XMAS_GARLAND_FULL_H)

                        # 5) 卡片 3 顶栏彻底不含状态标签；长文案改为卡片内独立折行轻提示条，空串零占位
                        self.assertEqual(app._scan_status_bar.winfo_manager(), "")
                        self.assertNotIn(app._lbl_scan_status, app._c3_hdr.winfo_children())
                        app.var_scan_status.set(long_msg)
                        app.root.update_idletasks()
                        self.assertEqual(app._scan_status_bar.winfo_manager(), "pack")
                        self.assertGreaterEqual(int(app._lbl_scan_status.cget("wraplength")), 200)
                        app.var_scan_status.set("")
                        app.root.update_idletasks()
                        self.assertEqual(app._scan_status_bar.winfo_manager(), "")
                    finally:
                        try:
                            app._on_close(force_quit=True)
                        except Exception:
                            app._closing = True
                            try:
                                app._cleanup_tk_resources()
                            except Exception:
                                pass
                        del app
                        import gc
                        gc.collect()
        finally:
            try:
                restore = tk_mod.Tk()
                restore.withdraw()
                restore.tk.call("tk", "scaling", orig_scaling)
                restore.destroy()
            except Exception:
                pass

    def test_update_banner_no_auto_popup_and_hud_sync(self) -> None:
        """验证定时静默查到新版/远端公告时：绝不自动弹窗，顶部横幅+HUD轻条同步联动，且点关闭后本轮不再重复出现。"""
        from unittest import mock
        import updater

        self._ensure_tk_display_ready(self)

        app = win_launcher.LQSNCoachDesktopApp(preview_mode=True)
        try:
            app.root.withdraw()
            app.root.update_idletasks()
            # 初始零占位隐藏
            self.assertEqual(app._update_banner_frame.winfo_manager(), "")

            hud_calls: list = []
            app.hud.set_remote_update_banner = lambda p: hud_calls.append(("set", dict(p)))
            app.hud.clear_remote_update_banner = lambda dismiss_key="": hud_calls.append(("clear", dismiss_key))

            with mock.patch.object(updater, "open_update_dialog") as m_dialog:
                # 1) 静默查到无新版但带赛季赶工 notice -> 不弹窗、展示公告条并同步 HUD
                res_notice = updater.UpdateCheckResult(
                    ok=True,
                    has_update=False,
                    current_version="v0.27.4",
                    latest_version="v0.27.4",
                    notice={
                        "text": "12/24 新剧本适配赶工中，保持开启发版后将自动提示",
                        "hud_text": "新剧本适配赶工中 · 发版后自动提醒",
                        "tag": "赛季快报",
                        "level": "info",
                    },
                )
                app._on_check_updates_done(res_notice, silent=True)
                app.root.update_idletasks()
                m_dialog.assert_not_called()
                self.assertEqual(app._update_banner_frame.winfo_manager(), "pack")
                self.assertEqual(app._update_banner_mode, "notice")
                self.assertEqual(app._btn_update_banner_action.winfo_manager(), "")
                self.assertEqual(hud_calls[-1][0], "set")
                self.assertEqual(hud_calls[-1][1]["kind"], "notice")

                # 2) 静默查到 high 级新版 -> 仍绝不自动弹窗，升级为暖金更新横幅并透传 high 给 HUD
                res_high = updater.UpdateCheckResult(
                    ok=True,
                    has_update=True,
                    mode="patch",
                    current_version="v0.27.4",
                    latest_version="v0.28.0",
                    urgency="high",
                    hud_hint="新剧本训练适配已上线",
                    total_download_bytes=1680 * 1024,
                )
                app._on_check_updates_done(res_high, silent=True)
                app.root.update_idletasks()
                m_dialog.assert_not_called()
                self.assertEqual(app._update_banner_frame.winfo_manager(), "pack")
                self.assertEqual(app._update_banner_mode, "update")
                self.assertEqual(app._btn_update_banner_action.winfo_manager(), "pack")
                self.assertIn("v0.28.0", app.var_update_banner.get())
                self.assertEqual(hud_calls[-1][0], "set")
                self.assertEqual(hud_calls[-1][1]["urgency"], "high")

                # 3) 切换浅/深主题时横幅无异常刷新
                app._apply_theme("dark")
                app.root.update_idletasks()
                app._apply_theme("light")
                app.root.update_idletasks()

                # 4) 点击关闭横幅 -> 立刻隐藏横幅与 HUD 轻条，且同一版本再次静默轮询不再冒出
                app._on_dismiss_update_banner()
                app.root.update_idletasks()
                self.assertEqual(app._update_banner_frame.winfo_manager(), "")
                self.assertEqual(hud_calls[-1], ("clear", "update:v0.28.0"))

                app._on_check_updates_done(res_high, silent=True)
                self.assertEqual(app._update_banner_frame.winfo_manager(), "")

                # 5) 定时静默轮询间隔为 60 分钟；静默复查透传上次结果以复用缺图校验，手动检查强制全量重查
                self.assertEqual(app.UPDATE_POLL_INTERVAL_MS, 60 * 60 * 1000)
                captured_prev: list = []

                def _fake_check(*, meta=None, previous_result=None, **kwargs):
                    captured_prev.append(previous_result)
                    return res_high

                class _SyncThread:
                    def __init__(self, target=None, daemon=None):
                        self._target = target

                    def start(self):
                        if self._target:
                            self._target()

                with mock.patch.object(updater, "check_for_updates", side_effect=_fake_check), \
                        mock.patch.object(win_launcher.threading, "Thread", _SyncThread), \
                        mock.patch.object(app.root, "after", side_effect=lambda _ms, fn: fn()):
                    app._checking_updates = False
                    app._start_check_updates(silent=True)
                    app._checking_updates = False
                    app._start_check_updates(silent=False)
                self.assertIs(captured_prev[0], res_high)
                self.assertIsNone(captured_prev[1])
        finally:
            try:
                app._on_close(force_quit=True)
            except Exception:
                app._closing = True
                try:
                    app._cleanup_tk_resources()
                except Exception:
                    pass
            del app
            import gc
            gc.collect()

    def test_feedback_v2_context_theme_mascot_and_capture(self) -> None:
        """验证 Track C：切窗前 last_active_view_mode 保留、深色态/看板娘/安全抓拍回调透传及策略反馈去串题。"""
        from unittest import mock
        import hud_controller_base
        import issue_reporter
        import win_floating_hud

        # 1) HUDControllerBase 记录最后一个非 empty/hidden/ready 的有效游戏场景
        ctrl = object.__new__(hud_controller_base.HUDControllerBase)
        ctrl._active_view_mode = "ready"
        ctrl._last_visible_view_mode = ""
        ctrl._set_active_view_mode("ycjm01")
        self.assertEqual(ctrl._active_view_mode, "ycjm01")
        self.assertEqual(ctrl._last_visible_view_mode, "ycjm01")
        ctrl._set_active_view_mode("hidden")
        self.assertEqual(ctrl._active_view_mode, "hidden")
        self.assertEqual(ctrl._last_visible_view_mode, "ycjm01")
        ctrl._set_active_view_mode("ready")
        self.assertEqual(ctrl._last_visible_view_mode, "ycjm01")
        ctrl._set_active_view_mode("initactor")
        self.assertEqual(ctrl._last_visible_view_mode, "initactor")

        # 2) WindowsFloatingHUD.get_diagnostic_context() 透传 last_active_view_mode
        hud_stub = object.__new__(win_floating_hud.WindowsFloatingHUD)
        hud_stub.last_game_rect = (10, 20, 1280, 720)
        hud_stub.diegetic_mode = True
        hud_stub.pil_available = True
        hud_stub.follow_game_focus = True
        hud_stub._active_view_mode = "hidden"
        hud_stub._last_visible_view_mode = "ycjm02"
        hud_stub._last_state = {"round": 6, "exp_round": 2, "round_type": 1}
        diag = hud_stub.get_diagnostic_context()
        self.assertEqual(diag["active_view_mode"], "hidden")
        self.assertEqual(diag["last_active_view_mode"], "ycjm02")

        # 3) _on_note_selection_before_render 同步记录 initactor
        hud_stub._last_note_scan_badge = ""
        hud_stub._last_note_scan_status = ""
        hud_stub._rec_enabled = lambda _k: False
        hud_stub._on_scene_hidden = lambda: None
        hud_stub._on_note_selection_before_render({}, "", "")
        self.assertEqual(hud_stub._active_view_mode, "initactor")
        self.assertEqual(hud_stub._last_visible_view_mode, "initactor")

        # 4) win_launcher 的 _get_feedback_context / _build_feedback_dialog_kwargs / 安全抓拍回调
        app = object.__new__(win_launcher.LQSNCoachDesktopApp)
        app.root = mock.MagicMock()
        app.hud = hud_stub
        app.hud_cfg = {"focus": {"stat": "atk", "bonus": 20}}
        app.mirror = None
        app.strategy_name = "gacha_flow"
        app._is_dark_theme = True
        app._mascot_index = 0
        app._mascot_items = [
            {"char_id": 1001, "name": "小星", "path": "/tmp/fake_mascot.png"},
        ]
        app._active_runtime_error = {
            "category": "crash",
            "title": "测试异常",
            "description": "traceback",
            "context": "单元",
        }
        hud_stub._last_visible_view_mode = "ycjm02"
        hud_stub._active_view_mode = "hidden"

        fb_ctx = app._get_feedback_context()
        self.assertEqual(fb_ctx["last_active_view_mode"], "ycjm02")
        self.assertEqual(fb_ctx["game_rect"], (10, 20, 1280, 720))

        # 抓拍优先走 screen_capture.capture_game_frame()（穿透遮挡 + 超宽 1280 缩放），失败/None 时回退区域抓拍
        import io
        import screen_capture
        try:
            from PIL import Image as _PILImage
        except Exception:
            _PILImage = None

        if _PILImage is not None:
            wide_img = _PILImage.new("RGB", (1600, 900), (20, 80, 160))
            with mock.patch.object(screen_capture, "capture_game_frame", return_value=wide_img) as m_frame, \
                    mock.patch.object(issue_reporter, "capture_window_screenshot_png", return_value=b"FALLBACK") as m_cap:
                png_bytes = app._capture_game_screenshot_for_feedback()
                m_frame.assert_called_once_with()
                m_cap.assert_not_called()
                self.assertTrue(png_bytes.startswith(b"\x89PNG"))
                decoded = _PILImage.open(io.BytesIO(png_bytes))
                self.assertEqual(decoded.size, (1280, 720))

        with mock.patch.object(screen_capture, "capture_game_frame", return_value=None) as m_frame, \
                mock.patch.object(issue_reporter, "capture_window_screenshot_png", return_value=b"PNGDATA") as m_cap:
            self.assertEqual(app._capture_game_screenshot_for_feedback(), b"PNGDATA")
            m_frame.assert_called_once_with()
            m_cap.assert_called_once_with((10, 20, 1280, 720))

        with mock.patch.object(screen_capture, "capture_game_frame", side_effect=RuntimeError("printwindow err")), \
                mock.patch.object(issue_reporter, "capture_window_screenshot_png", return_value=b"FB2") as m_cap:
            self.assertEqual(app._capture_game_screenshot_for_feedback(), b"FB2")
            m_cap.assert_called_once_with((10, 20, 1280, 720))

        with mock.patch.object(screen_capture, "capture_game_frame", side_effect=RuntimeError("boom1")), \
                mock.patch.object(issue_reporter, "capture_window_screenshot_png", side_effect=RuntimeError("boom2")):
            self.assertEqual(app._capture_game_screenshot_for_feedback(), b"")

        # preview stub (_last_game_rect) 兼容性
        stub_hud = mock.MagicMock(spec=["_last_game_rect", "get_diagnostic_context"])
        stub_hud._last_game_rect = (0, 0, 1600, 900)
        stub_hud.get_diagnostic_context.return_value = {"active_view_mode": "hidden"}
        app.hud = stub_hud
        self.assertEqual(app._get_feedback_context()["game_rect"], (0, 0, 1600, 900))
        app.hud = hud_stub

        kwargs = app._build_feedback_dialog_kwargs()
        self.assertTrue(kwargs["is_dark"])
        self.assertIs(kwargs["apply_dark_titlebar_fn"], win_launcher.apply_win32_window_dark_titlebar)
        self.assertEqual(
            kwargs["mascot_info"],
            {"char_id": 1001, "name": "小星", "image_path": "/tmp/fake_mascot.png"},
        )
        self.assertEqual(kwargs["capture_game_screenshot_fn"], app._capture_game_screenshot_for_feedback)

        # 三大入口全部复用 _build_feedback_dialog_kwargs，策略反馈改为 advice + 空标题
        with mock.patch.object(issue_reporter, "open_feedback_dialog") as m_open:
            app._on_open_feedback()
            c1 = m_open.call_args.kwargs
            self.assertTrue(c1["is_dark"])
            self.assertEqual(c1["mascot_info"]["char_id"], 1001)
            self.assertIs(c1["apply_dark_titlebar_fn"], win_launcher.apply_win32_window_dark_titlebar)
            self.assertEqual(c1["capture_game_screenshot_fn"], app._capture_game_screenshot_for_feedback)

            app._on_open_strategy_feedback()
            c2 = m_open.call_args.kwargs
            self.assertEqual(c2["initial_category"], "advice")
            self.assertEqual(c2["initial_title"], "")
            self.assertIn("gacha_flow", c2["initial_description"])
            self.assertTrue(c2["is_dark"])
            self.assertEqual(c2["mascot_info"]["name"], "小星")

            app._on_report_active_runtime_error()
            c3 = m_open.call_args.kwargs
            self.assertEqual(c3["initial_category"], "crash")
            self.assertTrue(c3["is_dark"])
            self.assertEqual(c3["capture_game_screenshot_fn"], app._capture_game_screenshot_for_feedback)

        # 5) 真实 preview 控制台：底栏保留安静文字链「上手指南 · 反馈问题 · 支持作者」，设置页不重复且常态免滚
        self._ensure_tk_display_ready(self)
        with mock.patch.object(win_launcher, "is_christmas_festival_window", return_value=False):
            ui_app = win_launcher.LQSNCoachDesktopApp(preview_mode=True, theme_override="light")
        try:
            ui_app.root.withdraw()
            ui_app.root.update_idletasks()
            foot_texts = [
                str(getattr(w, "_text", ""))
                for w in ui_app._util_row.winfo_children()
                if isinstance(w, win_launcher._PillButton)
            ]
            self.assertIn("上手指南", foot_texts)
            self.assertIn("反馈问题", foot_texts)
            self.assertIn("支持作者", foot_texts)
            self.assertFalse(any("咖啡" in t or "检查更新" in t for t in foot_texts))
            self.assertIsNone(ui_app.btn_update)
            self.assertIsNone(ui_app.cb_profile)
            fb_btn = ui_app._btn_footer_feedback
            self.assertEqual(fb_btn._text, "反馈问题")
            self.assertEqual(fb_btn._bg, win_launcher.THEME_LIGHT["bg"])
            sp_btn = ui_app._btn_footer_sponsor
            self.assertEqual(sp_btn._bg, win_launcher.THEME_LIGHT["bg"])

            def _walk(w):
                yield w
                for ch in w.winfo_children():
                    yield from _walk(ch)

            all_texts = [str(getattr(w, "_text", "")) for w in _walk(ui_app.root) if isinstance(w, win_launcher._PillButton)]
            self.assertEqual(sum(1 for t in all_texts if "咖啡" in t or "支持作者" in t), 1)
            self.assertEqual(sum(1 for t in all_texts if t == "反馈问题"), 1)
            # 常态下（收起一次性「共建新赛季词典」轻说明卡后）「偏好与工具」一屏完整呈现，不再高于首屏高度导致出滚动条
            if ui_app._should_show_crowd_settings_guide_card():
                ui_app.hud_cfg["crowd_dict_settings_card_dismissed"] = True
                ui_app._sync_crowd_settings_guide_card_visibility()
                ui_app.root.update_idletasks()
            home_h = ui_app._tab_frames["home"].winfo_reqheight()
            settings_h = ui_app._tab_frames["settings"].winfo_reqheight()
            self.assertLessEqual(settings_h, home_h + 6)
            ui_app._apply_theme("dark")
            ui_app.root.update_idletasks()
            self.assertEqual(fb_btn._bg, win_launcher.THEME_DARK["bg"])
            self.assertEqual(sp_btn._bg, win_launcher.THEME_DARK["bg"])
        finally:
            try:
                ui_app._on_close(force_quit=True)
            except Exception:
                ui_app._closing = True
                try:
                    ui_app._cleanup_tk_resources()
                except Exception:
                    pass
            del ui_app
            import gc
            gc.collect()

    def test_tray_after_close_exits_mainloop_without_recursion_and_strips_custom_refs(self) -> None:
        """回归 #58：托盘退出经 root.after(0, _on_close) 销毁 Tk 时不得清空 root.tk 引发 RecursionError，同时仍剥离自定义引用防 Tcl_AsyncDelete。"""
        import tkinter as tk_mod
        from unittest import mock

        try:
            probe = tk_mod.Tk()
            probe.withdraw()
            probe.destroy()
        except Exception as exc:
            self.skipTest(f"当前测试环境无可用 Tk 显示器: {exc}")

        with mock.patch.object(win_launcher, "is_christmas_festival_window", return_value=False):
            ui_app = win_launcher.LQSNCoachDesktopApp(preview_mode=True, theme_override="light")
        orig_root = ui_app.root
        child_widget = ui_app._btn_footer_feedback
        callback_errors: list[tuple[object, object]] = []
        try:
            orig_root.withdraw()
            orig_root._custom_sentinel = object()
            child_widget._custom_sentinel = object()
            orig_root.report_callback_exception = lambda exc, val, tb: callback_errors.append((exc, val))

            # 复现 Windows 系统托盘右键退出路径：在主循环中通过 after(0) 触发 _on_close(force_quit=True)
            ui_app._dispatch_from_tray(lambda app=ui_app: app._on_close(force_quit=True))
            ui_app.run()

            self.assertEqual(callback_errors, [])
            self.assertTrue(ui_app._closing)
            self.assertIsNone(ui_app.root)
            self.assertIn("tk", orig_root.__dict__)
            self.assertIn("master", orig_root.__dict__)
            self.assertNotIn("_custom_sentinel", orig_root.__dict__)
            self.assertNotIn("_custom_sentinel", child_widget.__dict__)
            # 确认关闭后访问已释放 root 的未知属性只触发正常 AttributeError 而非 Tk.__getattr__ 无限递归
            with self.assertRaises(AttributeError):
                getattr(orig_root, "__nonexistent_attr_after_close__")
            # 关闭后再从托盘投递回调应安全忽略
            ui_app._dispatch_from_tray(lambda: None)
        finally:
            if getattr(ui_app, "root", None) is not None:
                try:
                    ui_app._on_close(force_quit=True)
                except Exception:
                    pass
            del orig_root
            del child_widget
            del ui_app
            import gc
            gc.collect()

    def test_open_dashboard_browser_fallback_probe_and_clipboard(self) -> None:
        """回归 #62：作战室打开须校验浏览器拉起结果、支持 Windows startfile 回退、探活重建并在失败时自动复制 URL 而非假报已打开。"""
        import threading
        from unittest import mock

        cls = win_launcher.LQSNCoachDesktopApp

        # 1) _open_url_in_browser：webbrowser 返回 False 时，Windows 下回退 os.startfile
        with (
            mock.patch.object(win_launcher.webbrowser, "open", return_value=False),
            mock.patch.object(win_launcher.sys, "platform", "win32"),
            mock.patch.object(win_launcher.os, "startfile", create=True) as m_startfile,
        ):
            ok, method = cls._open_url_in_browser("http://127.0.0.1:8765")
            self.assertTrue(ok)
            self.assertEqual(method, "startfile")
            m_startfile.assert_called_once_with("http://127.0.0.1:8765")

        # 2) _open_url_in_browser：非 Windows 且 webbrowser 返回 False 时诚实返回失败
        with (
            mock.patch.object(win_launcher.webbrowser, "open", return_value=False),
            mock.patch.object(win_launcher.sys, "platform", "linux"),
        ):
            ok, err = cls._open_url_in_browser("http://127.0.0.1:8765")
            self.assertFalse(ok)
            self.assertIn("False", err)

        # 3) _on_open_dashboard：拉起失败时不假报“已在浏览器打开”，而是复制地址并弹窗提示
        app = object.__new__(cls)
        app._preview_mode = False
        app._dashboard_lock = threading.Lock()
        app._dashboard_srv = object()
        app._dashboard_url = "http://127.0.0.1:8769"
        app.var_scan_status = _DummyVar("")
        app.root = mock.MagicMock()
        app._logged_runtime_errors = set()
        recorded_errs: list[tuple[str, Exception]] = []
        app._record_runtime_error = lambda ctx, exc: recorded_errs.append((ctx, exc))

        with (
            mock.patch.object(cls, "_probe_local_http_url", return_value=True),
            mock.patch.object(cls, "_open_url_in_browser", return_value=(False, "no browser")),
            mock.patch.object(win_launcher.messagebox, "showwarning") as m_warn,
        ):
            app._on_open_dashboard()
            status_txt = app.var_scan_status.get()
            self.assertNotIn("已在浏览器打开", status_txt)
            self.assertIn("http://127.0.0.1:8769", status_txt)
            app.root.clipboard_append.assert_called_once_with("http://127.0.0.1:8769")
            m_warn.assert_called_once()
            self.assertEqual(len(recorded_errs), 1)

        # 4) _on_open_dashboard：成功时也在状态栏展示可点击复制的实际地址，且点击即可复制
        app.root.reset_mock()
        with (
            mock.patch.object(cls, "_probe_local_http_url", return_value=True),
            mock.patch.object(cls, "_open_url_in_browser", return_value=(True, "webbrowser")),
        ):
            app._on_open_dashboard()
            self.assertIn("http://127.0.0.1:8769", app.var_scan_status.get())
            app._on_click_scan_status()
            app.root.clipboard_append.assert_called_once_with("http://127.0.0.1:8769")
            self.assertIn("已复制作战室地址", app.var_scan_status.get())
            # 未缓存 _dashboard_url 时也能经正则从状态栏文案提取 URL 并复制
            app.root.reset_mock()
            app._dashboard_url = ""
            app.var_scan_status.set("已复用本地作战室（点此复制地址）：http://127.0.0.1:8765")
            app._on_click_scan_status()
            app.root.clipboard_append.assert_called_once_with("http://127.0.0.1:8765")
            app._dashboard_url = "http://127.0.0.1:8769"

        # 5) _ensure_dashboard_server：旧服务线程已死时自动销毁重建
        dead_srv = mock.MagicMock()
        dead_thread = mock.MagicMock()
        dead_thread.is_alive.return_value = False
        dead_srv._serve_thread = dead_thread
        new_srv = mock.MagicMock()
        new_eng = mock.MagicMock()
        new_mon = mock.MagicMock()
        app._dashboard_srv = dead_srv
        app._dashboard_monitor = mock.MagicMock()
        app.log_dir = ""
        app.docs_dir = ""
        app.strategy_name = "default"
        with mock.patch.object(
            win_launcher.dashboard_server,
            "start_background_server",
            return_value=(new_srv, "http://127.0.0.1:8770", new_eng, new_mon),
        ) as m_start:
            got_url = app._ensure_dashboard_server()
            self.assertEqual(got_url, "http://127.0.0.1:8770")
            m_start.assert_called_once()
            dead_srv.shutdown.assert_called_once()
            dead_srv.server_close.assert_called_once()

    def test_dashboard_server_stderr_none_and_win_reuse_guard(self) -> None:
        """回归 #62：PyInstaller console=False 下 sys.stderr 为 None 时 4xx/5xx 日志不抛 AttributeError，且 Windows 禁用 SO_REUSEADDR。"""
        from unittest import mock
        import dashboard_server

        self.assertEqual(
            dashboard_server.DashboardHTTPServer.allow_reuse_address,
            (sys.platform != "win32"),
        )
        handler_cls = dashboard_server.make_handler(mock.MagicMock(), mock.MagicMock())
        h = object.__new__(handler_cls)
        h.address_string = lambda: "127.0.0.1"
        with mock.patch.object(dashboard_server.sys, "stderr", None):
            h.log_message('"%s" %s %s', "GET /missing HTTP/1.1", "404", "-")


if __name__ == "__main__":
    unittest.main()
