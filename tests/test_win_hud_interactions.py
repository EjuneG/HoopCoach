#!/usr/bin/env python3
"""Windows 平台 HUD 交互、窗口几何、拖拽状态机与 Win32 截图安全回归单测。

（自原 test_win_feedback_bugfixes.py 按领域拆分迁入。）
"""

from __future__ import annotations

import ctypes
import os
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _d in (SRC_DIR, TESTS_DIR):
    if _d not in sys.path:
        sys.path.insert(0, _d)

from helpers import ensure_offscreen_tk_display  # noqa: E402


class _DummyTkRoot:
    def __init__(self, reqw: int = 280, reqh: int = 32):
        self._reqw = reqw
        self._reqh = reqh
        self._x = 0
        self._y = 0
        self.geoms: list[str] = []

    def update_idletasks(self) -> None:
        pass

    def winfo_reqwidth(self) -> int:
        return self._reqw

    def winfo_reqheight(self) -> int:
        return self._reqh

    def winfo_x(self) -> int:
        return self._x

    def winfo_y(self) -> int:
        return self._y

    def geometry(self, spec: str) -> None:
        self.geoms.append(spec)
        if spec.startswith("+"):
            parts = spec[1:].split("+")
            self._x = int(parts[0])
            self._y = int(parts[1])


class _DummyBadgePool:
    def __init__(self, *, visible_window: bool = False):
        self.windows = [types.SimpleNamespace(_visible=True)] if visible_window else []
        self.topmost_calls = 0
        self.apply_calls = 0

    def hide_all(self) -> None:
        pass

    def get_hwnds(self) -> set[int]:
        return set()

    def apply_specs(self, _specs, _rect) -> None:
        self.apply_calls += 1

    def ensure_topmost(self) -> None:
        self.topmost_calls += 1


def _make_stub_windows_hud(wfh, *, active_view_mode: str = "ycjm02", reqw: int = 280, reqh: int = 32, anchors=None):
    hud = object.__new__(wfh.WindowsFloatingHUD)
    hud._closing = False
    hud.drag_active = False
    hud.user_enabled = True
    hud.diegetic_mode = True
    hud.follow_game_focus = False
    hud._scene_hidden = False
    hud._scene_suppressed_by_config = False
    hud._in_scene_refresh = False
    hud._pending_hide_job = None
    hud._last_state = None
    hud._is_shown = True
    hud.collapsed = False
    hud._header_hwnd = 0
    hud._body_hwnd = 0
    hud._cached_game_hwnd = 0
    hud.last_game_rect = None
    hud.anchors = {} if anchors is None else anchors
    hud._top_slot_custom_offset = None
    hud._trough_custom_offset = None
    hud.custom_offset = None
    hud.manual_pos = None
    hud._active_badge_specs = []
    hud.badge_pool = _DummyBadgePool()
    hud._sync_live_scan_overlay = lambda *_a, **_kw: None
    hud._set_windows_visible = lambda *_a, **_kw: None
    hud._sync_body_geometry = lambda *_a, **_kw: None
    hud._active_view_mode = active_view_mode
    hud.root = _DummyTkRoot(reqw=reqw, reqh=reqh)
    return hud


class TestWinHudInteractions(unittest.TestCase):
    def test_win_launcher_initial_geometry_and_combobox_wheel_guard(self):
        import win_launcher as wl

        if wl.tk is None:
            self.skipTest("tkinter unavailable")

        ensure_offscreen_tk_display()
        app = None
        try:
            with (
                patch.object(wl.pc, "resolve_game_dirs", return_value=("", "")),
                patch.object(wl, "WindowsFloatingHUD", return_value=MagicMock(diegetic_mode=True)),
                patch.object(wl.LQSNCoachDesktopApp, "_prompt_first_time_dir", lambda self: None),
                patch.object(wl.LQSNCoachDesktopApp, "_start_check_updates", lambda self, silent=True: None),
            ):
                try:
                    app = wl.LQSNCoachDesktopApp()
                except Exception as exc:
                    if "display" in str(exc).lower() or "tclerror" in type(exc).__name__.lower():
                        self.skipTest(f"headless display unavailable: {exc}")
                    raise

                # 移到屏幕外完成真实布局测量与事件派发，避免测试闪烁抢焦点
                cur_size = app.root.geometry().split("+")[0]
                app.root.geometry(f"{cur_size}+10000+10000")
                app.root.update()

                _avail_w, avail_h = app._get_screen_work_area()
                if avail_h >= 780:
                    self.assertFalse(
                        bool(app._scroll_bar.winfo_ismapped()),
                        "常规桌面分辨率下初始窗口应完整展示首页卡片，无需出现滚动条",
                    )
                    btn_bottom = (
                        app.btn_open_dashboard.winfo_rooty()
                        - app._scroll_canvas.winfo_rooty()
                        + app.btn_open_dashboard.winfo_height()
                    )
                    self.assertLessEqual(
                        btn_bottom,
                        app._scroll_canvas.winfo_height() + 2,
                        "『打开作战室网页』按钮在初始窗口中必须无需滚动直接可见",
                    )

                # 验证鼠标滚轮划过中间三个下拉框时绝不篡改当前选中项
                strat_before = app.var_strategy.get()
                fstat_before = app.var_focus_stat.get()
                fbonus_before = app.var_focus_bonus.get()
                for cb in (app.cb_strategy, app.cb_focus_stat, app.cb_focus_bonus):
                    self.assertIsNotNone(cb)
                    res = app._on_combobox_mousewheel(
                        type("Ev", (), {"widget": cb, "delta": -120, "num": None})()
                    )
                    self.assertEqual(res, "break")
                    cb.event_generate("<MouseWheel>", delta=-120)
                    cb.event_generate("<MouseWheel>", delta=120)
                    app.root.update()

                self.assertEqual(app.var_strategy.get(), strat_before)
                self.assertEqual(app.var_focus_stat.get(), fstat_before)
                self.assertEqual(app.var_focus_bonus.get(), fbonus_before)

                # 当窗口被手动压矮需要滚动时，在中间下拉框上滚轮应顺畅滚动外层页面且仍不改值
                app.root.minsize(468, 400)
                app.root.geometry("520x420+10000+10000")
                app.root.update()
                app._sync_scroll_layout()
                app.root.update()
                y0 = app._scroll_canvas.yview()[0]
                app._on_combobox_mousewheel(
                    type("Ev", (), {"widget": app.cb_strategy, "delta": -120, "num": None})()
                )
                y1 = app._scroll_canvas.yview()[0]
                self.assertGreater(y1, y0)
                self.assertEqual(app.var_strategy.get(), strat_before)
        finally:
            if app is not None:
                try:
                    app._on_close(force_quit=True)
                except Exception:
                    app._closing = True
                    try:
                        app._cleanup_tk_resources()
                    except Exception:
                        pass
                app = None
                import gc
                gc.collect()

    def test_issue14_hud_controller_base_set_hud_config_in_initactor_without_attr_error(self):
        """Issue #14 回归：WindowsFloatingHUD 停在 initactor 时触发 set_hud_config 不得缺 _last_note_scan_badge。"""
        import hud_controller_base

        class _MinimalWinLikeHUD(hud_controller_base.HUDControllerBase):
            def __init__(self):
                self._init_controller_base(
                    hud_config={"diegetic_mode": True, "recommendations": {"note": True}},
                    note_markup_fn=lambda adv, scan_status_line="": f"NOTE:{adv['character']['short_name']}|{scan_status_line}",
                )
                self.headers = []
                self.markups = []

            def _update_header(self, header_markup: str) -> None:
                self.headers.append(header_markup)

            def set_markup(self, markup_str: str, **kwargs) -> None:
                self.markups.append(markup_str)

            def hide_all_badges(self) -> None:
                pass

            def _apply_current_markup(self, sync_badges=None) -> None:
                pass

            def sync_position_and_raise(self, force: bool = False, sync_badges=None):
                pass

        hud = _MinimalWinLikeHUD()
        self.assertEqual(hud._last_note_scan_badge, "")
        self.assertEqual(hud._last_note_scan_status, "")

        adv = {
            "character": {"id": 1022, "short_name": "测试球员", "best_pos": "SG"},
            "borrow_combos": [],
            "pure_own_combos": [],
            "equip_icon_items": [],
        }
        hud._active_view_mode = "initactor"
        hud.render_note_selection(adv, scan_badge="跟拍就绪", scan_status_line="已收录12张")
        self.assertEqual(hud._last_note_scan_badge, "跟拍就绪")
        self.assertEqual(hud._last_note_scan_status, "已收录12张")

        # 模拟外部修改 hud_config.json 触发 set_hud_config 热同步（不应抛 AttributeError）
        hud.set_hud_config({"diegetic_mode": True, "recommendations": {"note": True}})
        self.assertGreaterEqual(len(hud.headers), 2)
        self.assertEqual(hud._last_note_scan_badge, "跟拍就绪")
        self.assertIn("测试球员", hud.headers[-1])
        self.assertIn("已收录12张", hud.markups[-1])

    def test_issue14_screen_capture_win32_64bit_handles_safe_and_fallback(self):
        """Issue #14 runtime_error 回归：64 位 GDI 句柄不得炸 OverflowError 穿透 capture_game_frame，且清理不漏。"""
        import screen_capture

        cleaned = {"select": 0, "del_obj": 0, "del_dc": 0, "rel_dc": 0}

        class _FakeRect(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        class _FakePoint(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        class _FakeUser32:
            def GetWindowRect(self, _hwnd, ref):
                ref._obj.right, ref._obj.bottom = 1280, 720
                return 1

            def GetClientRect(self, _hwnd, ref):
                ref._obj.right, ref._obj.bottom = 1280, 720
                return 1

            def ClientToScreen(self, _hwnd, ref):
                ref._obj.x, ref._obj.y = 0, 0
                return 1

            def GetWindowDC(self, _hwnd):
                return 0xFFFFFFFF92011234

            def PrintWindow(self, _hwnd, _dc, _flag):
                raise ctypes.ArgumentError("argument 2: OverflowError: int too long to convert")

            def ReleaseDC(self, _hwnd, _dc):
                cleaned["rel_dc"] += 1
                return 1

        class _FakeGdi32:
            def CreateCompatibleDC(self, _dc):
                return 0xFFFFFFFF88001122

            def CreateCompatibleBitmap(self, _dc, _w, _h):
                return 0xFFFFFFFF77003344

            def SelectObject(self, _dc, _obj):
                cleaned["select"] += 1
                return 0xFFFFFFFF66005566

            def DeleteObject(self, _obj):
                cleaned["del_obj"] += 1
                return 1

            def DeleteDC(self, _dc):
                cleaned["del_dc"] += 1
                return 1

        fake_windll = types.SimpleNamespace(user32=_FakeUser32(), gdi32=_FakeGdi32())
        fake_wintypes = types.SimpleNamespace(
            RECT=_FakeRect,
            POINT=_FakePoint,
            DWORD=ctypes.c_ulong,
            LONG=ctypes.c_long,
            WORD=ctypes.c_ushort,
        )

        # 1) PrintWindow 内部报错必须被吞掉返回 None，同时完整释放 GDI 句柄
        with patch.object(screen_capture, "IS_WINDOWS", True), \
             patch.object(ctypes, "windll", fake_windll, create=True), \
             patch.object(ctypes, "wintypes", fake_wintypes, create=True):
            res = screen_capture._capture_windows_hwnd_printwindow(0x1234)
            self.assertIsNone(res)
            self.assertEqual(cleaned, {"select": 2, "del_obj": 1, "del_dc": 1, "rel_dc": 1})

            # 2) capture_game_frame 应顺利回退到 _capture_windows_hwnd_imagegrab 而非抛异常
            sentinel_img = screen_capture.Image.new("RGB", (640, 360), (80, 90, 100)) if screen_capture.Image else None
            with patch.object(screen_capture, "_capture_windows_hwnd_imagegrab", return_value=sentinel_img) as m_fb:
                out = screen_capture.capture_game_frame(hwnd=0x1234)
                if sentinel_img is not None:
                    self.assertIsNotNone(out)
                    m_fb.assert_called_once()

    def test_enter_training_hud_visibility_self_heal_and_topmost(self):
        """回归：进入训练(ycjm01 / ycjm02)时清理残留遮挡态，Windows HUD 具备显隐自愈与周期置顶保活。"""
        import edu_state_machine as esm
        import win_floating_hud as wfh

        # 1) 从加载/剧情进入育成主界面 ycjm01：自动清理残留 loading 与 edu_state_id=2，不卡在 hidden
        st = esm.make_initial_state()
        st["active_ui_views"] = {"ui.view.edu_train_loading_view", "ui.view.common_loading_view"}
        st["edu_state_id"] = 2
        st["train_anim_lock"] = False
        esm.update_ui_state_from_line(st, "[SceneMgr] SetActiveScene: ycjm01")
        self.assertEqual(esm.compute_active_hud_view_mode(st), "ycjm01")

        # 1b) 若剧情对话 story_view 仍处于活跃展示且 edu_state_id==2，切入 ycjm01 不得误清 story_view
        st_story = esm.make_initial_state()
        st_story["active_ui_views"] = {"ui.view.story_view", "ui.view.common_loading_view"}
        st_story["edu_state_id"] = 2
        esm.update_ui_state_from_line(st_story, "[SceneMgr] SetActiveScene: ycjm01")
        self.assertEqual(st_story["edu_state_id"], 2)
        self.assertIn("ui.view.story_view", st_story["active_ui_views"])

        # 2) 进入 6 选 1 训练界面 ycjm02（即使有残留 train_anim_lock / loading / edu_state_id=2）稳定返回 ycjm02
        st2 = esm.make_initial_state()
        st2["ycjm_scene"] = "ycjm01"
        st2["edu_state_id"] = 2
        st2["train_anim_lock"] = True
        st2["active_ui_views"] = {"ui.view.edu_train_loading_view"}
        esm.update_ui_state_from_line(st2, "[SceneMgr] SetActiveScene: ycjm02")
        self.assertFalse(st2["train_anim_lock"])
        self.assertEqual(esm.compute_active_hud_view_mode(st2), "ycjm02")

        # 3) CameraStack 提前切镜到 EduSceneCamera2-1 时同样清掉残留 edu_state_id=2
        st3 = esm.make_initial_state()
        st3["ycjm_scene"] = "ycjm01"
        st3["edu_state_id"] = 2
        esm.update_ui_state_from_line(st3, "[CameraStack]ResetBaseCamera: [EduSceneCamera1-1] => [EduSceneCamera2-1]")
        self.assertEqual(esm.compute_active_hud_view_mode(st3), "ycjm02")

        # 4) WindowsFloatingHUD.sync_position_and_raise 具备失步自愈与周期置顶保活
        hud = _make_stub_windows_hud(wfh, active_view_mode="hidden", reqw=260, reqh=30)
        hud._scene_hidden = True
        hud._last_state = st2
        hud.last_game_rect = (0, 0, 1920, 1080)
        hud._active_badge_specs = [{"left": "★", "right": "测试", "rx": 0.74, "ry": 0.3}]
        hud.badge_pool = _DummyBadgePool(visible_window=True)
        hud._compute_view_mode = esm.compute_active_hud_view_mode
        hud._resolve_effective_view_mode = lambda real_mode, _s=None: real_mode
        hud._uses_bottom_trough = lambda: False

        refreshed = []
        hud.refresh_scene_overlay = lambda s: refreshed.append(s)
        with patch.object(wfh, "IS_WINDOWS", False):
            hud.sync_position_and_raise(force=False)
        self.assertEqual(len(refreshed), 1, "当真实模式为 ycjm02 但 _scene_hidden=True 时应自动自愈重刷")

        hud._scene_hidden = False
        hud._active_view_mode = "ycjm02"
        with patch.object(wfh, "IS_WINDOWS", True), \
             patch.object(wfh, "win32_find_game_hwnd", return_value=12345), \
             patch.object(wfh, "win32_query_game_rect", return_value=(0, 0, 1920, 1080)):
            hud.sync_position_and_raise(force=False)
        self.assertEqual(hud.badge_pool.topmost_calls, 1, "可见状态下周期同步应保活角标 HWND_TOPMOST")

    def test_screen_capture_win32_sig_does_not_break_hud_game_rect(self):
        """回归：选器材页触发 screen_capture._configure_win32_capture_apis 后，platform_compat.win32_query_game_rect 不得因 LP_RECT 冲突返回 None。"""
        import platform_compat as pc
        import screen_capture as sc

        if not pc.IS_WINDOWS:
            self.skipTest("仅在 Windows 平台验证 user32 ctypes 签名兼容性")

        import ctypes.wintypes as wt
        self.assertIs(pc._RECT, wt.RECT)
        self.assertIs(pc._POINT, wt.POINT)

        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        sc._configure_win32_capture_apis(user32, gdi32)

        desktop_hwnd = int(user32.GetDesktopWindow())
        self.assertGreater(desktop_hwnd, 0)

        crect = pc._RECT()
        self.assertTrue(bool(user32.GetClientRect(desktop_hwnd, ctypes.byref(crect))))
        self.assertGreater(crect.right - crect.left, 100)
        pt = pc._POINT(0, 0)
        user32.ClientToScreen(desktop_hwnd, ctypes.byref(pt))

        class _CustomRect(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        r_custom = _CustomRect()
        self.assertTrue(bool(user32.GetWindowRect(desktop_hwnd, ctypes.byref(r_custom))))
        self.assertGreater(r_custom.right - r_custom.left, 100)

        with patch.object(pc, "win32_find_game_hwnd", return_value=desktop_hwnd):
            rect = pc.win32_query_game_rect()
        self.assertIsNotNone(rect)
        self.assertGreater(rect[2], 100)
        self.assertGreater(rect[3], 100)

    def test_hud_default_positions_initactor_centered_and_training_shifted_down(self):
        """回归：选人阶段弹窗默认水平居中；进入训练后置顶浮窗默认水平居中且竖直下移避开顶部金币栏。"""
        import hud_badges as hb
        import win_floating_hud as wfh

        top_slot = hb.DEFAULT_HUD_ANCHORS["top_bar_slot"]
        self.assertAlmostEqual(top_slot["rx"], 0.500, places=3)
        self.assertGreaterEqual(top_slot["ry"], 0.085)

        anchors = hb.load_ui_anchor_coords(coords_file="__nonexistent_coords__.json")
        hud = _make_stub_windows_hud(wfh, active_view_mode="initactor", reqw=400, reqh=32, anchors=anchors)
        with patch.object(wfh, "IS_WINDOWS", True), \
             patch.object(wfh, "win32_find_game_hwnd", return_value=12345), \
             patch.object(wfh, "win32_query_game_rect", return_value=(0, 0, 1920, 1080)):
            hud.sync_position_and_raise(force=True)
        self.assertEqual(hud.root._x, (1920 - 400) // 2)
        self.assertEqual(hud.root._y, 12)

        hud._active_view_mode = "ycjm02"
        hud.root = _DummyTkRoot(reqw=280, reqh=32)
        with patch.object(wfh, "IS_WINDOWS", True), \
             patch.object(wfh, "win32_find_game_hwnd", return_value=12345), \
             patch.object(wfh, "win32_query_game_rect", return_value=(0, 0, 1920, 1080)):
            hud.sync_position_and_raise(force=True)
        self.assertEqual(hud.root._x, (1920 - 280) // 2)
        self.assertGreater(hud.root._y, 70, "训练置顶浮窗顶边应明显低于顶部金币状态栏")
        self.assertLess(hud.root._y, 130, "训练置顶浮窗不应下移过多遮挡主画面")

    def test_hold_to_drag_state_machine_and_center_snap(self):
        """回归：140ms 静默零闪屏、520ms 先慢后快蓄力解锁、未满松手平滑退条回缩、解锁微弹、中线磁吸与松手绿闪。"""
        from hud_controller_base import HoldToDragController

        clock = [10.0]
        ctrl = HoldToDragController(now_fn=lambda: clock[0])

        # 1. 普通短点（<=140ms）松手：零进度、直接归 idle 不闪条
        ctrl.begin_press(500, 100, 400, 80)
        self.assertTrue(ctrl.is_arming())
        clock[0] = 10.12
        self.assertEqual(ctrl.get_visual_state()["progress"], 0.0)
        self.assertFalse(ctrl.finish_release())
        self.assertEqual(ctrl.phase, "idle")

        # 2. 半蓄力（300ms）松手：先慢后快蓄力中，松手进入平滑退条回缩（receding）而非瞬间闪灭
        clock[0] = 12.0
        ctrl.begin_press(500, 100, 400, 80)
        clock[0] = 12.30
        mid_prog = ctrl.get_visual_state()["progress"]
        self.assertGreater(mid_prog, 0.05)
        self.assertLess(mid_prog, 0.40)
        self.assertFalse(ctrl.finish_release())
        self.assertEqual(ctrl.phase, "receding")
        clock[0] = 12.39
        rec_prog = ctrl.get_visual_state()["progress"]
        self.assertGreater(rec_prog, 0.0)
        self.assertLess(rec_prog, mid_prog)
        clock[0] = 12.50
        self.assertEqual(ctrl.tick(), "recede_done")
        self.assertEqual(ctrl.phase, "idle")

        # 3. 蓄力中途移动超过容差（8px）立即取消
        clock[0] = 15.0
        ctrl.begin_press(500, 100, 400, 80)
        clock[0] = 15.10
        self.assertEqual(ctrl.update_pointer(520, 100), "cancelled")
        self.assertEqual(ctrl.phase, "idle")

        # 4. 完整长按 520ms 解锁 + 上浮微弹 + 中线磁吸 + 松手绿闪落锁
        clock[0] = 20.0
        ctrl.begin_press(500, 100, 400, 80)
        clock[0] = 20.53
        self.assertEqual(ctrl.tick(), "just_unlocked")
        self.assertTrue(ctrl.is_unlocked())
        clock[0] = 20.61
        self.assertLess(ctrl.get_visual_state()["unlock_pop_dy"], 0)

        nx, ny, snapped = ctrl.compute_drag_pos(
            500 + (826 - 400),
            100 + (150 - 80),
            (0, 0, 1920, 1080),
            280,
            32,
        )
        self.assertTrue(snapped)
        self.assertEqual(nx, 820)
        self.assertEqual(ny, 150)

        nx2, _ny2, snapped2 = ctrl.compute_drag_pos(
            500 + (600 - 400),
            100 + (150 - 80),
            (0, 0, 1920, 1080),
            280,
            32,
        )
        self.assertFalse(snapped2)
        self.assertEqual(nx2, 600)

        self.assertTrue(ctrl.finish_release())
        self.assertEqual(ctrl.phase, "saved_flash")
        self.assertGreater(ctrl.get_visual_state()["flash_alpha"], 0.5)
        clock[0] = 21.10
        self.assertEqual(ctrl.tick(), "flash_done")
        self.assertEqual(ctrl.phase, "idle")

    def test_hud_positions_normalization_resolution_scaling_and_reset(self):
        """回归：hud_positions 白名单规范化、跨分辨率等比还原与 reset_position 清空持久化。"""
        import coach_catalogs as cc
        import hud_badges as hb
        import win_floating_hud as wfh

        norm_cfg = cc._normalize_hud_config_dict({
            "hud_positions": {
                "top_bar_slot": {"rx": 0.25, "ry": 0.15},
                "initactor": {"rx": 1.5, "ry": -0.3},
                "unknown_slot": {"rx": 0.5, "ry": 0.5},
                "compact_card": {"rx": "bad", "ry": 0.2},
            }
        })
        hp = norm_cfg["hud_positions"]
        self.assertIn("top_bar_slot", hp)
        self.assertEqual(hp["top_bar_slot"], {"rx": 0.25, "ry": 0.15})
        self.assertEqual(hp["initactor"], {"rx": 0.98, "ry": 0.005})
        self.assertNotIn("unknown_slot", hp)
        self.assertNotIn("compact_card", hp)

        persisted_log: list[dict] = []
        anchors = hb.load_ui_anchor_coords(coords_file="__nonexistent_coords__.json")
        hud = _make_stub_windows_hud(wfh, active_view_mode="ycjm02", reqw=280, reqh=32, anchors=anchors)
        hud.hud_config = {"diegetic_mode": True, "hud_positions": {}}
        hud.on_positions_changed_cb = lambda pos: persisted_log.append(dict(pos))

        rel = hud._save_slot_position("top_bar_slot", 340, 146, (0, 0, 1920, 1080), 280, 32)
        self.assertIsNotNone(rel)
        self.assertAlmostEqual(rel["rx"], 0.25, places=3)
        self.assertAlmostEqual(rel["ry"], 0.15, places=3)
        self.assertEqual(len(persisted_log), 1)

        with patch.object(wfh, "IS_WINDOWS", True), \
             patch.object(wfh, "win32_find_game_hwnd", return_value=12345), \
             patch.object(wfh, "win32_query_game_rect", return_value=(0, 0, 2560, 1440)):
            hud.sync_position_and_raise(force=True)
        self.assertEqual(hud.root._x, 500)
        self.assertEqual(hud.root._y, 200)

        with patch.object(wfh, "IS_WINDOWS", True), \
             patch.object(wfh, "win32_find_game_hwnd", return_value=12345), \
             patch.object(wfh, "win32_query_game_rect", return_value=(0, 0, 2560, 1440)):
            hud.reset_position()
        self.assertEqual(hud.hud_config["hud_positions"], {})
        self.assertEqual(persisted_log[-1], {})
        self.assertEqual(hud.root._x, (2560 - 280) // 2)

    def test_hud_right_click_no_longer_toggles_diegetic_style(self):
        """回归：风格切换收归控制台，浮窗右键不再误触切换贴身/紧凑模式；仅紧凑模式右键折叠。"""
        import win_floating_hud as wfh

        hud = object.__new__(wfh.WindowsFloatingHUD)
        hud.diegetic_mode = True
        hud._active_view_mode = "ycjm02"
        hud.collapsed = False
        apply_calls = []
        hud._apply_current_markup = lambda *_a, **_kw: apply_calls.append(1)

        hud._on_header_right_click(None)
        self.assertTrue(hud.diegetic_mode)
        self.assertFalse(hud.collapsed)
        self.assertEqual(len(apply_calls), 0)

        hud._active_view_mode = "initactor"
        hud._on_header_right_click(None)
        self.assertTrue(hud.diegetic_mode)
        self.assertTrue(hud.collapsed)
        self.assertEqual(len(apply_calls), 1)
        hud._on_header_right_click(None)
        self.assertTrue(hud.diegetic_mode)
        self.assertFalse(hud.collapsed)
        self.assertEqual(len(apply_calls), 2)

        hud.diegetic_mode = False
        hud._active_view_mode = "ycjm02"
        hud._on_header_right_click(None)
        self.assertFalse(hud.diegetic_mode)
        self.assertTrue(hud.collapsed)
        self.assertEqual(len(apply_calls), 3)

    def test_windows_initactor_live_scan_dodge_and_topmost_order(self):
        """回归：Windows 选人配装 HUD 与跟拍胶囊同开时自动下移排开且跟拍胶囊始终最后置顶，杜绝压盖/瞬闪。"""
        import hud_badges as hb
        import win_floating_hud as wfh

        anchors = hb.load_ui_anchor_coords(coords_file="__nonexistent_coords__.json")
        hud = _make_stub_windows_hud(wfh, active_view_mode="initactor", reqw=560, reqh=180, anchors=anchors)
        z_order: list[str] = []

        class _DummyScanBadge:
            def __init__(self):
                self._visible = False
                self._closing = False
                self._last_box = None
                self.hwnd = 777

            def ensure_topmost(self):
                z_order.append("live_scan")

        hud._live_scan_badge = _DummyScanBadge()
        hud._set_windows_visible = lambda show_h, _show_b: z_order.append("main_header") if show_h else None

        # 1) 跟拍胶囊可见（中心 y=60, 底边 y=82）→ 选人卡自动下移至 82 + 8 = 90，且 Z 序 main_header -> live_scan
        hud._live_scan_badge._visible = True
        hud._live_scan_badge._last_box = (640, 38, 640, 44)
        with patch.object(wfh, "IS_WINDOWS", True), \
             patch.object(wfh, "win32_find_game_hwnd", return_value=12345), \
             patch.object(wfh, "win32_query_game_rect", return_value=(0, 0, 1920, 1080)):
            hud.sync_position_and_raise(force=True)
        self.assertEqual(hud.root._x, (1920 - 560) // 2)
        self.assertEqual(hud.root._y, 90)
        self.assertEqual(z_order, ["main_header", "live_scan"])

        # 2) 用户有手动拖拽槽位时保持用户位置不被自动避让改写
        hud.hud_config = {"hud_positions": {"initactor": {"rx": 0.1, "ry": 0.02}}}
        z_order.clear()
        with patch.object(wfh, "IS_WINDOWS", True), \
             patch.object(wfh, "win32_find_game_hwnd", return_value=12345), \
             patch.object(wfh, "win32_query_game_rect", return_value=(0, 0, 1920, 1080)):
            hud.sync_position_and_raise(force=True)
        self.assertLess(hud.root._y, 40)
        self.assertEqual(z_order, ["main_header", "live_scan"])

        # 3) 清除手动位置并关闭跟拍胶囊 → 选人卡平滑回到默认 y=12，且不再置顶已隐藏胶囊
        hud.hud_config = {"hud_positions": {}}
        hud._live_scan_badge._visible = False
        hud._live_scan_badge._last_box = None
        z_order.clear()
        with patch.object(wfh, "IS_WINDOWS", True), \
             patch.object(wfh, "win32_find_game_hwnd", return_value=12345), \
             patch.object(wfh, "win32_query_game_rect", return_value=(0, 0, 1920, 1080)):
            hud.sync_position_and_raise(force=True)
        self.assertEqual(hud.root._y, 12)
        self.assertEqual(z_order, ["main_header"])

        # 4) 局外过场/笔记背包 _scene_hidden=True 但用户开启 HUD 且跟拍激活 → 跟拍胶囊仍需保活置顶
        hud._scene_hidden = True
        hud._live_scan_badge._visible = True
        hud._live_scan_badge._last_box = (640, 38, 640, 44)
        z_order.clear()
        with patch.object(wfh, "IS_WINDOWS", True), \
             patch.object(wfh, "win32_find_game_hwnd", return_value=12345), \
             patch.object(wfh, "win32_query_game_rect", return_value=(0, 0, 1920, 1080)):
            hud.sync_position_and_raise(force=False)
        self.assertEqual(z_order, ["live_scan"])

    def test_linux_initactor_live_scan_dodge_z_order_and_idle_reposition(self):
        """回归：Linux 选人配装 HUD 与跟拍胶囊同开时不互抢 Z 序狂闪，自动下移排开且独立 160ms 刷出时即时避让。"""
        import hud_badges as hb
        import linux_diegetic_hud as ldh

        z_order: list[str] = []
        idle_callbacks: list[object] = []

        class _DummyGdkWin:
            def __init__(self, tag: str):
                self._tag = tag
                self.moved_to: list[tuple[int, int, int, int]] = []

            def move_resize(self, x: int, y: int, w: int, h: int) -> None:
                self.moved_to.append((x, y, w, h))

            def is_viewable(self) -> bool:
                return True

            def raise_(self) -> None:
                z_order.append(self._tag)

        class _DummyGtkWin:
            def __init__(self, tag: str, w: int = 560, h: int = 180):
                self._gdk = _DummyGdkWin(tag)
                self._pos = (680, 38)
                self._size = (w, h)
                self._visible = True

            def get_window(self):
                return self._gdk

            def get_position(self):
                return self._pos

            def get_size(self):
                return self._size

            def get_visible(self):
                return self._visible

            def show(self):
                self._visible = True

            def show_all(self):
                self._visible = True

            def move(self, x: int, y: int):
                self._pos = (x, y)

            def resize(self, w: int, h: int):
                self._size = (w, h)

            def get_allocation(self):
                return types.SimpleNamespace(width=self._size[0], height=self._size[1])

            def get_preferred_size(self):
                req = types.SimpleNamespace(width=self._size[0], height=self._size[1])
                return (req, req)

            def queue_draw(self):
                pass

        class _DummyGtkWidget:
            @staticmethod
            def set_opacity(_win, _op):
                pass

        hud = object.__new__(ldh.FloatingHUD)
        hud._init_controller_base(hud_config={"diegetic_mode": True})
        hud._closing = False
        hud._scene_hidden = False
        hud._focus_hidden = False
        hud._scene_suppressed_by_config = False
        hud._in_scene_refresh = False
        hud._pending_hide_src_id = None
        hud._last_state = None
        hud.drag_active = False
        hud._drag_ctrl = None
        hud.diegetic_mode = True
        hud._active_view_mode = "initactor"
        hud._last_pregame_card = None
        hud.equip_icons_data = []
        hud.full_markup = "选人配装"
        hud.custom_offset = None
        hud.manual_pos = None
        hud.trough_custom_offset = None
        hud.anchors = {}
        hud._active_badge_specs = []
        hud.badge_pool = []
        hud._gdk_display = None
        hud._main_visible_opacity = 1.0
        hud._main_pending_reveal = False
        hud._last_rect_query_ts = 1e18
        hud.last_game_rect = (0, 0, 1920, 1080)
        hud._query_game_rect = lambda: (0, 0, 1920, 1080)
        hud._on_size_allocate = lambda *_a, **_kw: None
        hud._cancel_main_reveal_timer = lambda: None
        hud.win = _DummyGtkWin("main", w=560, h=180)
        hud.Gtk = types.SimpleNamespace(Widget=_DummyGtkWidget)
        hud.GLib = types.SimpleNamespace(
            idle_add=lambda cb: (idle_callbacks.append(cb), len(idle_callbacks))[1],
            timeout_add=lambda _ms, _cb: 1,
            source_remove=lambda _sid: None,
        )

        scan_pill = types.SimpleNamespace(
            win=_DummyGtkWin("live_scan", w=640, h=44),
            _visible=False,
            _closing=False,
            _pending_reveal=False,
            _last_pos=(-8192, -8192),
            _last_size=(640, 44),
        )

        def _show_at(**_kw):
            scan_pill._visible = True
            scan_pill._last_pos = (640, 38)
            scan_pill._last_size = (640, 44)
            z_order.append("live_scan_show")

        def _hide_pill():
            scan_pill._visible = False
            scan_pill._last_pos = (-8192, -8192)

        scan_pill.show_at = _show_at
        scan_pill.hide_pill = _hide_pill
        hud._live_scan_pill = scan_pill

        fake_scan = {
            "kind": "note",
            "active": True,
            "phase_state": "scanning",
            "rainbow_count": 8,
            "red_count": 0,
            "min_rank": 6,
            "active_view": "formation_train_note_select_view",
        }

        # 1) 独立 160ms _sync_live_scan_overlay 首次拉起跟拍胶囊 → 触发 1 次合并 idle_add 重排选人卡
        with patch.object(hb, "read_active_live_scan_hud_state", return_value=fake_scan):
            hud._sync_live_scan_overlay()
        self.assertTrue(scan_pill._visible)
        self.assertEqual(len(idle_callbacks), 1)

        # 2) 执行 sync_position_and_raise（主循环稳态 400ms 拍）：选人卡自动下移至 38+44+8=90，且严格先 main 后 live_scan，零乒乓
        z_order.clear()
        with patch.object(hb, "read_active_live_scan_hud_state", return_value=fake_scan):
            idle_callbacks.pop(0)()
        self.assertEqual(hud.win.get_position(), ((1920 - 560) // 2, 90))
        self.assertEqual(z_order, ["main", "live_scan"])
        self.assertEqual(len(idle_callbacks), 0)

        # 3) 再次运行稳态 400ms sync_position_and_raise：2.5s 节流期内跳过多余 XRaiseWindow，过窗后仍严格先 main 后 live_scan 零乒乓
        z_order.clear()
        with patch.object(hb, "read_active_live_scan_hud_state", return_value=fake_scan):
            hud.sync_position_and_raise(force=False)
        self.assertEqual(z_order, [])

        hud._last_topmost_raise_ts = float(getattr(hud, "_last_topmost_raise_ts", 0.0)) - 3.0
        with patch.object(hb, "read_active_live_scan_hud_state", return_value=fake_scan):
            hud.sync_position_and_raise(force=False)
        self.assertEqual(z_order, ["main", "live_scan"])

        # 4) 跟拍结束胶囊隐藏 → 选人卡自动回到默认 y=38
        z_order.clear()
        with patch.object(hb, "read_active_live_scan_hud_state", return_value=None):
            hud.sync_position_and_raise(force=False)
        self.assertFalse(scan_pill._visible)
        self.assertEqual(hud.win.get_position(), ((1920 - 560) // 2, 38))
        self.assertEqual(z_order, ["main"])

    def test_linux_hide_overlay_offscreen_idempotent_zero_redraw(self):
        """回归：Linux HUD 已透明隐藏至离屏后，400ms 稳态周期不得反复 queue_draw / set_opacity。"""
        import linux_diegetic_hud as ldh

        draw_calls = []
        opacity_calls = []

        class _DummyWin:
            def __init__(self):
                self._pos = (100, 100)

            def get_position(self):
                return self._pos

            def move(self, x, y):
                self._pos = (x, y)

            def get_window(self):
                return None

            def queue_draw(self):
                draw_calls.append(1)

        hud = object.__new__(ldh.FloatingHUD)
        hud._closing = False
        hud._gdk_display = None
        hud._main_visible_opacity = 1.0
        hud._main_pending_reveal = False
        hud._main_reveal_target_size = None
        hud._active_badge_specs = []
        hud.badge_pool = []
        hud._live_scan_pill = None
        hud.win = _DummyWin()
        hud._cancel_main_reveal_timer = lambda: None
        hud._hide_live_scan_badge = lambda: None
        hud.Gtk = types.SimpleNamespace(
            Widget=types.SimpleNamespace(
                set_opacity=lambda _w, op: opacity_calls.append(op)
            )
        )

        # 首次隐藏：移至离屏、置 0 透明度并绘制一次
        hud._hide_overlay_offscreen(clear_specs=False, hide_live_scan=False)
        self.assertEqual(hud.win.get_position(), (-8192, -8192))
        self.assertEqual(len(draw_calls), 1)
        self.assertEqual(opacity_calls, [0.0])

        # 再次稳态调用：完全幂等，零多余重绘与透明度写属性
        hud._hide_overlay_offscreen(clear_specs=False, hide_live_scan=False)
        self.assertEqual(len(draw_calls), 1)
        self.assertEqual(opacity_calls, [0.0])

    def test_windows_topmost_throttle_and_hwnd_reuse(self):
        """回归：Windows 稳态 sync_position_and_raise 复用 game_hwnd 且 1.8s 内节流 ensure_topmost。"""
        import win_floating_hud as wfh

        hud = _make_stub_windows_hud(wfh, active_view_mode="ycjm02", reqw=260, reqh=30)
        hud._scene_hidden = False
        hud.last_game_rect = (0, 0, 1920, 1080)
        hud._active_badge_specs = [{"left": "★", "right": "测试", "rx": 0.74, "ry": 0.3}]
        hud.badge_pool = _DummyBadgePool(visible_window=True)
        hud._uses_bottom_trough = lambda: False

        seen_hwnds = []

        def _fake_query_rect(*_a, **kw):
            seen_hwnds.append(kw.get("hwnd"))
            return (0, 0, 1920, 1080)

        with patch.object(wfh, "IS_WINDOWS", True), \
             patch.object(wfh, "win32_find_game_hwnd", return_value=54321), \
             patch.object(wfh, "win32_query_game_rect", side_effect=_fake_query_rect):
            hud.sync_position_and_raise(force=False)
            hud.sync_position_and_raise(force=False)
            self.assertEqual(seen_hwnds, [54321, 54321])
            self.assertEqual(hud.badge_pool.topmost_calls, 1, "1.8s 节流期内不应重复全池 SetWindowPos")
            hud._last_topmost_ts -= 2.0
            hud.sync_position_and_raise(force=False)
            self.assertEqual(hud.badge_pool.topmost_calls, 2, "超过 1.8s 兜底间隔后应恢复保活置顶")


if __name__ == "__main__":
    unittest.main()
