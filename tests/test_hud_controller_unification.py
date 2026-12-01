#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_hud_controller_unification.py — 第 3 刀 platform_compat 纯净化、双端 HUD 合一与节流错误日志单测
"""

from __future__ import annotations

import ast
import json
import os
import sys
import tempfile
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT_DIR, os.path.join(ROOT_DIR, "src")):
    if p not in sys.path:
        sys.path.insert(0, p)

import hud_controller_base
import live_coach
import platform_compat as pc
import storage_io
import win_floating_hud


class TestHudControllerUnification(unittest.TestCase):
    def test_platform_compat_zero_business_imports_and_lazy_shim(self):
        manifest_path = os.path.join(ROOT_DIR, "packaging", "release_manifest.json")
        with open(manifest_path, "r", encoding="utf-8") as f:
            manifest = json.load(f)
        other_public_mods = {
            os.path.splitext(os.path.basename(rel))[0]
            for rel in manifest["public_src_files"]
            if rel != "src/platform_compat.py"
        }

        pc_path = os.path.join(ROOT_DIR, "src", "platform_compat.py")
        with open(pc_path, "r", encoding="utf-8") as f:
            tree = ast.parse(f.read(), "src/platform_compat.py")

        # 仅排除模块级 __getattr__ 惰性兼容 shim
        skip_nodes: set[int] = set()
        for stmt in tree.body:
            if isinstance(stmt, ast.FunctionDef) and stmt.name == "__getattr__":
                for sub in ast.walk(stmt):
                    skip_nodes.add(id(sub))

        leaked: list[str] = []
        for node in ast.walk(tree):
            if id(node) in skip_nodes:
                continue
            if isinstance(node, ast.Import):
                for alias in node.names:
                    m0 = alias.name.split(".")[0]
                    if m0 in other_public_mods:
                        leaked.append(f"L{node.lineno}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                m0 = node.module.split(".")[0]
                if m0 in other_public_mods:
                    leaked.append(f"L{node.lineno}: from {node.module} import ...")
                elif m0 == "src":
                    for alias in node.names:
                        if alias.name in other_public_mods:
                            leaked.append(f"L{node.lineno}: from src import {alias.name}")

        self.assertEqual(leaked, [], f"platform_compat.py 不应导入业务模块: {leaked}")

        # 验证惰性兼容导入仍可用
        from platform_compat import WindowsFloatingHUD as LazyWinHUD

        self.assertIs(LazyWinHUD, win_floating_hud.WindowsFloatingHUD)
        with self.assertRaises(AttributeError):
            _ = pc.__getattr__("NonExistentSymbol123")

    def test_dual_hud_inherit_hud_controller_base(self):
        base_cls = hud_controller_base.HUDControllerBase
        win_cls = win_floating_hud.WindowsFloatingHUD
        gtk_cls = live_coach.FloatingHUD

        self.assertTrue(issubclass(win_cls, base_cls))
        self.assertTrue(issubclass(gtk_cls, base_cls))

        pure_inherited_methods = (
            "render_turn",
            "render_weekend_advice",
            "render_story_choice",
            "render_note_selection",
            "refresh_scene_overlay",
            "_build_badges_for_mode",
            "_build_weekday_trough_line",
            "_sync_live_scan_overlay",
            "_resolve_effective_view_mode",
            "_trigger_predictive_ycjm02",
            "_trigger_predictive_train_back",
            "_rec_enabled",
            "_uses_bottom_trough",
            "_format_hud_tag_spans",
        )
        for name in ("render_skill_choice", "set_hud_config"):
            self.assertIn(name, base_cls.__dict__, f"基类缺少共享方法: {name}")
        for name in pure_inherited_methods:
            self.assertIn(name, base_cls.__dict__, f"基类缺少共享方法: {name}")
            self.assertNotIn(name, win_cls.__dict__, f"WindowsFloatingHUD 不应重复定义 {name}")
            self.assertNotIn(name, gtk_cls.__dict__, f"FloatingHUD 不应重复定义 {name}")

        # 轻量化验证基类公共方法在平台无关实例上的行为
        class _DummyController(base_cls):
            def __init__(self):
                self._init_controller_base(
                    hud_config={"diegetic_mode": True, "recommendations": {"train": True, "shop": False}}
                )
                self.applied = []

            def _apply_current_markup(self, sync_badges=None):
                self.applied.append(sync_badges)

            def hide_all_badges(self):
                pass

            def sync_position_and_raise(self, force=False, sync_badges=None):
                pass

        ctrl = _DummyController()
        self.assertTrue(ctrl._rec_enabled("train"))
        self.assertFalse(ctrl._rec_enabled("shop"))
        self.assertFalse(ctrl._uses_bottom_trough())
        ctrl._active_view_mode = "skill_choice"
        self.assertTrue(ctrl._uses_bottom_trough())
        span_txt = ctrl._format_hud_tag_spans(["🔥哨冲(2)"])
        self.assertIn("哨冲", span_txt)
        ctrl.set_hud_config({"diegetic_mode": False, "recommendations": {"train": False}})
        self.assertFalse(ctrl._rec_enabled("train"))
        self.assertEqual(ctrl.applied, [None])

    def test_log_throttled_error_writes_and_throttles(self):
        storage_io.reset_error_log_throttle()
        with tempfile.TemporaryDirectory() as td:
            log_path = os.path.join(td, "runtime_error.log")
            wrote1 = storage_io.log_throttled_error(
                "unit.scope",
                ValueError("sample boom"),
                cooldown_sec=60.0,
                context="step=1",
                log_path=log_path,
            )
            wrote2 = storage_io.log_throttled_error(
                "unit.scope",
                ValueError("sample boom"),
                cooldown_sec=60.0,
                context="step=2",
                log_path=log_path,
            )
            wrote3 = storage_io.log_throttled_error(
                "unit.other",
                ValueError("sample boom"),
                cooldown_sec=60.0,
                log_path=log_path,
            )
            self.assertTrue(wrote1)
            self.assertFalse(wrote2)
            self.assertTrue(wrote3)

            with open(log_path, "r", encoding="utf-8") as f:
                lines = [ln.strip() for ln in f.readlines() if ln.strip()]
            self.assertEqual(len(lines), 2)
            self.assertIn("[unit.scope] ValueError: sample boom | step=1", lines[0])
            self.assertIn("[unit.other] ValueError: sample boom", lines[1])

            # 超过 max_bytes 时自动截尾保留最新记录且不抛错
            storage_io.reset_error_log_throttle()
            for idx in range(12):
                storage_io.log_throttled_error(
                    f"unit.trim.{idx}",
                    RuntimeError("x" * 60),
                    cooldown_sec=0.0,
                    log_path=log_path,
                    max_bytes=220,
                )
            self.assertLessEqual(os.path.getsize(log_path), 400)
        storage_io.reset_error_log_throttle()


if __name__ == "__main__":
    unittest.main()
