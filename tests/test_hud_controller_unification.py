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
import time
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
        def _rel_to_mod(rel: str) -> str:
            norm = rel.replace("\\", "/")
            if not (norm.startswith("src/") and norm.endswith(".py")):
                return ""
            sub = norm[4:-3]
            if sub.endswith("/__init__"):
                sub = sub[:-9]
            return "" if sub == "__init__" else sub.replace("/", ".")

        other_public_mods = {
            m
            for rel in manifest["public_src_files"]
            if rel != "src/platform_compat.py"
            for m in (_rel_to_mod(rel),)
            if m
        }
        other_public_top_pkgs = {m.split(".")[0] for m in other_public_mods}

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
                    norm = alias.name[4:] if alias.name.startswith("src.") else alias.name
                    m0 = norm.split(".")[0]
                    if norm in other_public_mods or m0 in other_public_top_pkgs:
                        leaked.append(f"L{node.lineno}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                if node.module == "src":
                    for alias in node.names:
                        if alias.name in other_public_mods or alias.name in other_public_top_pkgs:
                            leaked.append(f"L{node.lineno}: from src import {alias.name}")
                else:
                    norm = node.module[4:] if node.module.startswith("src.") else node.module
                    m0 = norm.split(".")[0]
                    if norm in other_public_mods or m0 in other_public_top_pkgs:
                        leaked.append(f"L{node.lineno}: from {node.module} import ...")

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

    def test_story_leave_state2_no_transient_show_bounce(self):
        """离开状态: 2 后保持 hidden 至下一进入状态接管，杜绝剧情→过场瞬间闪出假 ycjm01。"""
        st = live_coach.make_initial_state()
        st["ycjm_scene"] = "ycjm01"
        st["round_type"] = 1
        st["edu_state_id"] = 2
        st["active_ui_views"].add("ui.view.story.story_view")
        self.assertEqual(live_coach.compute_active_hud_view_mode(st), "hidden")

        # 离开状态: 2 清除 story_view 与 in_story_choice，但保留 edu_state_id=2 等待紧随的 进入状态: 4/7/111/1
        ev_lv = live_coach.update_ui_state_from_line(
            st,
            "[12-02 02:31:31]:[INFO][EDU_MODEL]_SwitchState 离开状态:    2\n",
        )
        self.assertEqual(st["edu_state_id"], 2)
        self.assertEqual(ev_lv["mode"], "hidden")
        self.assertEqual(live_coach.compute_active_hud_view_mode(st), "hidden")

        # 紧随进入过渡态 111 仍保持 hidden
        ev_111 = live_coach.update_ui_state_from_line(
            st,
            "[12-02 02:31:31]:[INFO][EDU_MODEL]_SwitchState 进入状态:    111\n",
        )
        self.assertEqual(ev_111["mode"], "hidden")

        # 正式进入待命态 1 后才单调切为 ycjm01
        ev_1 = live_coach.update_ui_state_from_line(
            st,
            "[12-02 02:31:31]:[INFO][EDU_MODEL]_SwitchState 进入状态:    1    {\n",
        )
        self.assertEqual(ev_1["mode"], "ycjm01")

        # 兜底：若极端日志缺失 进入状态: 1 而直接 SetActiveScene ycjm02，也能自动脱困恢复 ycjm02
        st["edu_state_id"] = 2
        ev_fb = live_coach.update_ui_state_from_line(
            st,
            "[12-02 02:31:33]:[INFO][SceneMgr]SetActiveScene:    育成二级界面场景    ycjm02_001_Pack\n",
        )
        self.assertEqual(st["edu_state_id"], 1)
        self.assertEqual(ev_fb["mode"], "ycjm02")

    def test_linux_hud_deferred_hide_debounce_and_config_suppression(self):
        """验证 80ms 延迟隐藏防抖：短暂 SHOW->HIDDEN->SHOW 取消隐藏不甩屏外；持久 hidden 到时才隐藏，且区分配置抑制。"""
        hud = object.__new__(live_coach.FloatingHUD)
        hud._init_controller_base(
            hud_config={"diegetic_mode": True, "recommendations": {"train": True, "story": False}}
        )
        hud._pending_hide_src_id = None
        hud.diegetic_mode = True
        hud.trough_markup = ""

        scheduled: list[tuple[int, int, object]] = []
        cancelled: list[int] = []
        hidden_calls: list[bool] = []
        badge_hides: list[int] = []

        def _sched(delay_ms, cb):
            tid = len(scheduled) + 1
            scheduled.append((tid, delay_ms, cb))
            return tid

        hud._schedule_timer_ms = _sched
        hud._cancel_timer = lambda tid: cancelled.append(tid)
        hud._set_scene_hidden = lambda h, refresh_markup=True: (
            setattr(hud, "_scene_hidden", bool(h)),
            hidden_calls.append(bool(h)),
        )
        hud.hide_all_badges = lambda: badge_hides.append(1)
        hud._set_header_avatar_by_char = lambda _cid: None
        hud._apply_current_markup = lambda sync_badges=False: None
        hud._apply_badge_specs = lambda _specs: None

        # 1. 瞬态 hidden -> 80ms 内立刻恢复 SHOW：隐藏定时器被取消，0 次执行 _set_scene_hidden(True)
        hud._active_view_mode = "hidden"
        hud._scene_suppressed_by_config = False
        hud._on_scene_hidden()
        self.assertEqual(len(scheduled), 1)
        self.assertEqual(scheduled[0][1], live_coach.FloatingHUD.HIDE_DEBOUNCE_MS)
        self.assertFalse(hud._scene_hidden)
        self.assertEqual(hidden_calls, [])

        hud._active_view_mode = "ycjm01"
        hud._on_scene_badges_ready("ycjm01", {"round": 22}, [{"left": "L", "right": "R"}], "22训｜ok")
        self.assertEqual(cancelled, [1])
        self.assertIsNone(hud._pending_hide_src_id)
        self.assertNotIn(True, hidden_calls)

        # 2. 持久 hidden 到时触发 _commit_deferred_hide 才真正执行 _set_scene_hidden(True)
        hud._active_view_mode = "hidden"
        hud._scene_suppressed_by_config = False
        hud._on_scene_hidden()
        self.assertEqual(len(scheduled), 2)
        cb_hide = scheduled[1][2]
        cb_hide()
        self.assertTrue(hud._scene_hidden)
        self.assertIn(True, hidden_calls)

        # 3. story 推荐关闭时进入 story_choice，refresh_scene_overlay 应标记 _scene_suppressed_by_config=True
        st_story = live_coach.make_initial_state()
        st_story["ycjm_scene"] = "ycjm01"
        st_story["in_story_choice"] = True
        st_story["active_ui_views"].add("ui.view.story.story_view")
        hud._compute_view_mode_fn = live_coach.compute_active_hud_view_mode
        hud.refresh_scene_overlay(st_story)
        self.assertEqual(hud._active_view_mode, "story_choice")
        self.assertTrue(hud._scene_suppressed_by_config)

    def test_windows_hud_deferred_hide_debounce_and_config_suppression(self):
        """验证 WindowsFloatingHUD 同样具备 80ms 延迟隐藏防抖、配置抑制与退出清理。"""
        hud = object.__new__(win_floating_hud.WindowsFloatingHUD)
        hud._init_controller_base(
            hud_config={"diegetic_mode": True, "recommendations": {"train": True, "story": False, "note": False}}
        )
        hud._pending_hide_job = None
        hud.diegetic_mode = True
        hud.pil_available = True
        hud.trough_markup = ""
        hud.last_game_rect = None
        hud._prewarm_job = None

        scheduled: list[tuple[int, int, object]] = []
        cancelled: list[int] = []
        badge_hides: list[int] = []
        sync_calls: list[bool] = []

        def _sched(delay_ms, cb):
            tid = len(scheduled) + 1
            scheduled.append((tid, delay_ms, cb))
            return tid

        hud._schedule_timer_ms = _sched
        hud._cancel_timer = lambda tid: cancelled.append(tid)
        hud.hide_all_badges = lambda: badge_hides.append(1)
        hud.sync_position_and_raise = lambda force=False, sync_badges=None: sync_calls.append(bool(force))
        hud._apply_current_markup = lambda sync_badges=True: None
        hud._schedule_prewarm_ycjm02 = lambda _state: None

        # 1. 瞬态 hidden -> 80ms 内回到 ycjm01，不触发隐藏且取消定时器
        hud._active_view_mode = "hidden"
        hud._scene_suppressed_by_config = False
        hud._on_scene_hidden()
        self.assertEqual(len(scheduled), 1)
        self.assertEqual(scheduled[0][1], win_floating_hud.WindowsFloatingHUD.HIDE_DEBOUNCE_MS)
        self.assertFalse(hud._scene_hidden)
        self.assertEqual(sync_calls, [])

        hud._active_view_mode = "ycjm01"
        hud._on_scene_badges_ready("ycjm01", {"round": 10}, [{"left": "L", "right": "R"}], "10训｜ok")
        self.assertEqual(cancelled, [1])
        self.assertIsNone(hud._pending_hide_job)
        self.assertFalse(hud._scene_hidden)

        # 2. 持久 hidden 到时后真正隐藏并同步窗口状态
        hud._active_view_mode = "hidden"
        hud._on_scene_hidden()
        self.assertEqual(len(scheduled), 2)
        scheduled[1][2]()
        self.assertTrue(hud._scene_hidden)
        self.assertTrue(bool(badge_hides))
        self.assertEqual(sync_calls, [True])

        # 3. 选人推荐关闭时进入 initactor 走配置抑制，触发延迟隐藏
        hud._scene_hidden = False
        hud._active_view_mode = "initactor"
        hud._scene_suppressed_by_config = True
        hud._on_scene_initactor(False)
        self.assertEqual(len(scheduled), 3)
        scheduled[2][2]()
        self.assertTrue(hud._scene_hidden)

    def test_partial_log_line_stitching_linux_and_mirror(self):
        """回归测试：4KB/8KB 刷盘在 CloseUIView / _SwitchState 行中截断时，双端均能完整拼齐不漏匹配。"""
        import edu_state_machine as esm
        import linux_diegetic_hud as ldh
        import log_mirror

        with tempfile.TemporaryDirectory() as tmpdir:
            log_file = os.path.join(tmpdir, "12_02___22_00_00___log.txt")
            # 构造启动瞬间恰好在 CloseUIView slot_machine_view 中间截断的日志
            part1 = (
                "[12-02 22:19:21]:[INFO][EDU_MODEL]_SwitchState 进入状态:    21    {}\n"
                "[12-02 22:19:21]:[INFO] [ @ui_mgr.lua:763 ][UIManager] <color=cyan>OpenUIView</color>    1    true    ui.view.education.slot_machine_view\n"
                "[12-02 22:19:22]:[INFO] [ @ui_mgr.lua:1354 ][UIManager] <color=cyan>CloseUIView</color>    2    ui.view.education.slot_mach"
            )
            part2 = (
                "ine_view    PopUpRoot    0    UI_Panel_Education_Slot.prefab\n"
                "[12-02 22:19:34]:[INFO][E"
            )
            part3 = (
                "DU_MODEL]_SwitchState 进入状态:    1    {}\n"
                "[12-02 22:19:34]:[INFO] [ @ui_mgr.lua:763 ][UIManager] <color=cyan>OpenUIView</color>    3    true    ui.view.education.education_train_view_v3\n"
                "[12-02 22:19:39]:[INFO][SceneMgr]SetActiveScene:    育成二级界面场景    ycjm02_001_Pack\n"
            )
            with open(log_file, "w", encoding="utf-8") as wf:
                wf.write(part1)

            # 1) 验证 Linux 端 split_trailing_partial_line + read_complete_log_lines
            state = esm.make_initial_state()
            with open(log_file, "r", encoding="utf-8") as rf:
                head_txt, carry = ldh.split_trailing_partial_line(rf.read())
                self.assertIn("slot_mach", carry)
                esm.replay_ui_state_from_text(state, head_txt)
                self.assertEqual(esm.compute_active_hud_view_mode(state), "hidden")

                with open(log_file, "a", encoding="utf-8") as af:
                    af.write(part2)
                lines2, carry = ldh.read_complete_log_lines(rf, carry)
                self.assertEqual(len(lines2), 1)
                self.assertIn("slot_machine_view", lines2[0])
                self.assertEqual(carry, "[12-02 22:19:34]:[INFO][E")
                for ln in lines2:
                    esm.update_ui_state_from_line(state, ln)
                self.assertNotIn("ui.view.education.slot_machine_view", state["active_ui_views"])

                with open(log_file, "a", encoding="utf-8") as af:
                    af.write(part3)
                lines3, carry = ldh.read_complete_log_lines(rf, carry)
                self.assertEqual(carry, "")
                self.assertEqual(len(lines3), 3)
                for ln in lines3:
                    esm.update_ui_state_from_line(state, ln)
                self.assertEqual(state["edu_state_id"], 1)
                self.assertEqual(esm.compute_active_hud_view_mode(state), "ycjm02")

            # 2) 验证 Windows 端 LiveLogMirror 在 attach_latest() 撞上半截行 + poll() 拼齐后同样 0 漏行
            log_file_w = os.path.join(tmpdir, "12_02___22_05_00___log.txt")
            with open(log_file_w, "w", encoding="utf-8") as wf:
                wf.write(part1)
            mirror = log_mirror.LiveLogMirror(log_dir=tmpdir)
            try:
                self.assertTrue(mirror.attach_latest())
                self.assertEqual(esm.compute_active_hud_view_mode(mirror.state), "hidden")
                with open(log_file_w, "a", encoding="utf-8") as af:
                    af.write(part2)
                mirror.poll()
                self.assertNotIn("ui.view.education.slot_machine_view", mirror.state["active_ui_views"])
                with open(log_file_w, "a", encoding="utf-8") as af:
                    af.write(part3)
                mirror.poll()
                self.assertEqual(mirror.state["edu_state_id"], 1)
                self.assertEqual(esm.compute_active_hud_view_mode(mirror.state), "ycjm02")
            finally:
                mirror.close()

    def test_utf8_multibyte_split_across_eof_never_drops_edu_model_blocks(self):
        """回归测试：Unity 分块刷盘把 3 字节 UTF-8 汉字（更新育成数据）或 CRLF 劈在 EOF 处时，双端均 0 丢字 0 漏块。"""
        import edu_state_machine as esm
        import linux_diegetic_hud as ldh
        import log_mirror

        weekend_pool_block = (
            "[12-15 23:17:56]:[INFO][EDU_MODEL] 更新育成数据    {\r\n"
            "  edu_mini_game_data = {\r\n"
            "    edu_mini_games_state_data = {\r\n"
            "      games_list = { {\r\n"
            "          game_cfg_id = 34,\r\n"
            "          price = { {key = 1,value = 60} },\r\n"
            "          teammate_data_list = {}\r\n"
            "        }, {\r\n"
            "          game_cfg_id = 21,\r\n"
            "          price = { {key = 1,value = 100} },\r\n"
            "          teammate_data_list = {}\r\n"
            "        } },\r\n"
            "      mini_game_params = {}\r\n"
            "    }\r\n"
            "  },\r\n"
            "  edu_team_building_data = {\r\n"
            "    edu_team_building_state_data = {\r\n"
            "      team_building_list = { {\r\n"
            "          price = { {key = 1,value = 50} },\r\n"
            "          team_building_cfg_id = 17,\r\n"
            "          teammate_data_list = {}\r\n"
            "        } },\r\n"
            "      team_building_refresh_cnt = 0\r\n"
            "    }\r\n"
            "  }\r\n"
            "}\r\n"
        ).encode("utf-8")

        # 刻意在 '更'(3字节) 第1字节后、'育'(3字节) 第2字节后，以及 CRLF 的 '\r' 和 '\n' 之间切分
        pos_geng = weekend_pool_block.index("更".encode("utf-8")) + 1
        pos_yu = weekend_pool_block.index("育".encode("utf-8")) + 2
        pos_cr = weekend_pool_block.index(b"\r\n") + 1
        chunks = [
            b"[12-15 23:17:55]:[INFO][EDU_MODEL] \xe6\x9b\xb4\xe6\x96\xb0\xe8\x82\xb2\xe6\x88\x90\xe6\x95\xb0\xe6\x8d\xae    {round_type = 2}\r\n"
            + weekend_pool_block[:pos_geng],
            weekend_pool_block[pos_geng:pos_yu],
            weekend_pool_block[pos_yu:pos_cr],
            weekend_pool_block[pos_cr:],
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            # 1) Linux 二进制模式：split_trailing_partial_line + read_complete_log_lines
            log_linux = os.path.join(tmpdir, "12_15___23_17_55___linux.txt")
            with open(log_linux, "wb") as wf:
                wf.write(chunks[0])

            state = esm.make_initial_state()
            buf = ""
            with open(log_linux, "rb") as rf:
                head_txt, carry = ldh.split_trailing_partial_line(rf.read())
                self.assertIsInstance(carry, bytes)
                for line in head_txt.splitlines(True):
                    if "[EDU_MODEL] 更新育成数据" in line:
                        buf = line
                    elif buf:
                        buf += line
                    tok = ldh.extract_complete_edu_model_token(buf, line) if buf else None
                    if tok:
                        buf = ""
                        esm.update_state_from_token(state, tok)
                self.assertEqual(state["round_type"], 2)
                self.assertEqual(state["minigame_list"], [])

                for ch in chunks[1:]:
                    with open(log_linux, "ab") as af:
                        af.write(ch)
                    lines, carry = ldh.read_complete_log_lines(rf, carry)
                    for line in lines:
                        self.assertFalse(line.endswith("\r\n"))
                        if "[EDU_MODEL] 更新育成数据" in line:
                            buf = line
                        elif buf:
                            buf += line
                        tok = ldh.extract_complete_edu_model_token(buf, line) if buf else None
                        if tok:
                            buf = ""
                            esm.update_state_from_token(state, tok)

            self.assertEqual(carry, b"")
            self.assertEqual([m["game_id"] for m in state["minigame_list"]], [34, 21])
            self.assertEqual([g["cfg_id"] for g in state["gashapon_list"]], [17])

            # 2) Windows / 作战室 LiveLogMirror：attach_latest() + poll()
            win_dir = os.path.join(tmpdir, "win")
            os.makedirs(win_dir, exist_ok=True)
            log_win = os.path.join(win_dir, "12_15___23_17_55___win.txt")
            with open(log_win, "wb") as wf:
                wf.write(chunks[0])

            with log_mirror.LiveLogMirror(log_dir=win_dir, dir_scan_interval=30.0) as mirror:
                self.assertTrue(mirror.attach_latest())
                self.assertEqual(mirror.state["round_type"], 2)
                self.assertEqual(mirror.state["minigame_list"], [])
                for ch in chunks[1:]:
                    with open(log_win, "ab") as af:
                        af.write(ch)
                    mirror.poll()
                self.assertEqual(mirror._partial_line, b"")
                self.assertEqual([m["game_id"] for m in mirror.state["minigame_list"]], [34, 21])
                self.assertEqual([g["cfg_id"] for g in mirror.state["gashapon_list"]], [17])

    def test_hydrate_startup_state_exposes_pre_edu_fields_without_name_error(self):
        """回归测试：hydrate_startup_state 透传 in_pre_edu/pre_edu_cid，且 watch_live 不再引用未定义的 last_pre_edu_pos。"""
        import inspect
        import edu_state_machine as esm
        import linux_diegetic_hud as ldh

        st_pre = esm.make_initial_state()
        tail_pre = (
            "[12-15 22:35:01]:[INFO] request_call:    education.cs_edu_initactor_record    {initactor_cfg_id = 1020}\n"
        )
        ctx_pre = ldh.hydrate_startup_state(st_pre, [], tail_pre)
        self.assertTrue(ctx_pre.get("in_pre_edu"))
        self.assertEqual(ctx_pre.get("pre_edu_cid"), 1020)

        st_run = esm.make_initial_state()
        tail_run = tail_pre + "[12-15 22:35:10]:[INFO] request_call:    education.cs_start_education    {}\n"
        ctx_run = ldh.hydrate_startup_state(st_run, [], tail_run)
        self.assertFalse(ctx_run.get("in_pre_edu"))
        self.assertIsNone(ctx_run.get("pre_edu_cid"))

        src_watch = inspect.getsource(ldh.watch_live)
        self.assertNotIn("last_pre_edu_pos", src_watch)

    def test_stale_slot_machine_view_auto_heals_and_state24_stays_hidden(self):
        """回归测试：残留 slot_machine_view 在回到主界面时自动清理绝不永久锁死；state=24 炒股期间零假闪。"""
        import edu_state_machine as esm

        # 1. 所有非加载类的遮挡视图均须覆盖在自愈清理表内
        non_loading_occluding = set(esm.OCCLUDING_UI_VIEW_SUFFIXES) - {
            "edu_train_loading_view",
            "common_loading_view",
        }
        self.assertTrue(
            non_loading_occluding.issubset(set(esm.STALE_MODAL_CLEANUP_SUFFIXES)),
            f"存在未纳入自愈清理表的强遮挡弹窗: {non_loading_occluding - set(esm.STALE_MODAL_CLEANUP_SUFFIXES)}",
        )

        # 2. 即使 slot_machine_view 未收到 CloseUIView，回到 state=1 / ycjm01 / ycjm02 也能自愈显形
        for trigger_line, expected_mode in (
            ("[12-02 22:19:34]:[INFO][EDU_MODEL]_SwitchState 进入状态:    1    {}\n", "ycjm01"),
            ("[12-02 22:19:34]:[INFO][SceneMgr]SetActiveScene:    育成一级界面场景    ycjm01_001_Pack\n", "ycjm01"),
            ("[12-02 22:19:39]:[INFO][SceneMgr]SetActiveScene:    育成二级界面场景    ycjm02_001_Pack\n", "ycjm02"),
        ):
            st = esm.make_initial_state()
            st["ycjm_scene"] = "ycjm01"
            st["edu_state_id"] = 1 if "SetActiveScene" in trigger_line else 21
            st["active_ui_views"].add("ui.view.education.slot_machine_view")
            self.assertEqual(esm.compute_active_hud_view_mode(st), "hidden")
            esm.update_ui_state_from_line(st, trigger_line)
            self.assertNotIn("ui.view.education.slot_machine_view", st["active_ui_views"])
            self.assertEqual(esm.compute_active_hud_view_mode(st), expected_mode)

        # 3. 经理炒股小玩法 (edu_state_id == 24) 期间反复开关 story_view / effect_animation_popup_view 全程保持 hidden
        st24 = esm.make_initial_state()
        st24["ycjm_scene"] = "ycjm01"
        for ln in (
            "[12-02 22:18:15]:[INFO][EDU_MODEL]_SwitchState 进入状态:    24    {\n",
            "[12-02 22:18:15]:[INFO] [ @ui_mgr.lua:763 ][UIManager] <color=cyan>OpenUIView</color>    1    true    ui.view.story.story_end_transition_view\n",
            "[12-02 22:18:16]:[INFO] [ @ui_mgr.lua:1354 ][UIManager] <color=cyan>CloseUIView</color>    2    ui.view.story.story_end_transition_view    TopRoot    2    p\n",
            "[12-02 22:18:46]:[INFO] [ @ui_mgr.lua:1354 ][UIManager] <color=cyan>CloseUIView</color>    3    ui.view.story.story_view    NormalRoot    0    p\n",
            "[12-02 22:18:47]:[INFO] [ @ui_mgr.lua:1354 ][UIManager] <color=cyan>CloseUIView</color>    4    ui.view.education.effect_animation_popup_view    TipsRoot    3    p\n",
        ):
            esm.update_ui_state_from_line(st24, ln)
            self.assertEqual(esm.compute_active_hud_view_mode(st24), "hidden")

    def test_linux_hud_diegetic_mode_hot_reload_via_set_hud_config(self):
        """验证 Linux FloatingHUD 收到配置热更新时，diegetic_mode 可实时切换并清理角标与缓存几何。"""
        hud = object.__new__(live_coach.FloatingHUD)
        hud._init_controller_base(
            hud_config={"diegetic_mode": True, "recommendations": {"train": True}}
        )
        hud.diegetic_mode = True
        hud.collapsed = True
        hud._last_sync_geo = (10, 20, 300, 40)
        badge_hides: list[int] = []
        apply_calls: list[int] = []
        draw_calls: list[int] = []

        class _FakeWin:
            def queue_draw(self):
                draw_calls.append(1)

        hud.win = _FakeWin()
        hud.hide_all_badges = lambda: badge_hides.append(1)
        hud._apply_current_markup = lambda sync_badges=None: apply_calls.append(1)

        hud.set_hud_config({"diegetic_mode": False, "recommendations": {"train": True}})
        self.assertFalse(hud.diegetic_mode)
        self.assertFalse(hud.collapsed)
        self.assertIsNone(hud._last_sync_geo)
        self.assertEqual(badge_hides, [1])
        self.assertEqual(draw_calls, [1])
        self.assertEqual(apply_calls, [1])

        hud.set_hud_config({"diegetic_mode": True, "recommendations": {"train": True}})
        self.assertTrue(hud.diegetic_mode)
        self.assertEqual(len(draw_calls), 2)

    def test_cli_style_skill_mode_and_interactive_menu(self):
        """验证 style/skill 短命令与交互式数字设置面板可热写配置且安全兜底。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "hud_config.json")
            orig_file = live_coach.HUD_CONFIG_FILE
            live_coach.HUD_CONFIG_FILE = cfg_path
            try:
                # 1. style 翻转与指定
                self.assertEqual(live_coach.apply_hud_style_cli_action(["卡片"]), 0)
                self.assertFalse(live_coach.load_hud_config()["diegetic_mode"])
                self.assertEqual(live_coach.apply_hud_style_cli_action([]), 0)
                self.assertTrue(live_coach.load_hud_config()["diegetic_mode"])
                self.assertEqual(live_coach.apply_hud_style_cli_action(["bad_style"]), 1)

                # 2. skill_mode 翻转与指定
                self.assertEqual(live_coach.apply_hud_skill_mode_cli_action(["实战"]), 0)
                self.assertEqual(live_coach.load_hud_config()["skill_mode"], "combat")
                self.assertEqual(live_coach.apply_hud_skill_mode_cli_action([]), 0)
                self.assertEqual(live_coach.load_hud_config()["skill_mode"], "score")
                self.assertEqual(live_coach.apply_hud_skill_mode_cli_action(["bad_mode"]), 1)

                # 3. strategy / flow 切换与别名解析 + 轮换 + 非法兜底
                self.assertEqual(live_coach.apply_hud_strategy_cli_action(["扭蛋"]), 0)
                self.assertEqual(live_coach.load_hud_config()["strategy_name"], "gacha_flow")
                self.assertEqual(live_coach.apply_hud_strategy_cli_action(["next"]), 0)
                self.assertEqual(live_coach.load_hud_config()["strategy_name"], "minigame_flow")
                self.assertEqual(live_coach.apply_hud_strategy_cli_action(["训练"]), 0)
                self.assertEqual(live_coach.load_hud_config()["strategy_name"], "training_flow")
                self.assertEqual(live_coach.apply_hud_strategy_cli_action([]), 0)
                self.assertEqual(live_coach.apply_hud_strategy_cli_action(["bad_flow"]), 1)
                self.assertEqual(
                    live_coach.normalize_hud_config_dict({"strategy_name": "nonexistent_flow"})["strategy_name"],
                    "training_flow",
                )

                # 4. 交互式菜单组合输入（流派 + 样式 + 选技 + 编号2剧情 + 特化投射 -> 轮换 -> 复位 -> 空回车退出）
                inputs = iter(["g 扭蛋 s m 2 f 投射", "g", "f", "f 关", ""])
                self.assertEqual(
                    live_coach.run_hud_config_interactive_menu(input_fn=lambda _p: next(inputs)),
                    0,
                )
                cfg = live_coach.load_hud_config()
                self.assertEqual(cfg["strategy_name"], "minigame_flow")
                self.assertFalse(cfg["diegetic_mode"])
                self.assertEqual(cfg["skill_mode"], "combat")
                self.assertFalse(cfg["recommendations"]["story"])
                self.assertIsNone(cfg["focus"]["stat"])
            finally:
                live_coach.HUD_CONFIG_FILE = orig_file

    def test_startup_hydration_preserves_note_egg_and_chronology_on_midrun_restart(self):
        """回归测试：中途重启 HUD 时，cs_start_education 不得反手擦除 #82 已购/商店消费，且和歌刷新周次与 W5 同心护符推荐准确。"""
        import edu_state_machine as esm
        import ev_engine as ev
        import linux_diegetic_hud as ldh

        # 1) 验证 replay_ui_state_from_text(..., preserve_edu_data=True) 不抹除已还原的育成数据
        st_guard = esm.make_initial_state()
        st_guard["note_egg_bought"] = True
        st_guard["note_egg_seen"] = True
        st_guard["store_spent_gold"] = 100
        esm.replay_ui_state_from_text(
            st_guard,
            "[12-12 17:10:00]:[INFO] request_call:    education.cs_start_education {initactor_id = 1046}\n",
            preserve_edu_data=True,
        )
        self.assertTrue(st_guard["note_egg_bought"])
        self.assertTrue(st_guard["note_egg_seen"])
        self.assertEqual(st_guard["store_spent_gold"], 100)

        # 2) 验证 hydrate_startup_state 在单局内中途重启时按时间顺序还原所有状态（复现 W1 买 #82 -> W2 和歌刷新 -> W5 周二 200 金）
        log_text = (
            "[12-12 17:10:00]:[INFO] request_call:    education.cs_start_education {initactor_id = 1046}\n"
            "[12-12 17:17:20]:[INFO][EDU_MODEL] 更新育成数据    {\n"
            "  experience_round = 7,\n"
            "  currency_list = { {key = 1,value = 200} },\n"
            "  pending_team_building_list = { {cfg_id = 82} }\n"
            "}\n"
            "[12-12 17:20:00]:[INFO][EDU_MODEL] 更新育成数据    {\n"
            "  experience_round = 13,\n"
            "  currency_list = { {key = 1,value = 140} },\n"
            "  edu_store_info = {\n"
            "    edu_store_open_status = true,\n"
            "    items_data = {\n"
            "      {edu_item_id = 1192,edu_item_num = 1,edu_item_price = { {key = 1,value = 60} }}\n"
            "    }\n"
            "  }\n"
            "}\n"
            "[12-12 17:20:01]:[INFO] [UIManager] <color=cyan>OpenUIView</color> 1 true ui.view.education.edu_store.edu_store_view\n"
            "[12-12 17:20:02]:[INFO] request_call:    education.cs_buy_edu_item {buy_num = 1,store_item_id = 1192}\n"
            "[12-12 17:20:03]:[INFO][EDU_MODEL] 更新育成数据    {\n"
            "  currency_list = { {key = 1,value = 80} }\n"
            "}\n"
            "[12-12 17:20:04]:[INFO] [UIManager] <color=cyan>CloseUIView</color> 1 ui.view.education.edu_store.edu_store_view\n"
            "[12-12 17:20:10]:[INFO] request_call:    education.cs_refresh_team_building {}\n"
            "[12-12 17:36:28]:[INFO][EDU_MODEL] 更新育成数据    {\n"
            "  experience_round = 30,\n"
            "  round_type = 1,\n"
            "  ps = 91,\n"
            "  ps_max = 130,\n"
            "  currency_list = { {key = 1,value = 200} },\n"
            "  edu_store_info = {\n"
            "    edu_store_open_status = true,\n"
            "    items_data = {\n"
            "      {edu_item_id = 1001,edu_item_num = 2,edu_item_price = { {key = 1,value = 30} }},\n"
            "      {edu_item_id = 1192,edu_item_num = 1,edu_item_price = { {key = 1,value = 60} }},\n"
            "      {edu_item_id = 21010,edu_item_num = 1,edu_item_price = { {key = 1,value = 100} }}\n"
            "    }\n"
            "  }\n"
            "}\n"
            "[12-12 17:36:29]:[INFO] [UIManager] <color=cyan>OpenUIView</color> 1 true ui.view.education.education_train_view_v3\n"
        )
        st = esm.make_initial_state()
        st["main_char_id"] = 1046
        st["teammate_char_ids"] = [1030, 1012, 1013, 1007, 1046]
        ldh.hydrate_startup_state(st, ["/tmp/fake_log.txt"], log_text)

        self.assertTrue(st["note_egg_bought"])
        self.assertTrue(st["note_egg_seen"])
        self.assertEqual(st["store_spent_gold"], 60)
        self.assertEqual(st["waka_refresh_used_weeks"], {2})
        self.assertFalse(st["gasha_refreshed_in_session"])

        strategy = live_coach.load_strategy("training_flow")
        self.assertEqual(ev.get_weekday_gold_reserve(st, strategy=strategy), (0, ""))
        tip = ev.format_weekday_shop_tip(st, strategy=strategy, scored_cmds=[])
        self.assertIn("特训牛奶+", tip)
        self.assertIn("同心护符", tip)
        badge = ev.extract_weekday_shop_badge(st, scored_cmds=[], strategy=strategy)
        self.assertIn("特训牛奶+", badge)
        self.assertIn("同心护符", badge)

    def test_startup_hydration_inherits_history_prefix_across_restore_education(self):
        """回归测试：同日志中途退出再续玩 (cs_restore_education) 后重启 HUD，必须继承续玩前的 #82 已购、哨子70/71、小游戏次数与和歌周次，且不残留旧弹窗。"""
        import edu_state_machine as esm
        import linux_diegetic_hud as ldh

        log_text = (
            "[12-12 17:10:00]:[INFO] request_call:    education.cs_start_education {initactor_id = 1046}\n"
            "[12-12 17:15:00]:[INFO][EDU_MODEL]_LoadStory: 70 器材加成70\n"
            "[12-12 17:17:20]:[INFO][EDU_MODEL] 更新育成数据    {\n"
            "  experience_round = 7,\n"
            "  pending_team_building_list = { {cfg_id = 82} }\n"
            "}\n"
            "[12-12 17:20:00]:[INFO][EDU_MODEL] 更新育成数据    {\n"
            "  experience_round = 13\n"
            "}\n"
            "[12-12 17:20:05]:[INFO] request_call:    education.cs_start_games {index = 1}\n"
            "[12-12 17:20:08]:[INFO] request_call:    education.cs_refresh_team_building {}\n"
            "[12-12 17:20:10]:[INFO] [UIManager] <color=cyan>OpenUIView</color> 1 true ui.view.education.slot_machine_view\n"
            "[12-12 17:25:00]:[INFO] request_call:    education.cs_restore_education {}\n"
            "[12-12 17:25:05]:[INFO][EDU_MODEL] 更新育成数据    {\n"
            "  experience_round = 30,\n"
            "  round_type = 1,\n"
            "  ps = 91,\n"
            "  currency_list = { {key = 1,value = 200} }\n"
            "}\n"
            "[12-12 17:25:06]:[INFO] [UIManager] <color=cyan>OpenUIView</color> 2 true ui.view.education.education_train_view_v3\n"
        )
        st = esm.make_initial_state()
        ctx = ldh.hydrate_startup_state(st, ["/tmp/fake_log.txt"], log_text)
        self.assertTrue(ctx["found_start"])
        self.assertTrue(ctx["history_prefix"])
        self.assertTrue(st["note_egg_bought"])
        self.assertTrue(st["note_egg_seen"])
        self.assertTrue(st["fired_70"])
        self.assertEqual(st["minigame_play_cnt"], 1)
        self.assertEqual(st["waka_refresh_used_weeks"], {2})
        self.assertNotIn("ui.view.education.slot_machine_view", st["active_ui_views"])
        self.assertIn("ui.view.education.education_train_view_v3", st["active_ui_views"])

    def test_pre_edu_initactor_visibility_and_character_switch_regressions(self):
        """回归测试：选人配装面板前 2 步（训练核心/选择队友）隐藏、后 2 步（选笔记/选器材）显示，离开后清空，且 A->B 改选即时同步且不重绘旧角。"""
        import edu_state_machine as esm
        import linux_diegetic_hud as ldh

        st = esm.make_initial_state()
        # 1. 大厅常驻栈底，进入第 1 步「训练核心」并先选 A(1046)，再改选 B(1023)：后台追踪 pre_edu_char_id 但不弹配装卡
        esm.update_ui_state_from_line(
            st, "[UIManager] <color=cyan>OpenUIView</color> 1 true ui.view.lobby.lobby_main_view\n"
        )
        esm.update_ui_state_from_line(
            st, "[UIManager] <color=cyan>OpenUIView</color> 2 true ui.view.education.formation.ui_education_formation_main_player_panel_v2\n"
        )
        r_a = esm.update_ui_state_from_line(
            st, "[NETWORK] request_call: education.cs_edu_initactor_record {initactor_cfg_id = 1046}\n"
        )
        self.assertTrue(r_a["changed"])
        self.assertEqual(r_a["mode"], "hidden")
        self.assertEqual(st["pre_edu_char_id"], 1046)

        r_b = esm.update_ui_state_from_line(
            st, "[NETWORK] request_call: education.cs_edu_initactor_record {initactor_cfg_id = 1023}\n"
        )
        self.assertTrue(r_b["changed"])
        self.assertEqual(r_b["mode"], "hidden")
        self.assertEqual(st["pre_edu_char_id"], 1023)

        # 2. 跨行 cs_edu_initactor_record（含嵌套子表）与 cs_preview_auto_education 改选 C(1019) -> D(1038)
        esm.update_ui_state_from_line(st, "[NETWORK] request_call: education.cs_edu_initactor_record {\n")
        esm.update_ui_state_from_line(st, "  extra_map = {...},\n")
        r_c = esm.update_ui_state_from_line(st, "  initactor_cfg_id = 1019\n")
        esm.update_ui_state_from_line(st, "}\n")
        self.assertTrue(r_c["changed"])
        self.assertEqual(st["pre_edu_char_id"], 1019)

        esm.update_ui_state_from_line(st, "[NETWORK] request_call: education.cs_preview_auto_education {\n")
        esm.update_ui_state_from_line(st, "  duty_map = {...},\n")
        r_d = esm.update_ui_state_from_line(st, "  initactor_cfg_id = 1038,\n")
        esm.update_ui_state_from_line(st, "}\n")
        self.assertTrue(r_d["changed"])
        self.assertEqual(st["pre_edu_char_id"], 1038)

        # 3. 第 2 步「选择队友」仍不弹配装卡；进入第 3 步「选择笔记」与第 4 步「选择器材」立即显示配装卡
        esm.update_ui_state_from_line(
            st, "[UIManager] <color=cyan>OpenUIView</color> 3 true ui.view.education.formation.ui_education_formation_teammate_panel_v2\n"
        )
        self.assertEqual(esm.compute_active_hud_view_mode(st), "hidden")
        r_note = esm.update_ui_state_from_line(
            st, "[UIManager] <color=cyan>OpenUIView</color> 4 true ui.view.education.formation.formation_train_note_select_view\n"
        )
        self.assertTrue(r_note["changed"])
        self.assertEqual(r_note["mode"], "initactor")
        esm.update_ui_state_from_line(
            st, "[UIManager] <color=cyan>OpenUIView</color> 5 true ui.view.education.formation.formation_support_select_view_v2\n"
        )
        self.assertEqual(esm.compute_active_hud_view_mode(st), "initactor")

        # 3b. 选笔记/器材界面中打开角色详情页 initactor_main_view_v4 临时隐藏，关闭后自动恢复
        esm.update_ui_state_from_line(
            st, "[UIManager] <color=cyan>OpenUIView</color> 6 true ui.view.card.initactor_v2.initactor_main_view_v4\n"
        )
        self.assertEqual(esm.compute_active_hud_view_mode(st), "hidden")
        esm.update_ui_state_from_line(
            st, "[UIManager] <color=cyan>CloseUIView</color> 7 ui.view.card.initactor_v2.initactor_main_view_v4\n"
        )
        self.assertEqual(esm.compute_active_hud_view_mode(st), "initactor")

        # 3c. 从选器材退回选笔记仍显示，再退回「选择队友」立即隐藏但保留 pre_edu_char_id
        esm.update_ui_state_from_line(
            st, "[UIManager] <color=cyan>CloseUIView</color> 8 ui.view.education.formation.formation_support_select_view_v2\n"
        )
        self.assertEqual(esm.compute_active_hud_view_mode(st), "initactor")
        esm.update_ui_state_from_line(
            st, "[UIManager] <color=cyan>CloseUIView</color> 9 ui.view.education.formation.formation_train_note_select_view\n"
        )
        self.assertEqual(esm.compute_active_hud_view_mode(st), "hidden")
        self.assertEqual(st["pre_edu_char_id"], 1038)

        # 4. 再次进入选笔记后，多步编队按实机顺序全部关闭必须清零并隐藏
        esm.update_ui_state_from_line(
            st, "[UIManager] <color=cyan>OpenUIView</color> 10 true ui.view.education.formation.formation_train_note_select_view\n"
        )
        esm.update_ui_state_from_line(
            st, "[UIManager] <color=cyan>CloseUIView</color> 11 ui.view.education.formation.ui_education_formation_main_player_panel_v2\n"
        )
        self.assertEqual(esm.compute_active_hud_view_mode(st), "initactor")
        esm.update_ui_state_from_line(
            st, "[UIManager] <color=cyan>CloseUIView</color> 12 ui.view.education.formation.ui_education_formation_teammate_panel_v2\n"
        )
        esm.update_ui_state_from_line(
            st, "[UIManager] <color=cyan>CloseUIView</color> 13 ui.view.education.formation.formation_train_note_select_view\n"
        )
        self.assertIsNone(st["pre_edu_char_id"])
        self.assertEqual(esm.compute_active_hud_view_mode(st), "hidden")

        # 4b. 笔记本回收站弹窗虽在 education.formation 命名空间下，绝不误判为配装视图
        st_rec = esm.make_initial_state()
        st_rec["pre_edu_char_id"] = 1011
        st_rec["active_ui_views"] = {"ui.view.education.formation.train_note_recycle_view"}
        self.assertEqual(esm.compute_active_hud_view_mode(st_rec), "hidden")

        # 5. 自动育成开局 (cs_start_auto_education) 后进入笔记库/战术板必须保持 hidden
        esm.update_ui_state_from_line(
            st, "[UIManager] <color=cyan>OpenUIView</color> 14 true ui.view.education.formation.ui_education_formation_main_player_panel_v2\n"
        )
        esm.update_ui_state_from_line(
            st, "[NETWORK] request_call: education.cs_edu_initactor_record {initactor_cfg_id = 1023}\n"
        )
        self.assertEqual(esm.compute_active_hud_view_mode(st), "hidden")
        esm.update_ui_state_from_line(st, "[NETWORK] request_call: education.cs_start_auto_education {\n")
        self.assertIsNone(st["pre_edu_char_id"])
        self.assertEqual(esm.compute_active_hud_view_mode(st), "hidden")
        esm.update_ui_state_from_line(
            st, "[UIManager] <color=cyan>OpenUIView</color> 15 true ui.view.train_note.train_note_main_view_v2\n"
        )
        self.assertEqual(esm.compute_active_hud_view_mode(st), "hidden")

        # 6. set_hud_config 不得在离开选人或角色已切换后重绘旧角色 A
        from hud_controller_base import HUDControllerBase

        class _StubHUD(HUDControllerBase):
            def __init__(self):
                self._init_controller_base(
                    hud_config={},
                    compute_view_mode_fn=esm.compute_active_hud_view_mode,
                )
                self._active_view_mode = "initactor"
                self._last_note_adv = {"character": {"id": 1046, "short_name": "希雅"}}

        hud = _StubHUD()
        rendered = []
        refreshed = []
        hud.render_note_selection = lambda adv, *a, **kw: rendered.append(adv["character"]["id"])
        hud.refresh_scene_overlay = lambda s: refreshed.append(s)
        # 角色已改成 1023 -> 不得重绘 1046
        st_b = esm.make_initial_state()
        st_b["active_ui_views"] = {"ui.view.education.formation.formation_train_note_select_view"}
        st_b["pre_edu_char_id"] = 1023
        hud.set_hud_config({"style": "badge"}, state=st_b)
        self.assertEqual(rendered, [])
        self.assertEqual(len(refreshed), 1)
        # 已离开选人界面 -> 不得重绘
        hud.set_hud_config({"style": "badge"}, state=st)
        self.assertEqual(rendered, [])
        self.assertEqual(len(refreshed), 2)

        # 7. Linux 冷启动遇到 cs_start_auto_education 不应误判 in_pre_edu
        st_auto = esm.make_initial_state()
        tail_auto = (
            "[12-21 12:16:57]:[INFO] request_call:    education.cs_edu_initactor_record    {initactor_cfg_id = 1023}\n"
            "[12-21 12:17:39]:[INFO] request_call:    education.cs_start_auto_education    {\n"
        )
        ctx_auto = ldh.hydrate_startup_state(st_auto, [], tail_auto)
        self.assertFalse(ctx_auto.get("in_pre_edu"))
        self.assertIsNone(ctx_auto.get("pre_edu_cid"))

    def test_remote_update_and_notice_hud_overlay_priority_and_ttl(self):
        """验证游戏内顶沿轻量新版/赛季公告条：跟拍优先、high 常驻、normal/notice 自动淡出及关闭记忆。"""
        from unittest import mock
        import hud_badges
        from hud_controller_base import HUDControllerBase

        # 1) 纯规格生成
        sp_high = hud_badges.build_remote_update_badge_specs({
            "kind": "update",
            "version": "v0.28.0",
            "urgency": "high",
            "hud_hint": "新剧本适配已就绪",
            "size_text": "1.68 MB",
        })
        self.assertEqual(len(sp_high), 1)
        self.assertEqual(sp_high[0]["style"], "mismatch")
        self.assertEqual(sp_high[0]["left"], "新版就绪")
        self.assertIn("v0.28.0", sp_high[0]["right"])
        self.assertIn("新剧本适配已就绪", sp_high[0]["right"])

        sp_notice = hud_badges.build_remote_update_badge_specs({
            "kind": "notice",
            "tag": "赛季快报",
            "hud_text": "新剧本适配赶工中 · 发版后自动提醒",
            "level": "info",
        })
        self.assertEqual(len(sp_notice), 1)
        self.assertEqual(sp_notice[0]["style"], "second")
        self.assertEqual(sp_notice[0]["left"], "赛季快报")

        # 2) HUDControllerBase 生命周期、优先级与自动淡出
        class _StubOverlayHUD(HUDControllerBase):
            def __init__(self):
                self._init_controller_base(hud_config={})
                self.shown: list[dict] = []
                self.visible = False

            def _live_scan_overlay_allowed(self, game_hwnd, rect, force):
                return True, (0, 0, 1280, 720)

            def _is_live_scan_badge_visible(self):
                return self.visible

            def _show_live_scan_badge(self, spec, rect, scan_state):
                self.visible = True
                self.shown.append(dict(spec))

            def _hide_live_scan_badge(self):
                self.visible = False

            def _raise_live_scan_badge_if_needed(self):
                return None

        hud = _StubOverlayHUD()
        # 2a) 无跟拍时展示 notice，超过 25s 后自动淡出收起
        hud.set_remote_update_banner({
            "key": "notice:s2",
            "kind": "notice",
            "tag": "赛季快报",
            "hud_text": "12/24 新剧本适配赶工中",
        })
        t_box = [100.0]
        with (
            mock.patch.object(hud_badges, "read_active_live_scan_hud_state", return_value=None),
            mock.patch("hud_controller_base.time.monotonic", side_effect=lambda: t_box[0]),
        ):
            hud._sync_live_scan_overlay()
            self.assertTrue(hud.visible)
            self.assertEqual(hud.shown[-1]["left"], "赛季快报")
            t_box[0] = 126.0
            hud._sync_live_scan_overlay()
            self.assertFalse(hud.visible)

        # 2b) high 级新版常驻不受 25s TTL 限制；但主动跟拍出现时让位给跟拍胶囊
        hud.set_remote_update_banner({
            "key": "update:v0.28.0",
            "kind": "update",
            "version": "v0.28.0",
            "urgency": "high",
            "hud_hint": "新剧本适配",
            "size_text": "1.68 MB",
        })
        t_box[0] = 200.0
        with (
            mock.patch.object(hud_badges, "read_active_live_scan_hud_state", return_value=None),
            mock.patch("hud_controller_base.time.monotonic", side_effect=lambda: t_box[0]),
        ):
            hud._sync_live_scan_overlay()
            self.assertTrue(hud.visible)
            self.assertEqual(hud.shown[-1]["left"], "新版就绪")
            t_box[0] = 900.0
            hud._sync_live_scan_overlay()
            self.assertTrue(hud.visible)

        fake_scan = {"kind": "equip", "active": True, "phase_state": "scanning", "ssr_count": 3}
        with mock.patch.object(hud_badges, "read_active_live_scan_hud_state", return_value=fake_scan):
            hud._sync_live_scan_overlay()
            self.assertTrue(hud.visible)
            self.assertEqual(hud.shown[-1]["left"], "跟拍器材")

        # 2c) 用户在控制台关闭后，同一 key 不再重复显示；新版本 key 自动重新提示
        hud.clear_remote_update_banner(dismiss_key="update:v0.28.0")
        hud.set_remote_update_banner({
            "key": "update:v0.28.0",
            "kind": "update",
            "version": "v0.28.0",
            "urgency": "high",
        })
        with mock.patch.object(hud_badges, "read_active_live_scan_hud_state", return_value=None):
            hud._sync_live_scan_overlay()
            self.assertFalse(hud.visible)

        hud.set_remote_update_banner({
            "key": "update:v0.28.1",
            "kind": "update",
            "version": "v0.28.1",
            "urgency": "high",
        })
        with mock.patch.object(hud_badges, "read_active_live_scan_hud_state", return_value=None):
            hud._sync_live_scan_overlay()
            self.assertTrue(hud.visible)
            self.assertIn("v0.28.1", hud.shown[-1]["right"])

    def test_live_log_mirror_pending_flags_block_input_beach_reset_and_event_db_clean(self):
        """验证 LiveLogMirror 清理 store_buy_pending / slot_machine_pending / train_cmds、跟踪 BlockInput、海滩重置 ycjm01 与事件库无通用模板冗余。"""
        from log_mirror import LiveLogMirror
        from skill_advisor import evaluate_skill_choices

        mirror = LiveLogMirror("/tmp")
        mirror.last_train_cmds = [{"idx": i} for i in range(1, 7)]
        mirror.state["store_buy_pending"] = True
        mirror._feed_line("[11-25 02:19:39]:[INFO][UIManager] CloseUIView edu_store_view\n", record_events=True)
        self.assertFalse(mirror.state.get("store_buy_pending"))

        mirror.state["store_buy_pending"] = True
        mirror._feed_line("[11-25 02:19:40]:[INFO][EDU_MODEL]_SwitchState 进入状态:    1    {}\n", record_events=True)
        self.assertFalse(mirror.state.get("store_buy_pending"))

        mirror._feed_line("[11-25 02:19:41]:[INFO][EDU_MODEL] 更新育成数据    {\n", record_events=False)
        mirror._feed_line("  train_data = { train_cmds = {} }\n", record_events=False)
        mirror._feed_line("}\n", record_events=False)
        self.assertEqual(mirror.last_train_cmds, [])

        mirror._feed_line("[11-27 02:30:21]:[INFO][UIManager]BlockInput:    true    30", record_events=False)
        self.assertTrue(mirror.state.get("block_input"))
        mirror._feed_line("[11-27 02:30:28]:[INFO][UIManager]BlockInput:    false    nil", record_events=False)
        self.assertFalse(mirror.state.get("block_input"))

        mirror._feed_line(
            "[11-27 02:27:54]:[INFO][t=1773581ms][f=105709]    [NETWORK]    request_call:    education.cs_select_edu_slot_machines    {slot_id = 63}",
            record_events=True,
        )
        self.assertTrue(mirror.state.get("slot_machine_pending"))
        mirror._feed_line(
            "[11-27 02:27:59]:[INFO][UIManager] <color=cyan>CloseUIView</color>    105900    ui.view.education.slot_machine_view",
            record_events=True,
        )
        self.assertFalse(mirror.state.get("slot_machine_pending"))

        st_b = live_coach.make_initial_state()
        st_b["is_beach_scene"] = True
        st_b["ycjm_scene"] = "ycjm02"
        live_coach.update_ui_state_from_line(
            st_b,
            "[UIManager] <color=cyan>CloseUIView</color>    123488    ui.view.loading.edu_train_loading_view",
            [""],
        )
        self.assertEqual(st_b["ycjm_scene"], "ycjm01")

        # 技能三选一按实机品质降序 + skill_id 升序：金卡 210360 无论日志位置如何均映射到 UI 第 1 槽 (slot_idx=0)
        evals = evaluate_skill_choices(
            1023,
            [
                {"skill_id": 210286, "skill_lib_type": 3, "note_id": 0},
                {"skill_id": 210360, "skill_lib_type": 3, "note_id": 0},
                {"skill_id": 210319, "skill_lib_type": 1, "note_id": 0},
            ],
        )
        top = next(x for x in evals if x["rank"] == 1)
        self.assertEqual(top["skill_id"], 210360)
        self.assertEqual(top["slot_idx"], 0)

        # event_choices.json 不含通用模板冗余条目，且 91xxxx 精准识别为 char_wish
        self.assertEqual(live_coach.classify_shared_story_event("910093", "不肯落后"), "char_wish")
        event_db = live_coach.load_event_db()
        for k, v in event_db.items():
            self.assertNotIn(
                live_coach.classify_shared_story_event(k, (v or {}).get("name", "")),
                live_coach.SHARED_TEMPLATE_NO_PERSIST_TYPES,
                msg=f"event_choices.json 仍残留通用模板冗余条目: {k} {(v or {}).get('name')}",
            )

    def test_log_mirror_resets_run_advances_round_and_marks_fired_70(self):
        import live_coach as lc
        from log_mirror import LiveLogMirror

        def _make_edu_block(*, exp_round: int = 1, main_char_id: int = 1020, supactors=None) -> str:
            supactors = supactors or [(90001, 11004, 0), (90002, 11002, 20), (90003, 32003, 25)]
            sup_str = ", ".join(
                f"[{cid}] = {{awake_level = 1,break_level = 4,card_id = {cid},cfg_id = {cfg},event_progress = 0,level = 50,trammel = {tr}}}"
                for cid, cfg, tr in supactors
            )
            return (
                "[EDU_MODEL] 更新育成数据 {\n"
                f"  experience_round = {exp_round},\n"
                "  round_type = 1,\n"
                "  ps = 120,\n"
                "  ps_max = 130,\n"
                "  currency_list = { {key = 1,value = 180} },\n"
                f"  initactor = {{ cfg_id = {main_char_id} }},\n"
                f"  supactor_dict = {{ {sup_str} }}\n"
                "}\n"
            )

        with tempfile.TemporaryDirectory() as tmp:
            log_fp = os.path.join(tmp, "11_27___12_00_00___log.txt")
            # 同一日志文件超过 1.5MB 触发快速回放：第 1 局带 36001 并触发哨子 70；第 2 局开新局不继承
            pad = "# padding line\n" * 110000
            run1 = (
                "request_call:    education.cs_start_education    {initactor_cfg_id = 1009}\n"
                + _make_edu_block(
                    exp_round=1,
                    main_char_id=1009,
                    supactors=[(10001, 11004, 75), (10002, 36001, 40), (10003, 11002, 20)],
                )
                + pad
                + "[EDU_MODEL]_LoadStory:    70    器材加成-70熟练度    0\n"
            )
            run2 = (
                "request_call:    education.cs_start_education    {initactor_cfg_id = 1020}\n"
                + _make_edu_block(
                    exp_round=1,
                    main_char_id=1020,
                    supactors=[(20001, 11004, 72), (20002, 11002, 20), (20003, 32003, 25)],
                )
            )
            with open(log_fp, "w", encoding="utf-8") as f:
                f.write(run1 + run2)

            mirror = LiveLogMirror(tmp)
            try:
                self.assertTrue(mirror.attach_latest())
                self.assertEqual(set(mirror.state["supactor_card_to_cfg"].values()), {11004, 11002, 32003})
                self.assertEqual(mirror.state["round"], 1)
                self.assertFalse(mirror.state["fired_70"])
                ctx_before = lc.get_upcoming_schedule_context(mirror.state)
                self.assertTrue(ctx_before["queued_id70"])

                with open(log_fp, "a", encoding="utf-8") as f:
                    f.write("request_call:    education.cs_train    {cmd_idx = 1}\n")
                    f.write("[EDU_MODEL]_LoadStory:    70    器材加成-70熟练度    0\n")
                mirror.poll()

                self.assertEqual(mirror.state["round"], 2)
                self.assertTrue(mirror.state["fired_70"])
                ctx_after = lc.get_upcoming_schedule_context(mirror.state)
                self.assertFalse(ctx_after["queued_id70"])
                self.assertNotIn("ID70", ctx_after["weekday_heal_note"])
            finally:
                mirror.close()

    def test_no_internal_building_numbers_in_weekend_hud_and_advisor(self):
        import hud_badges as hb
        import live_coach as lc

        state = lc.make_initial_state()
        state["round_type"] = 2
        state["exp_round"] = 6
        state["ps"] = 100
        state["gold"] = 160
        state["gashapon_list"] = [
            {"idx": 1, "cfg_id": 20002, "price": 10, "mates": 0},
            {"idx": 2, "cfg_id": 100, "price": 100, "mates": 1},
        ]
        state["minigame_list"] = [{"idx": 1, "game_id": 1, "price": 60, "mates": 0}]
        strat = lc.load_strategy("training_flow")
        wk = lc.evaluate_weekend_and_shop(state, strat)
        for text in (wk.get("best_compact", ""), wk.get("headline", "")):
            for bad in ("6号", "3号街机", "8号", "1号外出", "1号公园"):
                self.assertNotIn(bad, text)

        specs_main, _ = hb.build_badges_for_mode("weekend_main", state, last_wk_adv=wk)
        specs_map, _ = hb.build_badges_for_mode("weekend_map", state, last_wk_adv=wk)
        for sp in specs_main + specs_map:
            right_s = str(sp.get("right") or "")
            self.assertNotIn("6号", right_s)
            self.assertNotIn("3号", right_s)

    def test_weekday_trough_does_not_hide_shop_alert_under_whistle_70(self):
        import hud_badges as hb
        import live_coach as lc

        state = lc.make_initial_state()
        state["round"] = 6
        state["exp_round"] = 8
        state["round_type"] = 1
        state["ps"] = 100
        state["gold"] = 180
        state["supactor_trammel"] = {11004: 75}
        state["fired_70"] = False
        state["store_items"] = [{"id": 1151, "price": 0, "num": 1}]

        trough = hb.build_weekday_trough_line(state, [], include_shop=True)
        clean = hb.strip_markup_to_clean_text(trough)
        self.assertIn("0金", clean)
        self.assertIn("老板的赠礼", clean)
        self.assertIn("哨70", clean)

        state["fired_70"] = True
        trough_after = hb.build_weekday_trough_line(state, [], include_shop=True)
        clean_after = hb.strip_markup_to_clean_text(trough_after)
        self.assertIn("0金", clean_after)
        self.assertIn("老板的赠礼", clean_after)
        self.assertNotIn("哨70", clean_after)
        self.assertNotIn("ID70", clean_after)

    def test_cross_day_no_stale_train_cmds_or_sig_swallow(self):
        """跨天回归：点击训练立刻清旧 train_cmds 与缓存；新一天半截行暂存不提前释放，补完后即便关键数值同上也不吞签名。"""
        from helpers import DummyHUD as _DummyHud, DummyVar as _DummyVar
        import live_coach as lc
        from log_mirror import LiveLogMirror
        import win_launcher as wl

        def _make_cmds_block(boost_idx: int, gain: int) -> str:
            parts = []
            for i in range(1, 7):
                g = gain if i == boost_idx else 10
                parts.append(
                    f"[{i}] = {{"
                    f"before_bonus_property_tbl = {{ [1] = {{key = {100 + i},value = {g}}} }},"
                    f"company_supactor_tbl = {{}},"
                    f"company_teammate_tbl = {{}},"
                    f"fail_rate = 0,"
                    f"idx = {i},"
                    f"is_edu_manager = false,"
                    f"ps = -15,"
                    f"pt = 10,"
                    f"train_type = {i}"
                    f"}}"
                )
            return "[EDU_MODEL] 更新育成数据 {\n  train_cmds = { " + ", ".join(parts) + " }\n}\n"

        with tempfile.TemporaryDirectory() as tmp:
            log_fp = os.path.join(tmp, "11_28___09_00_00___log.txt")
            day1 = (
                "request_call:    education.cs_start_education    {initactor_cfg_id = 1002}\n"
                "[SceneMgr] SetActiveScene: ycjm02\n"
                "[EDU_MODEL] 更新育成数据    {\n"
                "  experience_round = 11,\n"
                "  round_type = 1,\n"
                "  ps = 100\n"
                "}\n"
                + _make_cmds_block(boost_idx=1, gain=90)
            )
            with open(log_fp, "w", encoding="utf-8") as f:
                f.write(day1)

            mirror = LiveLogMirror(tmp)
            try:
                self.assertTrue(mirror.attach_latest())
                self.assertEqual(len(mirror.last_train_cmds), 6)

                app = wl.LQSNCoachDesktopApp.__new__(wl.LQSNCoachDesktopApp)
                app.mirror = mirror
                app.hud = _DummyHud()
                app.strategy_name = "training_flow"
                app.strategy = lc.load_strategy("training_flow")
                app.hud_cfg = {"focus": {"stat": None, "bonus": 1.15}}
                app._last_rendered_sig = ""
                app._logged_runtime_errors = set()
                app.var_live_preview = _DummyVar()

                app._render_current_state(force=False)
                self.assertEqual(app.hud.turn_renders[-1], (11, 1))

                # 玩家在 Day 11 点击训练 -> 立即清空旧训练面板与 HUD 缓存，绝不把 Day 11 提示带入 Day 12
                with open(log_fp, "a", encoding="utf-8") as f:
                    f.write("request_call:    education.cs_train    {cmd_idx = 1}\n")
                    f.write("[EDU_MODEL]UnlockData\n")
                    f.write("[EDU_MODEL] 更新育成数据    {\n  experience_round = 12,\n  round_type = 1,\n  ps = 130\n}\n")
                mirror.poll()
                self.assertEqual(mirror.last_train_cmds, [])
                app._render_current_state(force=False)
                self.assertIsNone(app.hud._last_turn_scored)

                # 先写入半截行（无换行符），poll 应暂存等待完整行，随后补完新一天 train_cmds（首选变为 4 号）
                day2_cmds = _make_cmds_block(boost_idx=4, gain=120)
                half = len(day2_cmds) // 2
                with open(log_fp, "a", encoding="utf-8") as f:
                    f.write(day2_cmds[:half])
                mirror.poll()
                self.assertEqual(mirror.last_train_cmds, [])

                with open(log_fp, "a", encoding="utf-8") as f:
                    f.write(day2_cmds[half:])
                evs = mirror.poll()
                self.assertTrue(evs)
                self.assertEqual(len(mirror.last_train_cmds), 6)

                # 即使 mode/exp_round/round/ps/gold 与上一包完全一致，也绝不吞掉新一天的 train_cmds
                app._render_current_state(force=False)
                self.assertEqual(app.hud.turn_renders[-1], (12, 4))
            finally:
                mirror.close()

    def test_story_choice_badges_only_hides_trough_on_linux_and_windows(self):
        """贴身角标模式下，剧情选项返回非空 specs 与空 trough_line 时，双端均隐藏主顶栏并保留选项贴纸，切回训练后恢复顶栏。"""
        import linux_diegetic_hud as ldh
        import win_floating_hud as wfh

        dummy_specs = [
            {"left": "★ EV 35", "right": "精力+30", "rx": 0.5, "ry": 0.45, "style": "best"},
            {"left": "EV 29", "right": "随机2项各+10(共+20)", "rx": 0.5, "ry": 0.30, "style": "second"},
        ]

        # 1) Linux 端：_on_scene_badges_ready 进入纯贴纸态时隐藏主顶栏但不清空角标，切回带顶栏场景恢复
        lhud = ldh.FloatingHUD.__new__(ldh.FloatingHUD)
        lhud.diegetic_mode = True
        lhud._scene_hidden = False
        lhud._trough_hidden = False
        lhud.trough_markup = "旧训练顶栏｜EV 40"
        lhud._active_badge_specs = []
        lhud._calls = []
        lhud._cancel_deferred_hide = lambda: lhud._calls.append("cancel_hide")
        lhud._set_scene_hidden = lambda h, refresh_markup=True: setattr(lhud, "_scene_hidden", h)
        lhud._set_header_avatar_by_char = lambda cid: None
        lhud._hide_main_trough_offscreen = lambda: lhud._calls.append("hide_trough")
        lhud._apply_current_markup = lambda sync_badges=False: lhud._calls.append("apply_markup")
        lhud._apply_badge_specs = lambda sp: lhud._calls.append(("apply_badges", len(sp)))
        lhud.hide_all_badges = lambda: lhud._calls.append("hide_badges")

        lhud._on_scene_badges_ready("story_choice", {"main_char_id": 1047}, dummy_specs, "")
        self.assertTrue(lhud._trough_hidden)
        self.assertIn("hide_trough", lhud._calls)
        self.assertNotIn("apply_markup", lhud._calls)
        self.assertIn(("apply_badges", 2), lhud._calls)

        lhud._calls.clear()
        lhud._on_scene_badges_ready("ycjm02", {"main_char_id": 1047}, dummy_specs, "训练｜推荐投射")
        self.assertFalse(lhud._trough_hidden)
        self.assertEqual(lhud.trough_markup, "训练｜推荐投射")
        self.assertIn("apply_markup", lhud._calls)
        self.assertNotIn("hide_trough", lhud._calls)

        # 2) Windows 端：同步验证 _trough_hidden 切入/退出与 _set_windows_visible(hide_badges=False)
        whud = wfh.WindowsFloatingHUD.__new__(wfh.WindowsFloatingHUD)
        whud.diegetic_mode = True
        whud._scene_hidden = False
        whud._trough_hidden = False
        whud.trough_markup = "旧训练顶栏｜EV 40"
        whud._active_badge_specs = []
        whud._calls = []
        whud._cancel_deferred_hide = lambda: None
        whud._apply_current_markup = lambda sync_badges=True: whud._calls.append(("apply_markup", whud._trough_hidden))
        whud._schedule_prewarm_ycjm02 = lambda st: None
        whud.badge_pool = type("_Pool", (), {"hide_all": lambda self_p: whud._calls.append("pool_hide_all")})()

        whud._on_scene_badges_ready("story_choice", {"main_char_id": 1047}, dummy_specs, "")
        self.assertTrue(whud._trough_hidden)
        self.assertEqual(whud._calls[-1], ("apply_markup", True))

        whud._on_scene_badges_ready("ycjm02", {"main_char_id": 1047}, dummy_specs, "训练｜推荐投射")
        self.assertFalse(whud._trough_hidden)
        self.assertEqual(whud.trough_markup, "训练｜推荐投射")
        self.assertEqual(whud._calls[-1], ("apply_markup", False))

    def test_store_buy_state_110_and_reopen_zero_ycjm01_flicker(self):
        """实机商店购买全链路：进入购买态 110 立刻 hidden，切回状态 1 含 show_store=true（跨行内嵌 {}）仍保持 hidden，直至重开 store_view 直接回 store。"""
        st = live_coach.make_initial_state()
        st["ycjm_scene"] = "ycjm01"
        st["round"] = 7
        st["exp_round"] = 9
        st["active_ui_views"] = {
            "ui.view.education.chapter.blizzard.edu_chapter_blizzard_train_view",
            "ui.view.education.chapter.blizzard.edu_chapter_blizzard_store_view",
        }
        st["store_open"] = True
        st["edu_state_id"] = 1
        self.assertEqual(live_coach.compute_active_hud_view_mode(st), "store")

        seq = [
            "[12-31 00:53:33]:[INFO][EDU_MODEL]_SwitchState 进入状态:    110    {",
            "  buy_num = 1,",
            "}",
            "[12-31 00:53:33]:[INFO][UIManager] CloseUIView ui.view.education.chapter.blizzard.edu_chapter_blizzard_store_view",
            "[12-31 00:53:33]:[INFO][UIManager] OpenUIView ui.view.education.chapter.blizzard.edu_chapter_blizzard_effect_animation_popup_view",
            "[12-31 00:53:35]:[INFO][UIManager] CloseUIView ui.view.education.chapter.blizzard.edu_chapter_blizzard_effect_animation_popup_view",
            "[12-31 00:53:35]:[INFO][EDU_MODEL]_SwitchState 进入状态:    1    {",
            "  after_store_buy = true,",
            "  edu_common_effect_list = {},",
            "  show_store = true,",
            "  store_reopen_item_id = 31031,",
            "}",
        ]
        modes = []
        for ln in seq:
            ev = live_coach.update_ui_state_from_line(st, ln)
            modes.append(ev["mode"])
        self.assertTrue(all(m == "hidden" for m in modes), f"购买到重开前出现误切屏: {modes}")

        ev_reopen = live_coach.update_ui_state_from_line(
            st,
            "[12-31 00:53:35]:[INFO][UIManager] OpenUIView ui.view.education.chapter.blizzard.edu_chapter_blizzard_store_view",
        )
        self.assertEqual(ev_reopen["mode"], "store")

    def test_store_repeat_buy_keep_store_open_restores_store_without_reopen_event(self):
        """实机原地连买（_StepRepeatBuy）：进 110 瞬隐，切回状态 1/16 带 keep_store_open=true 后先挂货架同步锁防抢跑旧推荐 A，待紧跟的 edu_store_info 落地再一枪切回 store。"""
        st = live_coach.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["ycjm_scene"] = "ycjm01"
        st["round"] = 7
        st["exp_round"] = 9
        st["gold"] = 250
        st["store_items"] = [
            {"id": 31012, "num": 2, "price": 70, "orig_price": 70, "frozen": False, "restock_effect_pct": 15},
            {"id": 31039, "num": 2, "price": 30, "orig_price": 30, "frozen": False, "restock_effect_pct": 0},
        ]
        st["active_ui_views"] = {
            "ui.view.education.chapter.blizzard.edu_chapter_blizzard_train_view",
            "ui.view.education.chapter.blizzard.edu_chapter_blizzard_store_view",
        }
        st["store_open"] = True
        st["edu_state_id"] = 1
        self.assertEqual(live_coach.compute_active_hud_view_mode(st), "store")

        seq = [
            "[12-31 17:15:32]:[INFO][EDU_MODEL]_SwitchState 进入状态:    110    {",
            "  buy_num = 2,",
            "  store_item_id = 31012",
            "}",
            "[12-31 17:15:32]:[INFO][UIManager] OpenUIView 1092942 true ui.view.education.chapter.blizzard.edu_chapter_blizzard_effect_animation_popup_view",
            "[12-31 17:15:32]:[INFO][UIManager] CloseUIView 1093020 ui.view.education.chapter.blizzard.edu_chapter_blizzard_effect_animation_popup_view TipsRoot",
            "[12-31 17:15:32]:[INFO][EDU_MODEL]_SwitchState 离开状态:    110",
            "[12-31 17:15:32]:[INFO][EDU_MODEL]_SwitchState 进入状态:    1    {",
            "  after_store_buy = true,",
            "  edu_common_effect_list = {},",
            "  keep_store_open = true,",
            "  show_store = false,",
            "  store_reopen_item_id = 31012,",
            "}",
        ]
        # 模拟实机锁数据期间先到一包仅含 currency_list 的半包（钱扣成 110，货架仍是旧的 31012 x2）
        modes = []
        for idx_ln, ln in enumerate(seq):
            ev = live_coach.update_ui_state_from_line(st, ln)
            modes.append(ev["mode"])
            if idx_ln == 3:
                live_coach.update_state_from_token(
                    st,
                    "[EDU_MODEL] 更新育成数据 {\n  currency_list = { {key = 1,value = 110} }\n}",
                )
        # 进 110 到 keep_store_open=true 落地前全程保持 hidden，绝不闪出 ycjm01，也不在 edu_store_info 到达前抢跑显示旧货架 A
        self.assertTrue(all(m == "hidden" for m in modes), f"货架包到达前出现抢跑或误切屏: {modes}")
        self.assertEqual(st["gold"], 110)
        self.assertTrue(st["store_open"])
        self.assertGreater(float(st.get("_store_keep_open_sync_ts", 0.0) or 0.0), 0.0)
        self.assertIn(
            "ui.view.education.chapter.blizzard.edu_chapter_blizzard_store_view",
            st["active_ui_views"],
        )

        # 紧跟 UnlockData + 完整 edu_store_info 落地：立刻清零同步锁并切回 store，且货架已是最新态（31012 售罄）
        live_coach.update_ui_state_from_line(st, "[12-31 17:15:32]:[INFO][EDU_MODEL]UnlockData 解锁育成数据")
        live_coach.update_state_from_token(
            st,
            "[EDU_MODEL] 更新育成数据 {\n"
            "  currency_list = { {key = 1,value = 110} },\n"
            "  edu_store_info = {\n"
            "    cur_buy_cnt = 9,\n"
            "    edu_store_open_status = true,\n"
            "    item_restock_tbl = { {key = 31012,value = 2} },\n"
            "    items_data = {\n"
            "      [1] = { edu_item_id = 31012, edu_item_num = 0, edu_item_price = { {key = 1,value = 70} }, frozen = false, restock_item_effect_percent = 15 },\n"
            "      [2] = { edu_item_id = 31039, edu_item_num = 2, edu_item_price = { {key = 1,value = 30} }, frozen = false, restock_item_effect_percent = 0 }\n"
            "    }\n"
            "  }\n"
            "}",
        )
        self.assertEqual(float(st.get("_store_keep_open_sync_ts", 0.0) or 0.0), 0.0)
        self.assertEqual(live_coach.compute_active_hud_view_mode(st), "store")
        avail_ids = [it["id"] for it in st["store_items"] if it["num"] > 0]
        self.assertEqual(avail_ids, [31039])

        # 比赛日（edu_state_id == 16）原地连买（含超 16 行多行参数表）同样零闪现并在超时兜底/新货架落地后恢复 store
        st_m = live_coach.make_initial_state()
        st_m["chapter_cfg_id"] = 6
        st_m["ycjm_scene"] = "ycjm01"
        st_m["round_type"] = 0
        st_m["edu_state_id"] = 16
        st_m["store_open"] = True
        st_m["active_ui_views"] = {
            "ui.view.education.chapter.blizzard.edu_chapter_blizzard_train_view",
            "ui.view.education.chapter.blizzard.edu_chapter_blizzard_store_view",
        }
        m_seq = [
            "[12-31 17:16:00]:[INFO][EDU_MODEL]_SwitchState 进入状态:    110    {",
            "  buy_num = 1,",
            "}",
            "[12-31 17:16:01]:[INFO][EDU_MODEL]_SwitchState 进入状态:    16    {",
            "  after_store_buy = true,",
            "  edu_common_effect_list = {",
            *[f"    item_{k} = {k}," for k in range(20)],
            "  },",
            "  keep_store_open = true,",
            "  show_store = false,",
            "}",
        ]
        m_modes = [live_coach.update_ui_state_from_line(st_m, ln)["mode"] for ln in m_seq]
        self.assertTrue(all(m == "hidden" for m in m_modes), f"比赛日连买货架同步前误闪 match_ready/store: {m_modes}")
        self.assertTrue(st_m["store_open"])
        self.assertGreater(float(st_m.get("_store_keep_open_sync_ts", 0.0) or 0.0), 0.0)

        # 验证极端无后续货架包时的安全超时兜底：过期后自愈回到 store，不卡死 hidden
        st_m["_store_keep_open_sync_ts"] = time.monotonic() - 2.0
        self.assertEqual(live_coach.compute_active_hud_view_mode(st_m), "store")
        self.assertEqual(float(st_m.get("_store_keep_open_sync_ts", 0.0) or 0.0), 0.0)

        # 手动关闭商店后正常回到 match_ready
        ev_close = live_coach.update_ui_state_from_line(
            st_m,
            "[12-31 17:16:05]:[INFO][UIManager] CloseUIView 1094000 ui.view.education.chapter.blizzard.edu_chapter_blizzard_store_view NormalRoot",
        )
        self.assertEqual(ev_close["mode"], "match_ready")
        self.assertFalse(st_m["store_open"])

    def test_store_to_hidden_immediate_hide_skips_debounce_but_normal_keeps_80ms(self):
        """从 store 点击购买切入 hidden（状态 110）必须 0ms 立即隐藏，避免 80ms 拖尾盖住动画；普通场景仍走 80ms 防抖。"""
        hud = object.__new__(live_coach.FloatingHUD)
        hud._init_controller_base(hud_config={"diegetic_mode": True})
        hud._pending_hide_src_id = None
        hud.diegetic_mode = True
        hud.trough_markup = ""

        scheduled = []
        hidden_calls = []
        hud._schedule_timer_ms = lambda delay_ms, cb: (scheduled.append(delay_ms), len(scheduled))[1]
        hud._cancel_timer = lambda _tid: None
        hud._set_scene_hidden = lambda h, refresh_markup=True: (
            setattr(hud, "_scene_hidden", bool(h)),
            hidden_calls.append(bool(h)),
        )
        hud.hide_all_badges = lambda: None
        hud._consume_crowd_events = lambda _st: None
        hud._sync_profile_state_if_changed = lambda _st: None

        # 1) store -> hidden (状态 110)：0ms 瞬隐，不挂 80ms 定时器
        hud._active_view_mode = "store"
        hud._scene_hidden = False
        st_buy = {"edu_state_id": 110, "store_open": False, "ycjm_scene": "ycjm01", "active_ui_views": set()}
        hud._compute_view_mode = lambda _st: "hidden"
        hud.refresh_scene_overlay(st_buy)
        self.assertEqual(scheduled, [])
        self.assertEqual(hidden_calls, [True])
        self.assertTrue(hud._scene_hidden)

        # 2) ycjm01 -> hidden：仍走 80ms 防抖，不立刻隐藏
        hud._active_view_mode = "ycjm01"
        hud._scene_hidden = False
        hidden_calls.clear()
        st_norm = {"edu_state_id": 4, "store_open": False, "ycjm_scene": "ycjm01", "active_ui_views": set()}
        hud.refresh_scene_overlay(st_norm)
        self.assertEqual(scheduled, [live_coach.FloatingHUD.HIDE_DEBOUNCE_MS])
        self.assertEqual(hidden_calls, [])

    def test_weekday_shop_tip_and_items_share_single_plan_eval_and_cache(self):
        """平日商店热路径回归：extract_weekday_shop_items / format_weekday_shop_tip / badge 同状态共享缓存，只跑 1 次付费规划与 1 次岚山重排。"""
        from unittest import mock
        from ev import weekday_shop as ws

        ws._WEEKDAY_CASH_UNLOCK_CACHE.clear()
        ws._WEEKDAY_SHOP_ITEMS_CACHE.clear()

        state = live_coach.make_initial_state()
        state["round"] = 6
        state["exp_round"] = 8
        state["round_type"] = 1
        state["ps"] = 55
        state["gold"] = 420
        state["store_items"] = [
            {"id": 1151, "price": 0, "num": 1},
            {"id": 1001, "price": 60, "num": 1},
            {"id": 1101, "price": 120, "num": 1},
        ]
        strat = live_coach.load_strategy("training_flow")
        scored = [
            {
                "idx": 1,
                "name": "投篮",
                "score": 95.0,
                "cmd": {"idx": 1, "ps": -25, "fail_rate": 15, "mate_count": 2, "mate_ids": []},
            }
        ]

        orig_plan = ws.plan_weekday_paid_shop_items
        orig_order = ws.order_items_for_arashiyama_restock
        plan_calls = [0]
        order_calls = [0]

        def _counted_plan(*args, **kwargs):
            plan_calls[0] += 1
            return orig_plan(*args, **kwargs)

        def _counted_order(*args, **kwargs):
            order_calls[0] += 1
            return orig_order(*args, **kwargs)

        with mock.patch.object(ws, "plan_weekday_paid_shop_items", side_effect=_counted_plan), mock.patch.object(
            ws, "order_items_for_arashiyama_restock", side_effect=_counted_order
        ):
            items1 = ws.extract_weekday_shop_items(state, scored_cmds=scored, strategy=strat)
            tip1 = ws.format_weekday_shop_tip(state, best_ev=95.0, strategy=strat, scored_cmds=scored)
            items2 = ws.extract_weekday_shop_items(state, scored_cmds=scored, strategy=strat)
            badge1 = ws.extract_weekday_shop_badge(state, scored_cmds=scored, strategy=strat)

        self.assertEqual(plan_calls[0], 1, f"同状态不应重复执行 plan_weekday_paid_shop_items: {plan_calls[0]}")
        self.assertEqual(order_calls[0], 1, f"同状态不应重复执行 order_items_for_arashiyama_restock: {order_calls[0]}")
        self.assertEqual(items1, items2)
        self.assertIsInstance(tip1, str)
        self.assertIsInstance(badge1, str)

        # 清空缓存重算结果必须与缓存结果 100% 一致
        ws._WEEKDAY_CASH_UNLOCK_CACHE.clear()
        ws._WEEKDAY_SHOP_ITEMS_CACHE.clear()
        self.assertEqual(ws.extract_weekday_shop_items(state, scored_cmds=scored, strategy=strat), items1)
        self.assertEqual(ws.format_weekday_shop_tip(state, best_ev=95.0, strategy=strat, scored_cmds=scored), tip1)

    def test_badge_pill_sync_reveal_zero_pending_delay_under_gtk(self):
        """GTK3 贴身微窗隐藏后复显（含文案与尺寸变化）：走同步预绘当场显形，不再挂 14ms 延迟定时器。"""
        if sys.platform == "win32":
            self.skipTest("Linux GTK3 专属测试")
        try:
            import cairo
            import gi

            gi.require_version("Gtk", "3.0")
            gi.require_version("Gdk", "3.0")
            gi.require_version("Pango", "1.0")
            from gi.repository import Gdk, Gtk, Pango

            disp = Gdk.Display.get_default()
            if disp is None:
                self.skipTest("无可用 X11/Xvfb Display")
        except Exception as exc:
            self.skipTest(f"GTK3 环境不可用: {exc}")

        from linux_diegetic_hud import BadgePillWindow

        pill = BadgePillWindow(Gtk, Gdk, cairo, Pango, disp)
        rect = (0, 0, 1920, 1080)
        try:
            pill.show_at(rect=rect, rx=0.30, ry=0.50, style_key="best", left_markup="1买", right_markup="旧商品")
            while Gtk.events_pending():
                Gtk.main_iteration_do(False)

            pill.hide_pill()
            self.assertFalse(pill._visible)
            self.assertEqual(Gtk.Widget.get_opacity(pill.win), 0.0)

            # 改文案 + 改尺寸复显：应当场同步绘完并翻回 opacity=1.0，不进入 pending_reveal
            pill.show_at(
                rect=rect,
                rx=0.35,
                ry=0.52,
                style_key="second",
                left_markup="2买",
                right_markup="岚山补货后更长的新商品×2",
            )
            self.assertFalse(pill._pending_reveal)
            self.assertIsNone(pill._reveal_src_id)
            self.assertEqual(pill._drawn_sig, pill._render_sig)
            self.assertEqual(pill._drawn_size, pill._last_size)
            self.assertEqual(round(Gtk.Widget.get_opacity(pill.win), 2), 1.0)

            # 同内容再隐再显：保留 backing store，0 帧直接复显
            pill.hide_pill()
            pill.show_at(
                rect=rect,
                rx=0.35,
                ry=0.52,
                style_key="second",
                left_markup="2买",
                right_markup="岚山补货后更长的新商品×2",
            )
            self.assertFalse(pill._pending_reveal)
            self.assertIsNone(pill._reveal_src_id)
            self.assertEqual(round(Gtk.Widget.get_opacity(pill.win), 2), 1.0)
        finally:
            pill.destroy_cleanly()


if __name__ == "__main__":
    unittest.main()
