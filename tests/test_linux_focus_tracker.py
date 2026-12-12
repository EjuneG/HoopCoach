#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_linux_focus_tracker.py — Linux 游戏焦点追踪器与 HUD 焦点显隐正交性单测
"""

from __future__ import annotations

import os
import sys
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT_DIR, os.path.join(ROOT_DIR, "src")):
    if p not in sys.path:
        sys.path.insert(0, p)

from linux_focus_tracker import (  # noqa: E402
    _COSMIC_STATE_ACTIVATED,
    _COSMIC_STATE_FULLSCREEN,
    _COSMIC_STATE_MINIMIZED,
    _EXT_WS_STATE_ACTIVE,
    _CosmicWaylandStateMachine,
    _pack_wl_string,
    _u32,
)


def _pack_u32_array(vals: list[int]) -> bytes:
    body = b"".join(_u32(v) for v in vals)
    return _u32(len(body)) + body


class TestCosmicWaylandStateMachine(unittest.TestCase):
    def _bootstrap_cosmic_sm(self) -> tuple[_CosmicWaylandStateMachine, int, int, int]:
        sm = _CosmicWaylandStateMachine(target_title="篮球少女：飞跃巅峰")
        sm.build_init_messages()
        reg_id = sm.reg_id
        assert reg_id is not None

        # 合成器广告 3 个关键全局协议
        sm.handle_message(reg_id, 0, _u32(52) + _pack_wl_string("ext_workspace_manager_v1") + _u32(1))
        sm.handle_message(reg_id, 0, _u32(49) + _pack_wl_string("zcosmic_toplevel_info_v1") + _u32(3))
        sm.handle_message(reg_id, 0, _u32(50) + _pack_wl_string("ext_foreign_toplevel_list_v1") + _u32(1))

        # wl_callback_1 done -> 绑定 ext_workspace_manager_v1
        cb1 = [oid for oid, t in sm.obj_types.items() if t == "wl_callback_1"][0]
        sm.handle_message(cb1, 0, _u32(0))
        self.assertTrue(sm.supported)

        # 工作区 1 (ws=1001, 非活跃) 与 工作区 3 (ws=1003, 活跃)
        assert sm.ws_mgr_id is not None
        sm.handle_message(sm.ws_mgr_id, 1, _u32(1001))
        sm.handle_message(1001, 1, _pack_wl_string("1"))
        sm.handle_message(1001, 3, _u32(0))
        sm.handle_message(sm.ws_mgr_id, 1, _u32(1003))
        sm.handle_message(1003, 1, _pack_wl_string("3"))
        sm.handle_message(1003, 3, _u32(_EXT_WS_STATE_ACTIVE))
        sm.handle_message(sm.ws_mgr_id, 2, b"")

        # wl_callback_2 done -> 绑定 cosmic_toplevel_info 与 foreign_toplevel_list
        cb2 = [oid for oid, t in sm.obj_types.items() if t == "wl_callback_2"][0]
        sm.handle_message(cb2, 0, _u32(0))

        # 广告游戏窗口 foreign handle = 2001
        assert sm.fl_id is not None
        sm.handle_message(sm.fl_id, 0, _u32(2001))
        sm.handle_message(2001, 2, _pack_wl_string("篮球少女：飞跃巅峰"))
        sm.handle_message(2001, 3, _pack_wl_string("steam_proton"))
        replies, _ = sm.handle_message(2001, 1, b"")
        self.assertEqual(len(replies), 1)  # 发出 get_cosmic_toplevel

        cid = sm.f_toplevels[2001]["c_id"]
        assert cid is not None
        sm.handle_message(cid, 8, _pack_u32_array([_COSMIC_STATE_ACTIVATED]))
        sm.handle_message(cid, 10, _u32(1003))
        assert sm.ci_id is not None
        sm.handle_message(sm.ci_id, 2, b"")  # done
        self.assertTrue(sm.ready)
        return sm, 1001, 1003, cid

    def test_game_active_on_current_workspace_and_hidden_on_switch(self):
        sm, ws1, ws3, cid = self._bootstrap_cosmic_sm()
        # 游戏在工作区 3 且获焦 -> True
        self.assertTrue(sm.is_game_active())

        # Super+1 切到工作区 1（即使游戏在工作区 3 仍保留 ACTIVATED 标记，也必须判为 False！）
        sm.handle_message(ws3, 3, _u32(0))
        sm.handle_message(ws1, 3, _u32(_EXT_WS_STATE_ACTIVE))
        sm.handle_message(sm.ws_mgr_id, 2, b"")
        self.assertFalse(sm.is_game_active())

        # Super+3 切回工作区 3 -> 瞬间恢复 True
        sm.handle_message(ws1, 3, _u32(0))
        sm.handle_message(ws3, 3, _u32(_EXT_WS_STATE_ACTIVE))
        sm.handle_message(sm.ws_mgr_id, 2, b"")
        self.assertTrue(sm.is_game_active())

        # 同工作区切去浏览器/终端（游戏失去 ACTIVATED）-> False
        sm.handle_message(cid, 8, _pack_u32_array([]))
        self.assertFalse(sm.is_game_active())

        # 游戏最小化 -> False
        sm.handle_message(cid, 8, _pack_u32_array([_COSMIC_STATE_ACTIVATED, _COSMIC_STATE_MINIMIZED]))
        self.assertFalse(sm.is_game_active())

        # 游戏恢复全屏激活 -> True
        sm.handle_message(cid, 8, _pack_u32_array([_COSMIC_STATE_ACTIVATED, _COSMIC_STATE_FULLSCREEN]))
        self.assertTrue(sm.is_game_active())

        # 游戏关闭 -> False，且发送 destroy 清理服务端句柄
        replies, committed = sm.handle_message(2001, 0, b"")
        self.assertTrue(committed)
        self.assertEqual(len(replies), 2)
        self.assertFalse(sm.is_game_active())

    def test_unsupported_compositor_falls_back_to_always_visible(self):
        sm = _CosmicWaylandStateMachine(target_title="篮球少女：飞跃巅峰")
        sm.build_init_messages()
        assert sm.reg_id is not None
        # 仅广告普通 wl_compositor，无 COSMIC toplevel 协议
        sm.handle_message(sm.reg_id, 0, _u32(1) + _pack_wl_string("wl_compositor") + _u32(5))
        cb1 = [oid for oid, t in sm.obj_types.items() if t == "wl_callback_1"][0]
        sm.handle_message(cb1, 0, _u32(0))
        self.assertFalse(sm.supported)
        self.assertTrue(sm.ready)
        self.assertTrue(sm.is_game_active())


class _FakePill:
    def __init__(self):
        self._visible = True
        self._closing = False
        self.hide_calls = 0

    def hide_pill(self):
        self._visible = False
        self.hide_calls += 1


class TestLinuxHudFocusOrthogonality(unittest.TestCase):
    """验证 FloatingHUD 的 _focus_hidden 与 _scene_hidden 正交解耦（无需真实 X11/GTK）。"""

    def _make_stub_hud(self):
        import linux_diegetic_hud as ldh

        hud = object.__new__(ldh.FloatingHUD)
        hud._closing = False
        hud._scene_hidden = False
        hud._focus_hidden = False
        hud._game_window_focused = True
        hud.follow_game_focus = True
        hud._pending_focus_hide_src_id = None
        hud._focus_tracker = None
        hud.diegetic_mode = True
        hud.drag_active = False
        hud._drag_ctrl = None
        hud.badge_pool = [_FakePill(), _FakePill()]
        hud._active_badge_specs = [{"key": "train_1", "markup": "EV 95"}]
        hud._live_scan_pill = _FakePill()
        hud._gdk_display = None
        hud.last_game_rect = (400, 200, 1706, 902)
        hud._last_rect_query_ts = 9999999999.0

        hud._calls = []
        hud._hide_overlay_offscreen = lambda clear_specs=False, hide_live_scan=False: hud._calls.append(
            ("hide_offscreen", clear_specs, hide_live_scan)
        )
        hud._apply_current_markup = lambda sync_badges=False: hud._calls.append(("apply_markup", sync_badges))
        hud._sync_live_scan_overlay = lambda force=False: hud._calls.append(("sync_live_scan", force))
        hud._schedule_timer_ms = lambda ms, cb: ("timer", ms, cb)
        hud._cancel_timer = lambda job: hud._calls.append(("cancel_timer", job[0]))
        return hud

    def test_focus_loss_preserves_specs_and_restores_on_refocus(self):
        hud = self._make_stub_hud()
        # 切出游戏 -> 挂 60ms 防抖计时器
        hud._handle_game_focus_change(False)
        self.assertIsNotNone(hud._pending_focus_hide_src_id)
        self.assertFalse(hud._focus_hidden)

        # 防抖到期 -> 隐藏至屏外且不清空 _active_badge_specs，同时隐藏实时跟拍胶囊
        hud._commit_deferred_focus_hide()
        self.assertTrue(hud._focus_hidden)
        self.assertTrue(hud._is_effectively_hidden())
        self.assertEqual(len(hud._active_badge_specs), 1)
        self.assertIn(("hide_offscreen", False, True), hud._calls)

        # 焦点隐藏期间，实时跟拍胶囊禁止展示
        allowed, rect = hud._live_scan_overlay_allowed(0, hud.last_game_rect, False)
        self.assertFalse(allowed)
        self.assertIsNone(rect)

        # 后台日志推送新角标规格：更新缓存但不弹窗，并确保角标保持隐藏
        hud._apply_badge_specs([{"key": "train_2", "markup": "EV 110"}])
        self.assertEqual(hud._active_badge_specs[0]["markup"], "EV 110")
        self.assertGreater(hud.badge_pool[0].hide_calls, 0)

        # 切回游戏 -> 0ms 立刻恢复显示并同步最新角标
        hud._calls.clear()
        hud._handle_game_focus_change(True)
        self.assertFalse(hud._focus_hidden)
        self.assertFalse(hud._is_effectively_hidden())
        self.assertIn(("apply_markup", True), hud._calls)
        self.assertIn(("sync_live_scan", True), hud._calls)

    def test_toggle_follow_game_focus_off_immediately_restores(self):
        hud = self._make_stub_hud()
        hud._game_window_focused = False
        hud._set_focus_hidden(True)
        self.assertTrue(hud._focus_hidden)

        hud._calls.clear()
        hud.set_follow_game_focus(False)
        self.assertFalse(hud._focus_hidden)
        self.assertIn(("apply_markup", True), hud._calls)


if __name__ == "__main__":
    unittest.main()
