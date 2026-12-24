#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_win_tray.py — Windows 系统托盘（纯 Win32 ctypes）与控制台最小化托盘行为回归单测

在 Linux / CI 环境下可完整运行，覆盖：
1. NOTIFYICONDATAW 结构体字段布局、64-bit 安全指针与对齐尺寸；
2. 图标路径解析优先级与缺失回落；
3. 非 Windows 环境下 WinTrayIcon 优雅降级为安全 no-op；
4. 托盘右键菜单动态文案（暂停/开启悬浮角标）与 4 项命令/左键点击回调派发；
5. config/hud_config.json 新增配置项 `minimize_to_tray`（默认 True）规范化与磁盘持久化；
6. mock 托盘模式下 `_on_close()` 最小化到托盘（含首次气泡通知防重复）、`_restore_from_tray()` 唤起、
   `_on_close(force_quit=True)` 与开关关闭时真正退出并清理托盘图标（`tray.stop()`）；
7. 托盘回调通过 `root.after(0, ...)` 安全切回 Tk 主线程，绝不在后台线程直接触碰 Tk 控件。
"""

from __future__ import annotations

import ctypes
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (SRC_DIR, TESTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import coach_catalogs
from helpers import DummyHUD, DummyVar
import live_coach as lc
import platform_compat as pc
import storage_io
import win_launcher
import win_tray


class _FakeRoot:
    def __init__(self, timeline: list[str] | None = None) -> None:
        self.events: list[str] = []
        self.after_callbacks: list[tuple[int, object]] = []
        self._timeline = timeline

    def _rec(self, name: str) -> None:
        self.events.append(name)
        if self._timeline is not None:
            self._timeline.append(f"root.{name}")

    def withdraw(self) -> None:
        self._rec("withdraw")

    def deiconify(self) -> None:
        self._rec("deiconify")

    def lift(self) -> None:
        self._rec("lift")

    def focus_force(self) -> None:
        self._rec("focus_force")

    def destroy(self) -> None:
        self._rec("destroy")

    def after(self, ms: int, fn):
        self.after_callbacks.append((ms, fn))
        return f"job_{len(self.after_callbacks)}"

    def after_cancel(self, _job) -> None:
        pass


class _FakeTray:
    def __init__(self, available: bool = True, timeline: list[str] | None = None) -> None:
        self.available = available
        self.balloons: list[tuple[str, str]] = []
        self.stop_calls: int = 0
        self.events: list[str] = []
        self._timeline = timeline

    def show_balloon(self, title: str, message: str, timeout_ms: int = 4000) -> bool:
        self.balloons.append((title, message))
        self.events.append("show_balloon")
        if self._timeline is not None:
            self._timeline.append("tray.show_balloon")
        return True

    def stop(self) -> None:
        self.stop_calls += 1
        self.available = False
        self.events.append("stop")
        if self._timeline is not None:
            self._timeline.append("tray.stop")


class _FakeHUD(DummyHUD):
    def __init__(self, timeline: list[str] | None = None) -> None:
        super().__init__()
        self._timeline = timeline

    def close_cleanly(self, quit_main_loop: bool = False) -> None:
        self.calls.append(("close_cleanly", (quit_main_loop,)))
        if self._timeline is not None:
            self._timeline.append("hud.close_cleanly")


class _FakeMirror:
    def __init__(self, timeline: list[str] | None = None) -> None:
        self.closed = False
        self._timeline = timeline

    def close(self) -> None:
        self.closed = True
        if self._timeline is not None:
            self._timeline.append("mirror.close")


class TestWinTrayStructAndFallback(unittest.TestCase):
    def test_win32_pointer_types_and_notifyicondataw_layout(self) -> None:
        ptr_size = ctypes.sizeof(ctypes.c_void_p)
        wchar_size = ctypes.sizeof(ctypes.c_wchar)

        # 校验 64-bit 安全关键类型声明
        self.assertIs(win_tray.LRESULT, ctypes.c_ssize_t)
        self.assertIs(win_tray.WPARAM, ctypes.c_size_t)
        self.assertIs(win_tray.LPARAM, ctypes.c_ssize_t)
        self.assertIs(win_tray.HWND, ctypes.c_void_p)
        self.assertIs(win_tray.HICON, ctypes.c_void_p)
        self.assertIs(win_tray.HMENU, ctypes.c_void_p)
        self.assertIs(win_tray.HINSTANCE, ctypes.c_void_p)
        self.assertEqual(ctypes.sizeof(win_tray.LRESULT), ptr_size)
        self.assertEqual(ctypes.sizeof(win_tray.WPARAM), ptr_size)
        self.assertEqual(ctypes.sizeof(win_tray.LPARAM), ptr_size)

        # 校验 NOTIFYICONDATAW 字段顺序完整无缺漏
        field_names = [name for name, _ in win_tray.NOTIFYICONDATAW._fields_]
        self.assertEqual(
            field_names,
            [
                "cbSize",
                "hWnd",
                "uID",
                "uFlags",
                "uCallbackMessage",
                "hIcon",
                "szTip",
                "dwState",
                "dwStateMask",
                "szInfo",
                "_u",
                "szInfoTitle",
                "dwInfoFlags",
                "guidItem",
                "hBalloonIcon",
            ],
        )

        # 校验 64-bit 指针偏移自然对齐与精确结构尺寸（Windows 64-bit 下为 976 字节）
        nid_cls = win_tray.NOTIFYICONDATAW
        if ptr_size == 8:
            self.assertEqual(nid_cls.cbSize.offset, 0)
            self.assertEqual(nid_cls.hWnd.offset, 8)
            self.assertEqual(nid_cls.hIcon.offset, 32)
            self.assertEqual(nid_cls.hBalloonIcon.offset % 8, 0)
            expected_size = 976 + (128 + 256 + 64) * (wchar_size - 2)
            self.assertEqual(ctypes.sizeof(nid_cls), expected_size)
        elif ptr_size == 4:
            expected_size = 956 + (128 + 256 + 64) * (wchar_size - 2)
            self.assertEqual(ctypes.sizeof(nid_cls), expected_size)

        # 校验匿名联合体 uTimeout / uVersion 与宽字符串写入
        nid = nid_cls()
        nid.cbSize = ctypes.sizeof(nid_cls)
        nid.uTimeout = 4000
        self.assertEqual(nid.uVersion, 4000)
        nid.szTip = "HoopCoach · 实时军师"
        nid.szInfoTitle = "HoopCoach"
        nid.szInfo = "已最小化到托盘"
        self.assertEqual(nid.szTip, "HoopCoach · 实时军师")
        self.assertEqual(nid.szInfo, "已最小化到托盘")

    def test_resolve_tray_icon_path_priority_and_fallback(self) -> None:
        # 仓库默认可找到 packaging/assets/hoopcoach.ico
        repo_ico = win_tray.resolve_tray_icon_path(base_dir=ROOT_DIR)
        self.assertIsNotNone(repo_ico)
        self.assertTrue(repo_ico.endswith(os.path.join("packaging", "assets", "hoopcoach.ico")))

        with tempfile.TemporaryDirectory(prefix="hoopcoach_tray_ico_") as tmp_dir:
            # 空目录回落 None（Win32 端将回落 IDI_APPLICATION）
            self.assertIsNone(win_tray.resolve_tray_icon_path(base_dir=tmp_dir))

            # 同级 hoopcoach.ico（冻结包同级目录）命中
            sibling_ico = os.path.join(tmp_dir, "hoopcoach.ico")
            with open(sibling_ico, "wb") as f:
                f.write(b"ICO")
            self.assertEqual(win_tray.resolve_tray_icon_path(base_dir=tmp_dir), sibling_ico)

            # packaging/assets/hoopcoach.ico 优先级高于同级
            pkg_ico = os.path.join(tmp_dir, "packaging", "assets", "hoopcoach.ico")
            os.makedirs(os.path.dirname(pkg_ico), exist_ok=True)
            with open(pkg_ico, "wb") as f:
                f.write(b"ICO2")
            self.assertEqual(win_tray.resolve_tray_icon_path(base_dir=tmp_dir), pkg_ico)

    def test_non_windows_noop_graceful_degradation(self) -> None:
        with mock.patch.object(win_tray, "IS_WINDOWS", False):
            tray = win_tray.WinTrayIcon(base_dir=ROOT_DIR)
            self.assertFalse(tray.available)
            self.assertFalse(tray.start())
            self.assertFalse(tray.available)
            self.assertFalse(tray.show_balloon("标题", "正文"))
            self.assertFalse(tray.update_tooltip("新提示"))
            tray.stop()
            self.assertFalse(tray.available)

    def test_menu_items_and_command_dispatch(self) -> None:
        calls: list[str] = []
        hud_state = {"on": True}
        tray = win_tray.WinTrayIcon(
            base_dir=ROOT_DIR,
            on_show=lambda: calls.append("show"),
            on_toggle_hud=lambda: calls.append("toggle_hud"),
            on_open_dashboard=lambda: calls.append("open_dashboard"),
            on_feedback=lambda: calls.append("feedback"),
            on_quit=lambda: calls.append("quit"),
            is_hud_enabled=lambda: hud_state["on"],
        )

        # HUD 开启态菜单文案
        self.assertEqual(win_tray.MENU_ID_FEEDBACK, 1005)
        items_on = tray.build_menu_items()
        self.assertEqual(
            items_on,
            [
                (win_tray.MENU_ID_SHOW, "显示控制台"),
                (win_tray.MENU_ID_TOGGLE_HUD, "暂停悬浮角标"),
                (win_tray.MENU_ID_OPEN_DASHBOARD, "打开作战室网页"),
                (win_tray.MENU_ID_FEEDBACK, "反馈问题 / 提建议"),
                (None, None),
                (win_tray.MENU_ID_QUIT, "退出 HoopCoach"),
            ],
        )

        # HUD 暂停态动态切换为「开启悬浮角标」
        hud_state["on"] = False
        items_off = tray.build_menu_items()
        self.assertEqual(items_off[1], (win_tray.MENU_ID_TOGGLE_HUD, "开启悬浮角标"))

        # 菜单命令派发与未知命令容错
        self.assertTrue(tray.dispatch_menu_command(win_tray.MENU_ID_SHOW))
        self.assertTrue(tray.dispatch_menu_command(win_tray.MENU_ID_TOGGLE_HUD))
        self.assertTrue(tray.dispatch_menu_command(win_tray.MENU_ID_OPEN_DASHBOARD))
        self.assertTrue(tray.dispatch_menu_command(win_tray.MENU_ID_FEEDBACK))
        self.assertTrue(tray.dispatch_menu_command(win_tray.MENU_ID_QUIT))
        self.assertFalse(tray.dispatch_menu_command(9999))
        self.assertEqual(calls, ["show", "toggle_hud", "open_dashboard", "feedback", "quit"])

        # 向后兼容：旧调用方未传 on_feedback 时安全返回 False
        legacy_tray = win_tray.WinTrayIcon(base_dir=ROOT_DIR)
        self.assertFalse(legacy_tray.dispatch_menu_command(win_tray.MENU_ID_FEEDBACK))

        # 左键单击 / 双击（含高位非零 lParam）均触发 show 回调
        calls.clear()
        self.assertEqual(tray.handle_tray_mouse_message(win_tray.WM_LBUTTONUP), "show")
        self.assertEqual(tray.handle_tray_mouse_message(0x00010000 | win_tray.WM_LBUTTONDBLCLK), "show")
        self.assertEqual(calls, ["show", "show"])


class TestMinimizeToTrayConfigAndLauncher(unittest.TestCase):
    def _make_stub_app(self, *, minimize_to_tray: bool = True, tray_available: bool = True):
        timeline: list[str] = []
        app = object.__new__(win_launcher.LQSNCoachDesktopApp)
        app._test_timeline = timeline
        app.root = _FakeRoot(timeline=timeline)
        app.hud = _FakeHUD(timeline=timeline)
        app.mirror = _FakeMirror(timeline=timeline)
        app._closing = False
        app._tray_hint_shown = False
        app._hud_enabled_flag = True
        app._live_scan_poll_job = None
        app._dashboard_engine = None
        app._dashboard_monitor = None
        app._dashboard_srv = None
        app._tray_icon = _FakeTray(available=tray_available, timeline=timeline)
        app.var_minimize_to_tray = DummyVar(minimize_to_tray)
        app.var_hud_enabled = DummyVar(True)
        app.hud_cfg = lc.get_default_hud_config()
        app.hud_cfg["minimize_to_tray"] = minimize_to_tray
        return app

    def test_minimize_to_tray_config_default_and_persistence(self) -> None:
        default_cfg = lc.get_default_hud_config()
        self.assertTrue(default_cfg.get("minimize_to_tray"))

        with tempfile.TemporaryDirectory(prefix="hoopcoach_tray_cfg_") as tmp_dir:
            cfg_path = os.path.join(tmp_dir, "hud_config.json")
            orig_cat_file = coach_catalogs.HUD_CONFIG_FILE
            orig_lc_file = lc.HUD_CONFIG_FILE
            coach_catalogs.HUD_CONFIG_FILE = cfg_path
            lc.HUD_CONFIG_FILE = cfg_path
            storage_io.invalidate_hud_config_cache(cfg_path)
            try:
                # 初次读取默认 True
                loaded0 = lc.load_hud_config()
                self.assertTrue(loaded0["minimize_to_tray"])

                # 写入 False 后应持久保留
                loaded0["minimize_to_tray"] = False
                saved1 = lc.save_hud_config(loaded0)
                self.assertFalse(saved1["minimize_to_tray"])

                storage_io.invalidate_hud_config_cache(cfg_path)
                loaded1 = lc.load_hud_config()
                self.assertFalse(loaded1["minimize_to_tray"])

                # 修改其他字段再保存，不能抹掉 minimize_to_tray=False
                loaded1["strategy_name"] = "gacha_flow"
                lc.save_hud_config(loaded1)
                storage_io.invalidate_hud_config_cache(cfg_path)
                loaded2 = lc.load_hud_config()
                self.assertFalse(loaded2["minimize_to_tray"])
                self.assertEqual(loaded2["strategy_name"], "gacha_flow")

                # 控制台开关回调持久化
                app = self._make_stub_app(minimize_to_tray=True)
                app.hud_cfg = loaded2
                app.var_minimize_to_tray.set(True)
                app._on_toggle_minimize_to_tray()
                storage_io.invalidate_hud_config_cache(cfg_path)
                self.assertTrue(lc.load_hud_config()["minimize_to_tray"])
            finally:
                coach_catalogs.HUD_CONFIG_FILE = orig_cat_file
                lc.HUD_CONFIG_FILE = orig_lc_file
                storage_io.invalidate_hud_config_cache(cfg_path)

    def test_on_close_minimizes_to_tray_with_once_balloon_and_force_quit_stops_tray(self) -> None:
        app = self._make_stub_app(minimize_to_tray=True, tray_available=True)
        tray = app._tray_icon

        with mock.patch.object(pc, "IS_WINDOWS", True):
            # 第一次点 ×：隐藏主窗，保留 HUD 与日志镜像，发 1 次气泡通知
            app._on_close()
            self.assertFalse(app._closing)
            self.assertEqual(app.root.events, ["withdraw"])
            self.assertEqual(len(tray.balloons), 1)
            self.assertIn("最小化到托盘", tray.balloons[0][1])
            self.assertEqual(tray.stop_calls, 0)
            self.assertFalse(app.mirror.closed)
            self.assertEqual(app.hud.calls, [])

            # 从托盘唤起主窗：deiconify + lift + focus_force
            app._restore_from_tray()
            self.assertEqual(app.root.events, ["withdraw", "deiconify", "lift", "focus_force"])

            # 第二次点 ×：再次隐藏主窗，但不再重复弹气泡
            app._on_close()
            self.assertFalse(app._closing)
            self.assertEqual(app.root.events[-1], "withdraw")
            self.assertEqual(len(tray.balloons), 1)

            # 点托盘「退出 HoopCoach」-> force_quit=True：先销毁托盘图标再干净退出
            app._on_close(force_quit=True)
            self.assertTrue(app._closing)
            self.assertEqual(tray.stop_calls, 1)
            self.assertIsNone(app._tray_icon)
            self.assertTrue(app.mirror.closed)
            self.assertIn("destroy", app.root.events)
            self.assertTrue(any(c[0] == "close_cleanly" for c in app.hud.calls))
            # 验证清理顺序：tray.stop 严格先于 hud.close_cleanly、mirror.close 与 root.destroy
            tl = app._test_timeline
            self.assertLess(tl.index("tray.stop"), tl.index("hud.close_cleanly"))
            self.assertLess(tl.index("hud.close_cleanly"), tl.index("mirror.close"))
            self.assertLess(tl.index("mirror.close"), tl.index("root.destroy"))

    def test_on_close_exits_directly_when_disabled_or_non_windows(self) -> None:
        # 1) Windows 下关闭 minimize_to_tray 开关 -> 点 × 直接退出并停止托盘
        app_off = self._make_stub_app(minimize_to_tray=False, tray_available=True)
        tray_off = app_off._tray_icon
        with mock.patch.object(pc, "IS_WINDOWS", True):
            app_off._on_close()
        self.assertTrue(app_off._closing)
        self.assertEqual(tray_off.stop_calls, 1)
        self.assertIn("destroy", app_off.root.events)
        self.assertNotIn("withdraw", app_off.root.events)

        # 2) 非 Windows 环境 -> 点 × 照常直接退出
        app_linux = self._make_stub_app(minimize_to_tray=True, tray_available=True)
        tray_linux = app_linux._tray_icon
        with mock.patch.object(pc, "IS_WINDOWS", False):
            app_linux._on_close()
        self.assertTrue(app_linux._closing)
        self.assertEqual(tray_linux.stop_calls, 1)
        self.assertIn("destroy", app_linux.root.events)
        self.assertNotIn("withdraw", app_linux.root.events)

    def test_init_system_tray_routes_callbacks_via_root_after(self) -> None:
        captured_kwargs: dict = {}

        class _MockWinTrayIcon:
            def __init__(self, **kwargs):
                captured_kwargs.update(kwargs)
                self.available = False

            def start(self) -> bool:
                self.available = True
                return True

            def stop(self) -> None:
                self.available = False

        app = self._make_stub_app(minimize_to_tray=True, tray_available=False)
        app._tray_icon = None
        action_log: list[str] = []
        app._restore_from_tray = lambda: action_log.append("restore")
        app._on_toggle_hud = lambda: action_log.append("toggle_hud")
        app._on_open_dashboard = lambda: action_log.append("open_dashboard")
        app._on_open_feedback = lambda: action_log.append("open_feedback")
        orig_on_close = app._on_close
        app._on_close = lambda force_quit=False: action_log.append(f"close:{force_quit}")

        with mock.patch.object(pc, "IS_WINDOWS", True), mock.patch.object(
            win_launcher, "WinTrayIcon", _MockWinTrayIcon
        ):
            app._init_system_tray()

        self.assertIsNotNone(app._tray_icon)
        self.assertTrue(app._tray_icon.available)
        self.assertTrue(captured_kwargs["is_hud_enabled"]())
        app._hud_enabled_flag = False
        self.assertFalse(captured_kwargs["is_hud_enabled"]())

        # 触发托盘回调时不直接执行 UI 动作，而是全部排入 root.after(0, ...)
        captured_kwargs["on_show"]()
        captured_kwargs["on_toggle_hud"]()
        captured_kwargs["on_open_dashboard"]()
        captured_kwargs["on_feedback"]()
        captured_kwargs["on_quit"]()
        self.assertEqual(action_log, [])
        self.assertEqual(len(app.root.after_callbacks), 5)

        first_batch = list(app.root.after_callbacks)
        app.root.after_callbacks.clear()
        for ms, fn in first_batch:
            self.assertEqual(ms, 0)
            fn()
        self.assertEqual(
            action_log,
            ["restore", "toggle_hud", "open_dashboard", "restore", "close:True"],
        )

        # _open_feedback_from_tray 先唤起主窗，再延迟 60ms 打开反馈弹窗
        self.assertEqual(len(app.root.after_callbacks), 1)
        delay_ms, delay_fn = app.root.after_callbacks[0]
        self.assertEqual(delay_ms, 60)
        delay_fn()
        self.assertEqual(action_log[-1], "open_feedback")
        # 避免未使用告警
        self.assertIsNotNone(orig_on_close)


if __name__ == "__main__":
    unittest.main()
