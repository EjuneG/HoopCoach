#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
win_floating_hud.py — Windows 平台免依赖置顶悬浮窗（Tkinter + Win32 API 双窗分层）

职责：
1. 继承 `hud_controller_base.HUDControllerBase`，复用全部平台无关的场景渲染、14 场景路由、
   预判切屏状态机与实时跟拍胶囊同步逻辑；
2. 仅保留 Windows Tkinter 窗口管理、Win32 分层抗锯齿角标池 (`Win32BadgePool`)、
   25ms 纯只读指针轮询与 Pango→Tk Text 轻量绘制适配；
3. 严守单向 DAG：零反向导入 `live_coach` / `equipment_advisor` / `skill_advisor`。
"""

from __future__ import annotations

import ctypes
import html
import os
import re
import sys
from typing import Callable, Optional

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

try:
    import hud_badges
    from hud_controller_base import HUDControllerBase
    from platform_compat import (
        IS_WINDOWS,
        win32_apply_overlay_styles,
        win32_ensure_topmost,
        win32_find_game_hwnd,
        win32_is_foreground_in,
        win32_query_cursor_and_lbutton,
        win32_query_game_rect,
    )
    import storage_io
    from win_diegetic_hud import PIL_AVAILABLE, Win32BadgePool, Win32LayeredBadgeWindow
except ImportError:  # pragma: no cover
    from src import hud_badges, storage_io
    from src.hud_controller_base import HUDControllerBase
    from src.platform_compat import (
        IS_WINDOWS,
        win32_apply_overlay_styles,
        win32_ensure_topmost,
        win32_find_game_hwnd,
        win32_is_foreground_in,
        win32_query_cursor_and_lbutton,
        win32_query_game_rect,
    )
    from src.win_diegetic_hud import PIL_AVAILABLE, Win32BadgePool, Win32LayeredBadgeWindow


class _TkGLibShim:
    def __init__(self, root):
        self._root = root

    def timeout_add(self, interval_ms: int, callback):
        def _tick():
            try:
                keep_going = callback()
            except Exception as exc:
                storage_io.log_throttled_error("win_floating_hud.glib_timeout", exc)
                keep_going = True
            if keep_going is not False:
                try:
                    self._root.after(interval_ms, _tick)
                except Exception:
                    pass

        self._root.after(interval_ms, _tick)

    def idle_add(self, callback, *args):
        try:
            self._root.after(1, lambda: callback(*args))
        except Exception:
            pass


class _TkGtkShim:
    def __init__(self, root):
        self._root = root

    def events_pending(self) -> bool:
        return False

    def main_iteration(self):
        try:
            self._root.update_idletasks()
        except Exception:
            pass

    def main(self):
        self._root.mainloop()


class WindowsFloatingHUD(HUDControllerBase):
    """
    Windows 平台专用的置顶半透明悬浮窗（Python 标准库 tkinter + ctypes.windll.user32）：
    - 无需安装 GTK3 / PyGObject 等任何第三方库
    - 支持两种挂载模式：独立运行（自建 tk.Tk）或嵌入桌面控制台（作为 master 的 tk.Toplevel）
    - 默认开启「仅游戏窗口在前台时显示」：切微信/浏览器/终端或游戏最小化时瞬间自动隐身
    - 双窗分层设计：
      * 顶栏窗口 (self.root)：支持鼠标左键拖拽、右键一键折叠/展开，不抢焦点、不占任务栏
      * 正文窗口 (self.body_win)：紧贴顶栏正下方，设 WS_EX_TRANSPARENT 100% 鼠标点击穿透
    """

    _append_equip_summary_to_note_markup = True
    BADGE_POOL_SIZE = 14
    HIDE_DEBOUNCE_MS = 80

    def __init__(
        self,
        strategy: dict,
        auto_play: bool,
        stat_names: dict,
        get_whistle_step_fn,
        note_markup_fn,
        hud_config: Optional[dict] = None,
        master=None,
        follow_game_focus: bool = True,
        diegetic_mode: Optional[bool] = None,
        *,
        anchors: Optional[dict] = None,
        compute_view_mode_fn: Optional[Callable] = None,
        format_turn_header_fn: Optional[Callable] = None,
        format_weekday_tips_fn: Optional[Callable] = None,
        format_weekday_shop_tip_fn: Optional[Callable] = None,
        extract_weekday_shop_badge_fn: Optional[Callable] = None,
        check_synergy_fn: Optional[Callable] = None,
        get_char_role_tags_fn: Optional[Callable] = None,
        store_item_catalog: Optional[dict] = None,
    ):
        import tkinter as tk

        if IS_WINDOWS and master is None:
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except Exception:
                pass

        self._init_controller_base(
            strategy=strategy,
            auto_play=auto_play,
            stat_names=stat_names,
            hud_config=hud_config,
            anchors=anchors,
            get_whistle_step_fn=get_whistle_step_fn,
            note_markup_fn=note_markup_fn,
            compute_view_mode_fn=compute_view_mode_fn,
            format_turn_header_fn=format_turn_header_fn,
            format_weekday_tips_fn=format_weekday_tips_fn,
            format_weekday_shop_tip_fn=format_weekday_shop_tip_fn,
            extract_weekday_shop_badge_fn=extract_weekday_shop_badge_fn,
            check_synergy_fn=check_synergy_fn,
            get_char_role_tags_fn=get_char_role_tags_fn,
            store_item_catalog=store_item_catalog,
        )

        self.tk = tk
        self._owns_root = master is None

        self.pil_available = bool(PIL_AVAILABLE)
        want_diegetic = (
            bool(self.hud_config.get("diegetic_mode", True))
            if diegetic_mode is None
            else bool(diegetic_mode)
        )
        # 缺少 Pillow 时优雅降级为紧凑浮窗模式
        self.diegetic_mode = bool(want_diegetic and self.pil_available)

        self.follow_game_focus = bool(follow_game_focus)
        self.user_enabled = True
        self._is_shown = True

        # 主根窗 = 紧凑顶栏 / 贴身模式单行状态胶囊（可拖拽、可右键切换、不抢焦点）
        self.root = tk.Tk() if master is None else tk.Toplevel(master)
        self.root.title("HoopCoach · 实时军师 HUD")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 0.94)
        self.root.configure(bg="#f59e0b")

        # 独立正文子窗 = 100% 鼠标点击穿透
        self.body_win = tk.Toplevel(self.root)
        self.body_win.title("HoopCoach HUD 正文")
        self.body_win.overrideredirect(True)
        self.body_win.attributes("-topmost", True)
        self.body_win.attributes("-alpha", 0.90)
        self.body_win.configure(bg="#f59e0b")

        # 方案 A 原生抗锯齿分层穿透角标池（14 枚，支持双轨分栏）+ 1 枚独立跟拍状态胶囊（解耦育成与跟拍）
        self.badge_pool = Win32BadgePool(size=self.BADGE_POOL_SIZE)
        self._live_scan_badge = Win32LayeredBadgeWindow()
        self._pending_hide_job = None
        self.trough_markup = "待命｜进入选人或育成自动贴标"
        self._top_slot_custom_offset = None
        self._trough_custom_offset = None
        self.on_diegetic_changed_cb = None

        self.GLib = _TkGLibShim(self.root)
        self.Gtk = _TkGtkShim(self.root)

        self.collapsed = False
        self.full_markup = ""
        self.tip_markup = ""
        self.mini_markup = "<span foreground='#fbbf24' weight='bold'>🏀 HoopCoach 待命中...</span>"
        self.custom_offset = None
        self.manual_pos = None
        self.drag_active = False
        self.drag_start_root = (0, 0)
        self.drag_start_win = (0, 0)
        self.last_game_rect = None
        self.on_auto_scan_cb = None
        self.on_focus_changed_cb = None

        self._prewarm_job = None
        self._prev_win32_btn1 = False
        self._cached_game_hwnd = 0
        self._header_hwnd = 0
        self._body_hwnd = 0

        # 顶栏布局
        self.header_inner = tk.Frame(self.root, bg="#1e293b", bd=0, highlightthickness=0)
        self.header_inner.pack(fill="both", expand=True, padx=2, pady=(2, 1))

        self.header_text = tk.Text(
            self.header_inner,
            bg="#1e293b",
            fg="#f8fafc",
            font=("Microsoft YaHei UI", 10),
            bd=0,
            highlightthickness=0,
            wrap="none",
            height=1,
            width=46,
            padx=8,
            pady=4,
            cursor="fleur",
        )
        self.header_text.pack(fill="x", expand=True)
        self.header_text.bind("<ButtonPress-1>", self._on_header_press)
        self.header_text.bind("<ButtonRelease-1>", self._on_header_release)
        self.header_text.bind("<B1-Motion>", self._on_header_motion)
        self.header_text.bind("<ButtonPress-3>", self._on_header_right_click)

        # 正文布局（独立穿透窗）
        self.body_inner = tk.Frame(self.body_win, bg="#121726", bd=0, highlightthickness=0)
        self.body_inner.pack(fill="both", expand=True, padx=2, pady=(0, 2))

        self.body_text = tk.Text(
            self.body_inner,
            bg="#121726",
            fg="#e2e8f0",
            font=("Microsoft YaHei UI", 10),
            bd=0,
            highlightthickness=0,
            wrap="word",
            height=4,
            width=46,
            padx=10,
            pady=6,
            cursor="arrow",
        )
        self.body_text.pack(fill="both", expand=True)

        # 绑定 Win32 不抢焦点 + 正文穿透扩展样式
        self.root.update_idletasks()
        self.body_win.update_idletasks()
        self._header_hwnd = win32_apply_overlay_styles(self.root, click_through=False)
        self._body_hwnd = win32_apply_overlay_styles(self.body_win, click_through=True)

        mode_str = "实时军师"
        self._update_header(f"<span weight='bold' foreground='#fbbf24'>🏀 HoopCoach · {mode_str}</span>")
        init_body = "<span foreground='#cbd5e1'>⏳ 监听中，进入选人或育成自动刷新</span>"
        init_tip = "<span foreground='#94a3b8'>按住顶栏拖动  ·  右键折叠/切模式  ·  正文鼠标穿透</span>"
        self.set_markup(init_body, mini_summary="🏀 HoopCoach 待命", tip_markup=init_tip)
        self.sync_position_and_raise(force=True)
        self.GLib.timeout_add(150, self.sync_position_and_raise)
        if IS_WINDOWS:
            self.GLib.timeout_add(25, self._poll_win32_pointer)

    # ── 平台薄适配钩子实现 ──

    def _schedule_timer_ms(self, delay_ms: int, callback: Callable):
        return self.root.after(delay_ms, callback)

    def _cancel_timer(self, job) -> None:
        self.root.after_cancel(job)

    def _on_hud_config_applied(self, new_cfg: dict) -> None:
        if "diegetic_mode" in new_cfg:
            self.diegetic_mode = bool(new_cfg["diegetic_mode"] and self.pil_available)
            if not self.diegetic_mode:
                self.hide_all_badges()

    def _cancel_deferred_hide(self) -> None:
        job = getattr(self, "_pending_hide_job", None)
        if job is not None:
            self._pending_hide_job = None
            try:
                self._cancel_timer(job)
            except Exception:
                pass

    def _set_scene_hidden(self, hidden: bool) -> None:
        if not hidden:
            self._cancel_deferred_hide()
        self._scene_hidden = bool(hidden)
        if self._scene_hidden:
            self.hide_all_badges()
            self.sync_position_and_raise(force=True)

    def _commit_deferred_hide(self) -> bool:
        self._pending_hide_job = None
        if getattr(self, "_closing", False):
            return False
        if self._active_view_mode == "hidden" or getattr(self, "_scene_suppressed_by_config", False):
            self._set_scene_hidden(True)
        return False

    def _on_scene_hidden(self) -> None:
        if self._scene_hidden:
            self._cancel_deferred_hide()
            self.hide_all_badges()
            return
        if getattr(self, "_closing", False):
            self._set_scene_hidden(True)
            return
        # 80ms 隐藏防抖：合并过场毫秒级 SHOW<->HIDDEN 瞬闪，对齐 Linux 端体验
        if getattr(self, "_pending_hide_job", None) is None:
            try:
                self._pending_hide_job = self._schedule_timer_ms(
                    self.HIDE_DEBOUNCE_MS,
                    self._commit_deferred_hide,
                )
            except Exception:
                self._pending_hide_job = None
                self._set_scene_hidden(True)

    def _on_scene_initactor(self, note_enabled: bool) -> None:
        if not note_enabled:
            self._on_scene_hidden()
            return
        self._cancel_deferred_hide()
        self._scene_hidden = False
        self.hide_all_badges()
        self._apply_current_markup()

    def _on_scene_badges_ready(self, mode: str, state: dict, specs: list[dict], trough_line: str) -> None:
        self._cancel_deferred_hide()
        self._scene_hidden = False
        self._active_badge_specs = list(specs or [])
        if trough_line:
            self.trough_markup = trough_line
        if not self.diegetic_mode:
            self.badge_pool.hide_all()
        self._apply_current_markup()
        if self.diegetic_mode and (
            mode == "ycjm01" or (mode == "weekend_main" and bool(state.get("weekend_train")))
        ):
            self._schedule_prewarm_ycjm02(state)

    def _on_scene_fallback(self, mode: str, state: dict) -> None:
        self._cancel_deferred_hide()
        self._scene_hidden = False
        self._apply_current_markup()

    def _live_scan_overlay_allowed(
        self,
        game_hwnd: int,
        rect: Optional[tuple[int, int, int, int]],
        force: bool,
    ) -> tuple[bool, Optional[tuple[int, int, int, int]]]:
        if not self.user_enabled or not rect:
            return False, None
        if IS_WINDOWS and self.follow_game_focus:
            if not game_hwnd:
                return False, None
            allowed = {game_hwnd}
            if self._header_hwnd:
                allowed.add(self._header_hwnd)
            if self._body_hwnd:
                allowed.add(self._body_hwnd)
            allowed.update(self.badge_pool.get_hwnds())
            if self._live_scan_badge.hwnd:
                allowed.add(self._live_scan_badge.hwnd)
            if not win32_is_foreground_in(allowed):
                return False, None
        return True, rect

    def _is_live_scan_badge_visible(self) -> bool:
        return bool(getattr(self._live_scan_badge, "_visible", False))

    def _show_live_scan_badge(
        self,
        spec: dict,
        rect: tuple[int, int, int, int],
        scan_state: dict,
    ) -> None:
        content_rect = hud_badges.compute_game_content_box(rect) or rect
        self._live_scan_badge.show_spec(spec, content_rect)

    def _hide_live_scan_badge(self) -> None:
        self._live_scan_badge.hide()

    def _finish_rendered_scene(
        self,
        markup_str: str,
        *,
        mini_summary: str,
        tip_markup: str = "",
        trough_summary: Optional[str] = None,
        equip_icons: Optional[list] = None,
        refresh_state: Optional[dict] = None,
    ) -> None:
        self.set_markup(
            markup_str,
            mini_summary=mini_summary,
            equip_icons=equip_icons,
            tip_markup=tip_markup,
        )
        # 仅在选技能等需要立即同步角标的场景或显式要求时刷新（保持与原 WindowsFloatingHUD 一致）
        if refresh_state is not None and self._active_view_mode == "skill_choice":
            self.refresh_scene_overlay(refresh_state)

    def render_skill_choice(self, state: dict, skill_evals: list) -> None:
        super().render_skill_choice(state, skill_evals)
        self.refresh_scene_overlay(state)

    # ── Windows 平台专属窗口管理、拖拽与预热 ──

    def _is_native_slot_mode(self) -> bool:
        return bool(self.diegetic_mode and self._active_view_mode != "initactor")

    def set_diegetic_mode(self, enabled: bool) -> bool:
        """一键热切「✨ 原生贴身角标 / 📋 紧凑浮窗」；若缺少 Pillow 自动降级返回 False。"""
        want = bool(enabled)
        if want and not self.pil_available:
            self.diegetic_mode = False
            self.hide_all_badges()
            self._apply_current_markup()
            return False
        self.diegetic_mode = want
        if not self.diegetic_mode:
            self.collapsed = False
            self.hide_all_badges()
        if self._last_state is not None:
            self.refresh_scene_overlay(self._last_state)
        else:
            self._apply_current_markup()
        if callable(self.on_diegetic_changed_cb):
            try:
                self.on_diegetic_changed_cb(self.diegetic_mode)
            except Exception as exc:
                storage_io.log_throttled_error("win_floating_hud.on_diegetic_changed", exc)
        return self.diegetic_mode

    def set_follow_game_focus(self, enabled: bool):
        self.follow_game_focus = bool(enabled)
        self.sync_position_and_raise(force=True)

    def set_user_enabled(self, enabled: bool):
        self.user_enabled = bool(enabled)
        if not self.user_enabled:
            self.badge_pool.hide_all()
        self.sync_position_and_raise(force=True)

    def reset_position(self):
        self.custom_offset = None
        self._top_slot_custom_offset = None
        self._trough_custom_offset = None
        self.manual_pos = None
        self.sync_position_and_raise(force=True)

    def hide_all_badges(self):
        self._active_badge_specs = []
        self.badge_pool.hide_all()

    def get_diagnostic_context(self) -> dict:
        """供快捷 Issue 反馈模块采集脱敏 HUD / 窗口状态上下文。"""
        rect = self.last_game_rect or (win32_query_game_rect() if IS_WINDOWS else None)
        content_box = hud_badges.compute_game_content_box(rect) if rect else None
        aspect = round(rect[2] / float(rect[3]), 3) if (rect and rect[3] > 0) else None
        st = self._last_state or {}
        return {
            "hud_mode": "diegetic_badges" if self.diegetic_mode else "compact_card",
            "pil_available": self.pil_available,
            "follow_game_focus": self.follow_game_focus,
            "active_view_mode": self._active_view_mode,
            "game_client_size": f"{rect[2]}x{rect[3]}" if rect else "未检测到游戏窗口",
            "game_aspect_ratio": aspect,
            "content_box_size": f"{content_box[2]}x{content_box[3]}" if content_box else None,
            "round": int(st.get("round") or 0),
            "exp_round": int(st.get("exp_round") or 0),
            "round_type": int(st.get("round_type") or 1),
        }

    def _cancel_prewarm_job(self):
        job = getattr(self, "_prewarm_job", None)
        if job is not None:
            self._prewarm_job = None
            try:
                self.root.after_cancel(job)
            except Exception:
                pass

    def _poll_win32_pointer(self) -> bool:
        """Windows 25ms 纯只读指针轮询：游戏前台时检测点击「训练/加训」与 6 选 1「返回」热区并零延迟同步角标。"""
        if self._closing:
            return False
        if (
            not self.user_enabled
            or not self.diegetic_mode
            or self._scene_hidden
            or self.drag_active
            or self._active_view_mode not in ("ycjm01", "weekend_main", "ycjm02")
            or not self.last_game_rect
            or self._last_state is None
        ):
            self._prev_win32_btn1 = False
            return True
        try:
            game_hwnd = self._cached_game_hwnd or win32_find_game_hwnd()
            if not game_hwnd or not win32_is_foreground_in({game_hwnd}):
                self._prev_win32_btn1 = False
                return True
            cur = win32_query_cursor_and_lbutton()
            if cur is None:
                return True
            px, py, btn1 = cur
            if btn1 and not self._prev_win32_btn1:
                if (
                    self._active_view_mode in ("ycjm01", "weekend_main")
                    and not (self._pred_view.is_active() and self._pred_view.target_mode == "ycjm02")
                    and hud_badges.hit_test_train_entry_click(
                        self._active_view_mode,
                        self._last_state,
                        self.last_game_rect,
                        px,
                        py,
                        self.anchors,
                    )
                ):
                    self._trigger_predictive_ycjm02(self._active_view_mode)
                elif self._active_view_mode == "ycjm02" and hud_badges.hit_test_train_back_click(
                    self._active_view_mode,
                    self._last_state,
                    self.last_game_rect,
                    px,
                    py,
                    self.anchors,
                ):
                    self._trigger_predictive_train_back()
            self._prev_win32_btn1 = btn1
        except Exception as exc:
            storage_io.log_throttled_error("win_floating_hud.poll_pointer", exc)
        return True

    def _schedule_prewarm_ycjm02(self, state: dict) -> None:
        """在 ycjm01 / 周六可加训界面空闲帧预热 ycjm02 贴图缓存，消除进训练瞬间的冷渲染卡顿。"""
        if self._closing or not self.diegetic_mode or not self.pil_available or not self.last_game_rect:
            return
        if not hasattr(self.badge_pool, "prewarm_specs"):
            return
        self._cancel_prewarm_job()

        def _do_prewarm():
            self._prewarm_job = None
            if self._closing or not self.diegetic_mode or not self.last_game_rect or self._last_state is None:
                return
            try:
                specs, _ = self._build_badges_for_mode("ycjm02", self._last_state)
                if specs:
                    self.badge_pool.prewarm_specs(specs, self.last_game_rect)
            except Exception as exc:
                storage_io.log_throttled_error("win_floating_hud.prewarm_ycjm02", exc)

        try:
            self._prewarm_job = self.root.after(16, _do_prewarm)
        except Exception:
            self._prewarm_job = None

    def _set_windows_visible(self, show_header: bool, show_body: bool):
        try:
            if not show_header:
                self.badge_pool.hide_all()
            if show_header:
                if self.root.state() == "withdrawn":
                    self.root.deiconify()
                    self._header_hwnd = win32_apply_overlay_styles(self.root, click_through=False)
                self.root.attributes("-topmost", True)
                if IS_WINDOWS and self._header_hwnd:
                    win32_ensure_topmost(self._header_hwnd)
            else:
                if self.root.state() != "withdrawn":
                    self.root.withdraw()

            if show_header and show_body and not self.collapsed and not self._is_native_slot_mode():
                if self.body_win.state() == "withdrawn":
                    self.body_win.deiconify()
                    self._body_hwnd = win32_apply_overlay_styles(self.body_win, click_through=True)
                self.body_win.attributes("-topmost", True)
                if IS_WINDOWS and self._body_hwnd:
                    win32_ensure_topmost(self._body_hwnd)
            else:
                if self.body_win.state() != "withdrawn":
                    self.body_win.withdraw()
            self._is_shown = show_header
        except Exception as exc:
            storage_io.log_throttled_error("win_floating_hud.set_windows_visible", exc)

    def _sync_body_geometry(self, hx: int, hy: int):
        if self._is_native_slot_mode():
            return
        try:
            self.root.update_idletasks()
            self.body_win.update_idletasks()
            hw = max(self.root.winfo_width(), self.root.winfo_reqwidth(), 360)
            hh = max(self.root.winfo_height(), self.root.winfo_reqheight(), 28)
            bh = max(self.body_win.winfo_reqheight(), 48)
            self.body_win.geometry(f"{hw}x{bh}+{hx}+{hy + hh}")
        except Exception:
            pass

    def close_cleanly(self, quit_main_loop: bool = True):
        if self._closing:
            return
        self._closing = True
        self._cancel_deferred_hide()
        self._cancel_pred_timeout()
        self._cancel_prewarm_job()
        try:
            self.badge_pool.destroy_all()
            try:
                self._live_scan_badge.destroy()
            except Exception:
                pass
        except Exception:
            pass
        try:
            self.body_win.withdraw()
            self.body_win.destroy()
        except Exception:
            pass
        try:
            self.root.withdraw()
            self.root.update_idletasks()
            if self._owns_root and quit_main_loop:
                self.root.quit()
            self.root.destroy()
        except Exception:
            pass

    def _render_pango_to_text_widget(self, widget, markup_str: str, is_header: bool = False):
        widget.configure(state="normal")
        widget.delete("1.0", "end")

        token_re = re.compile(r"(<span\b[^>]*>|</span>|<b>|</b>)", re.I)
        parts = token_re.split(markup_str or "")
        style_stack = [{"fg": "#f8fafc" if is_header else "#e2e8f0", "bold": False}]
        tag_counter = 0

        for part in parts:
            if not part:
                continue
            low = part.lower()
            if low.startswith("<span"):
                cur = dict(style_stack[-1])
                fg_m = re.search(r"foreground=['\"]([^'\"]+)['\"]", part, re.I)
                if fg_m:
                    cur["fg"] = fg_m.group(1)
                if "weight='bold'" in low or 'weight="bold"' in low:
                    cur["bold"] = True
                style_stack.append(cur)
            elif low == "</span>":
                if len(style_stack) > 1:
                    style_stack.pop()
            elif low == "<b>":
                cur = dict(style_stack[-1])
                cur["bold"] = True
                style_stack.append(cur)
            elif low == "</b>":
                if len(style_stack) > 1:
                    style_stack.pop()
            else:
                txt = html.unescape(part)
                st = style_stack[-1]
                tag_name = f"t_{tag_counter}"
                tag_counter += 1
                font_spec = ("Microsoft YaHei UI", 10, "bold") if st["bold"] else ("Microsoft YaHei UI", 10)
                widget.tag_configure(tag_name, foreground=st["fg"], font=font_spec)
                widget.insert("end", txt, (tag_name,))

        if not is_header:
            raw_lines = widget.get("1.0", "end-1c").splitlines()
            est_rows = 0
            for ln in raw_lines:
                est_rows += max(1, (len(ln) + 42) // 44)
            widget.configure(height=max(2, min(24, est_rows)))
        widget.configure(state="disabled")

    def _on_header_press(self, event):
        self.drag_active = True
        self.drag_start_root = (event.x_root, event.y_root)
        self.drag_start_win = (self.root.winfo_x(), self.root.winfo_y())
        return "break"

    def _on_header_release(self, event):
        if self.drag_active:
            self.drag_active = False
            wx, wy = self.root.winfo_x(), self.root.winfo_y()
            w = max(self.root.winfo_width(), self.root.winfo_reqwidth(), 220)
            if self.last_game_rect:
                gx, gy, gw, _gh = hud_badges.compute_game_content_box(self.last_game_rect) or self.last_game_rect
                if self._is_native_slot_mode():
                    if self._uses_bottom_trough():
                        self._trough_custom_offset = (wx - gx, wy - gy)
                    else:
                        self._top_slot_custom_offset = (wx - gx, wy - gy)
                else:
                    self.custom_offset = ((gx + gw) - (wx + w), wy - gy)
            else:
                self.manual_pos = (wx, wy)
            if not self._is_native_slot_mode():
                self._sync_body_geometry(wx, wy)
        return "break"

    def _on_header_motion(self, event):
        if self.drag_active:
            dx = event.x_root - self.drag_start_root[0]
            dy = event.y_root - self.drag_start_root[1]
            nx = max(0, self.drag_start_win[0] + dx)
            ny = max(0, self.drag_start_win[1] + dy)
            self.root.geometry(f"+{nx}+{ny}")
            if not self.collapsed and not self._is_native_slot_mode():
                self._sync_body_geometry(nx, ny)
        return "break"

    def _on_header_right_click(self, event):
        if self.diegetic_mode:
            self.set_diegetic_mode(False)
        else:
            self.collapsed = not self.collapsed
            self._apply_current_markup()
        return "break"

    def sync_position_and_raise(self, force=False, sync_badges: Optional[bool] = None):
        if self._closing:
            return False
        if self.drag_active:
            return True

        game_hwnd = win32_find_game_hwnd() if IS_WINDOWS else 0
        self._cached_game_hwnd = game_hwnd
        rect = win32_query_game_rect() if game_hwnd else None

        # 独立同步游戏内顶部「跟拍 HUD 胶囊」（即使当前在笔记页/器材库等 _scene_hidden 画面也能实时提示！）
        self._sync_live_scan_overlay(game_hwnd, rect, force=force)

        # 守护自愈（对齐 Linux 端）：若底层 state 真实视图模式与当前 HUD 缓存模式/显隐失步（如进训练切场景跨批次落盘后），立即自动重刷拉回
        if (
            not force
            and not getattr(self, "_in_scene_refresh", False)
            and self._last_state is not None
        ):
            live_mode = self._resolve_effective_view_mode(
                self._compute_view_mode(self._last_state),
                self._last_state,
            )
            need_hidden_heal = (
                live_mode == "hidden"
                and not self._scene_hidden
                and getattr(self, "_pending_hide_job", None) is None
            )
            need_visible_heal = (
                live_mode != "hidden"
                and self._scene_hidden
                and not getattr(self, "_scene_suppressed_by_config", False)
            )
            if live_mode != self._active_view_mode or need_hidden_heal or need_visible_heal:
                self.refresh_scene_overlay(self._last_state)
                return True

        # 1. 用户关闭或过场隐身 → 全隐藏（含角标池）
        if not self.user_enabled or self._scene_hidden:
            self._set_windows_visible(False, False)
            return True

        # 2. 仅游戏在前台时显示
        if IS_WINDOWS and self.follow_game_focus:
            if not game_hwnd or not rect:
                self._set_windows_visible(False, False)
                return True
            allowed = {game_hwnd}
            if self._header_hwnd:
                allowed.add(self._header_hwnd)
            if self._body_hwnd:
                allowed.add(self._body_hwnd)
            allowed.update(self.badge_pool.get_hwnds())
            if self._live_scan_badge.hwnd:
                allowed.add(self._live_scan_badge.hwnd)
            if not win32_is_foreground_in(allowed):
                self._set_windows_visible(False, False)
                return True

        native_slot = self._is_native_slot_mode()
        was_shown = self._is_shown
        self._set_windows_visible(True, (not self.collapsed) and (not native_slot))

        self.root.update_idletasks()
        hud_w = max(self.root.winfo_reqwidth(), 220 if native_slot else 360)
        hud_h = max(self.root.winfo_reqheight(), 28)

        target_x, target_y = self.root.winfo_x(), self.root.winfo_y()
        moved = False
        prev_rect = self.last_game_rect
        if rect:
            self.last_game_rect = rect
            content_rect = hud_badges.compute_game_content_box(rect) or rect
            gx, gy, gw, gh = content_rect
            if native_slot:
                use_bot = self._uses_bottom_trough()
                cust_off = self._trough_custom_offset if use_bot else self._top_slot_custom_offset
                if cust_off is not None:
                    target_x = max(0, gx + cust_off[0])
                    target_y = max(0, gy + cust_off[1])
                elif use_bot:
                    tr_cfg = self.anchors.get("bottom_trough", {"rx": 0.500, "ry": 0.915})
                    cx = int(gx + gw * float(tr_cfg.get("rx", 0.500)))
                    cy = int(gy + gh * float(tr_cfg.get("ry", 0.915)))
                    min_x = gx + 8
                    max_x = max(min_x, gx + gw - hud_w - 8)
                    target_x = max(min_x, min(max_x, cx - hud_w // 2))
                    target_y = max(gy + 4, min(gy + gh - hud_h - 4, cy - hud_h // 2))
                else:
                    ts_cfg = self.anchors.get("top_bar_slot", {"rx": 0.500, "ry": 0.095})
                    cx = int(gx + gw * float(ts_cfg.get("rx", 0.500)))
                    cy = int(gy + gh * float(ts_cfg.get("ry", 0.095)))
                    min_x = gx + 8
                    max_x = max(min_x, gx + gw - hud_w - 8)
                    target_x = max(min_x, min(max_x, cx - hud_w // 2))
                    target_y = max(gy + 4, min(gy + gh - hud_h - 4, cy - hud_h // 2))
            else:
                if self.custom_offset is not None:
                    margin_r, margin_t = self.custom_offset
                    target_x = max(0, gx + gw - hud_w - margin_r)
                    target_y = max(0, gy + margin_t)
                elif self._active_view_mode == "initactor":
                    min_x = gx + 8
                    max_x = max(min_x, gx + gw - hud_w - 8)
                    target_x = max(min_x, min(max_x, gx + (gw - hud_w) // 2))
                    target_y = max(0, gy + 12)
                else:
                    margin_r, margin_t = (14, 12)
                    target_x = max(0, gx + gw - hud_w - margin_r)
                    target_y = max(0, gy + margin_t)
            if force or abs(self.root.winfo_x() - target_x) > 3 or abs(self.root.winfo_y() - target_y) > 3:
                self.root.geometry(f"+{target_x}+{target_y}")
                moved = True
        elif force and self.manual_pos is None:
            sw = self.root.winfo_screenwidth()
            if self._active_view_mode == "initactor" or native_slot:
                target_x = max(0, (sw - hud_w) // 2)
            else:
                target_x = max(0, sw - hud_w - 30)
            target_y = 96 if native_slot else 40
            self.root.geometry(f"+{target_x}+{target_y}")
            moved = True

        if native_slot:
            if sync_badges is False:
                pass
            elif rect and self._active_badge_specs:
                need_reapply = (
                    force
                    or not was_shown
                    or rect != prev_rect
                    or bool(sync_badges)
                    or any(
                        not w._visible
                        for w in self.badge_pool.windows[: len(self._active_badge_specs)]
                    )
                )
                if need_reapply:
                    self.badge_pool.apply_specs(self._active_badge_specs, rect)
                else:
                    # 场景切换（如进入训练 ycjm02）时游戏窗口可能压盖分层角标，周期性保活 HWND_TOPMOST
                    self.badge_pool.ensure_topmost()
            else:
                self.badge_pool.hide_all()
        else:
            self.badge_pool.hide_all()
            if not self.collapsed and (force or moved):
                self._sync_body_geometry(target_x, target_y)
        return True

    def _update_header(self, header_markup: str):
        self._last_header = header_markup
        if not self.collapsed and not self._is_native_slot_mode():
            self._render_pango_to_text_widget(self.header_text, header_markup, is_header=True)

    def _apply_current_markup(self, sync_badges: Optional[bool] = True):
        if self._is_native_slot_mode():
            self.root.configure(bg="#9ec2d8")
            self.header_inner.configure(bg="#d8e5ed")
            self.header_text.configure(bg="#d8e5ed", fg="#253b52", width=36)
            raw_t = self.trough_markup or "HoopCoach｜实时参谋就绪"
            if "｜" in raw_t:
                tag_s, body_s = raw_t.split("｜", 1)
            else:
                tag_s, body_s = "HoopCoach", hud_badges.strip_markup_to_clean_text(raw_t)
            tag_clean = hud_badges.strip_markup_to_clean_text(tag_s)[:10] or "HoopCoach"
            body_clean = hud_badges.strip_markup_to_clean_text(body_s)[:36]
            slot_mk = (
                f"<span foreground='#0284c7' weight='bold'>[{html.escape(tag_clean)}]</span> "
                f"<span foreground='#1e3a5f' weight='bold'>{html.escape(body_clean)}</span>"
            )
            est_w = max(24, min(52, len(tag_clean) * 2 + len(body_clean) * 2 + 4))
            self.header_text.configure(width=est_w)
            self._render_pango_to_text_widget(self.header_text, slot_mk, is_header=True)
            self._set_windows_visible(self._is_shown, False)
        else:
            self.root.configure(bg="#f59e0b")
            self.header_inner.configure(bg="#1e293b")
            self.header_text.configure(bg="#1e293b", fg="#f8fafc", width=46)
            if self.collapsed:
                self._render_pango_to_text_widget(
                    self.header_text,
                    f"{self.mini_markup}  <span foreground='#64748b'>▸</span>",
                    is_header=True,
                )
                self._set_windows_visible(self._is_shown, False)
            else:
                self._render_pango_to_text_widget(
                    self.header_text,
                    getattr(self, "_last_header", "🏀 HoopCoach · 实时军师"),
                    is_header=True,
                )
                combined = self.full_markup
                tip_clean = (getattr(self, "tip_markup", "") or "").strip()
                if tip_clean:
                    combined = f"{combined}\n{tip_clean}" if combined else tip_clean
                self._render_pango_to_text_widget(self.body_text, combined, is_header=False)
        self.sync_position_and_raise(force=True, sync_badges=sync_badges)

    def set_markup(
        self,
        markup_str: str,
        mini_summary: str = None,
        equip_icons: list = None,
        tip_markup: str = "",
        sync_badges: bool = False,
    ):
        self.full_markup = markup_str
        self.tip_markup = tip_markup or ""
        if mini_summary:
            self.mini_markup = mini_summary
        self._apply_current_markup(sync_badges=sync_badges)
